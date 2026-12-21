"""
Tests for ber_analysis.py.     python Probe_Processing/tests/test_ber_analysis.py

The synthetic probe signal below exists ONLY to test the decoder. It is never saved and must never be
used as data. Model: the probe voltage is a first-order high-pass of the bus current,
    V_out(s) = (M R / L) * s*tau / (1 + s*tau) * I_b(s),   tau = L/R = 0.1 mH / 50 ohm = 2 us,
and the upconverter's LO feedthrough acts as an AM carrier, so the SDR sees
    iq(t) = (C + V_out(t)) * exp(j(2 pi f_off t + phi)) + complex noise.
"""

import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ber_analysis as ba  # noqa: E402

SCOPE = os.path.join(os.path.dirname(os.path.dirname(HERE)), "Oscilloscope_Processing", "osc_data.mat")


def bits_of_bytes(data):
    return [int(c) for byte in data for c in f"{byte:08b}"]


def test_crc15_check_value():
    # Standard CRC-15/CAN check value: CRC of the ASCII string "123456789" is 0x059E
    assert ba.crc15(bits_of_bytes(b"123456789")) == 0x059E


def test_stuffing():
    assert ba.stuff([0, 0, 0, 0, 0]) == [0, 0, 0, 0, 0, 1]
    assert ba.stuff([1, 1, 1, 1, 1, 0, 0, 0, 0]) == [1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1]
    rng = np.random.default_rng(1)
    for _ in range(200):
        x = list(rng.integers(0, 2, rng.integers(1, 120)))
        s = ba.stuff(x)
        assert ba.destuff(s) == x
        runs = np.diff(np.flatnonzero(np.diff(np.r_[-1, s, -1]) != 0))
        assert runs.max() <= 5


def test_known_frame():
    # ID 0x10, DLC 8, payload CA FE 00 00 00 00 00 00
    bits, fields, is_stuff = ba.frame_layout(0x10)
    parsed = ba.parse_frame(bits)
    assert parsed == dict(id=0x10, data=ba.PAYLOAD, crc_ok=True)
    assert sum(is_stuff) == len(bits) - (1 + 11 + 7 + 64 + 15 + 1)
    assert ba.destuff(bits[:-1]) == [b for b, s in zip(bits[:-1], is_stuff[:-1]) if not s]
    assert ba.bus_frame_bits(0x10)[len(bits):] == [0, 1, 1, 1, 1, 1, 1, 1, 1]
    if os.path.exists(SCOPE):   # the real oscilloscope capture of node 0x10
        match, total, node = ba.check_ground_truth(SCOPE)
        assert node == 0x10 and match == total


def test_clopper_pearson():
    lo, hi = ba.clopper_pearson(0, 100_000)
    assert lo == 0 and abs(hi - 3.69e-5) < 1e-6
    lo, hi = ba.clopper_pearson(5, 100)
    assert 0.016 < lo < 0.017 and 0.11 < hi < 0.12


def synthetic_capture(bit_rate, sample_rate, n_frames=60, snr_amp=1000.0, seed=0, sign=1):
    """Test signal only (see the module docstring). Returns (iq, list of node IDs in order)."""
    rng = np.random.default_rng(seed)
    stream, nodes = [1] * 300, []
    for _ in range(n_frames):
        node = int(rng.choice(ba.NODE_IDS))
        nodes.append(node)
        stream += ba.bus_frame_bits(node) + [1] * 3          # + intermission
        if rng.random() > 0.2:                               # 20% of frames back to back (arbitration)
            stream += [1] * int(rng.integers(40, 400))
    stream += [1] * 300
    up = 20                                                  # simulate at 20x the SDR rate, then average down
    fine_fs = sample_rate * up
    t_fine = np.arange(int(len(stream) / bit_rate * fine_fs)) / fine_fs
    bus = np.array(stream, float)[np.minimum((t_fine * bit_rate).astype(int), len(stream) - 1)]
    tau, dt = 2e-6, 1 / fine_fs
    a = tau / (tau + dt)
    v = np.zeros_like(bus)
    for n in range(1, len(bus)):                             # first-order high-pass, tau = 2 us
        v[n] = a * (v[n - 1] + bus[n] - bus[n - 1])
    v = v[: len(v) // up * up].reshape(-1, up).mean(1)
    t = np.arange(len(v)) / sample_rate
    noise_sd = 1.0 / snr_amp
    carrier = 4.0
    iq = (carrier + sign * v) * np.exp(1j * (2 * np.pi * 3e3 * t + 0.7))
    iq += noise_sd * (rng.standard_normal(len(v)) + 1j * rng.standard_normal(len(v))) / np.sqrt(2)
    return iq.astype(np.complex64), nodes


def test_end_to_end_synthetic():
    for bit_rate, fs in ((125e3, 2e6), (250e3, 2e6), (500e3, 2e6), (1000e3, 2.4e6)):
        iq, nodes = synthetic_capture(bit_rate, fs)
        r = ba.score_capture(iq, sample_rate=fs, bit_rate=bit_rate)
        detected = [f["node_full"] for f in r["frames"]]
        assert r["n_frames"] >= 0.95 * len(nodes), (bit_rate, r["n_frames"], len(nodes))
        assert r["errors_all"] == 0, (bit_rate, r["ber_stuffed"])
        assert detected == nodes[: len(detected)] or set(detected) <= set(ba.NODE_IDS)
        assert r["n_ok"] == r["n_frames"]
        assert r["snr_db"] > 10, (bit_rate, r["snr_db"])
        print(f"  synthetic {bit_rate / 1e3:.0f}k @ {fs / 1e6:g} MS/s: {r['n_frames']}/{len(nodes)} frames, "
              f"BER {r['ber_stuffed']:.4f}, SNR {r['snr_db']:.1f} dB")


def test_inverted_capture():
    # probe on CAN-L (or coil turned round): every spike has the opposite sign; auto polarity must find it
    iq, nodes = synthetic_capture(500e3, 2e6, sign=-1)
    r = ba.score_capture(iq)
    assert r["polarity"] == "inverted" and r["errors_all"] == 0 and r["n_frames"] >= 0.95 * len(nodes)
    assert ba.score_capture(iq, polarity="normal")["n_ok"] == 0


def test_real_sample_rate_does_not_change_decoding():
    # the dongle reports 2,000,000.05 S/s for a 2 MS/s request; decoding must match the nominal rate
    iq, _ = synthetic_capture(500e3, 2e6, snr_amp=30)
    a, b = ba.score_capture(iq), ba.score_capture(iq, sample_rate=2000000.052982)
    assert a["errors_all"] == b["errors_all"] and a["n_frames"] == b["n_frames"]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"all {len(tests)} tests passed")
