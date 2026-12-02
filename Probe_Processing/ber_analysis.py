"""
BER analysis for the inductive CAN probe (RTL-SDR near the CAN lines).

How a capture is scored
  1. Demodulate the IQ samples to an amplitude envelope (DC removal + Butterworth low-pass).
  2. Find CAN-frame bursts in the envelope (detect_frames).
  3. Decode each burst. An inductive pickup responds to dV/dt, so the envelope shows a sharp
     spike on every rising CAN edge and a dip on every falling edge -- it does NOT follow the
     bus level. edge_events() finds those spikes/dips with adaptive thresholds (scaled to the
     capture's own spike amplitude) and each one sets the bit state outright (spike -> 1,
     dip -> 0). The first dip in a burst is the start-of-frame edge, which fixes the 2 us bit
     grid; each bit is then decided by a majority vote over the samples in its 2 us window.
  4. Compare every decoded frame against the exact bits the firmware transmits (build_frame:
     ID + payload + CRC-15 + bit stuffing). The three nodes (IDs 0x10/0x11/0x12) send the same
     payload, so the ID is treated as irrelevant: only the bits all nodes share (start-of-frame,
     control field, payload) are scored; the ID and the CRC computed from it are masked out.
     The generator is validated against the oscilloscope capture (scope_frame_bits).

BER = wrong bits / compared bits over all decoded frames (ID-agnostic). ``ber_full`` additionally
counts the ID and CRC bits, to show what the ID would add.
"""

import numpy as np
import scipy.io
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, filtfilt, find_peaks

BIT_RATE = 500e3
BIT_PERIOD = 1 / BIT_RATE            # 2 us
PROBE_FS = 2e6
SAMPLES_PER_BIT = PROBE_FS * BIT_PERIOD   # 4 probe samples per bit

# What the three ToF nodes transmit (see TimeOfFlight_Node*/.ino): same payload, IDs 0x10/0x11/0x12
PAYLOAD = (0xCA, 0xFE, 0, 0, 0, 0, 0, 0)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_probe_iq(path):
    return np.load(path)


def load_scope_data(path):
    mat = scipy.io.loadmat(path)
    data = mat["data"].squeeze()
    sample_rate = float(1.0 / mat["sampleInterval"].squeeze())
    return data, sample_rate


# ---------------------------------------------------------------------------
# Step 1: envelope
# ---------------------------------------------------------------------------

def demodulate_envelope(samples, sample_rate=PROBE_FS, cutoff_hz=750e3, order=4):
    """DC-removal + magnitude + Butterworth low-pass."""
    magnitude = np.abs(samples - np.mean(samples))
    b, a = butter(order, cutoff_hz / (sample_rate / 2), btype="low")
    return filtfilt(b, a, magnitude)


# ---------------------------------------------------------------------------
# Step 2: frame bursts
# ---------------------------------------------------------------------------

def detect_frames(envelope, sample_rate=PROBE_FS, min_frame_us=100, max_frame_us=500,
                  merge_gap_us=40, threshold_ratio=1.5):
    """Find CAN-frame bursts: stretches where the envelope's rolling standard deviation
    exceeds ``threshold_ratio`` x its idle level (the median). Bursts that are too short or
    long to be a frame (glitches, start-up transient, AGC steps) or that touch either end of
    the record are dropped. Returns [(start_sample, end_sample), ...]."""
    window = max(int(round(10 * BIT_PERIOD * sample_rate)), 3) | 1
    mean = uniform_filter1d(envelope, size=window, mode="nearest")
    mean_sq = uniform_filter1d(envelope ** 2, size=window, mode="nearest")
    local_std = np.sqrt(np.maximum(mean_sq - mean ** 2, 0))
    active = local_std > threshold_ratio * np.median(local_std)

    edges = np.diff(np.r_[0, active.astype(np.int8), 0])
    starts, ends = np.where(edges == 1)[0], np.where(edges == -1)[0]
    if len(starts) == 0:
        return []
    merge_gap = merge_gap_us * 1e-6 * sample_rate
    bursts = [[starts[0], ends[0]]]
    for start, end in zip(starts[1:], ends[1:]):
        if start - bursts[-1][1] < merge_gap:
            bursts[-1][1] = end
        else:
            bursts.append([start, end])
    lo, hi = min_frame_us * 1e-6 * sample_rate, max_frame_us * 1e-6 * sample_rate
    return [(int(s), int(e)) for s, e in bursts if lo <= e - s <= hi and s > 0 and e < len(envelope)]


# ---------------------------------------------------------------------------
# Step 3: edge decoding
# ---------------------------------------------------------------------------

def edge_events(envelope, frac=0.4, floor_k=3.0, min_gap=3):
    """Locate the spikes (rising CAN edges) and dips (falling edges) in the envelope.

    Works on the smoothed first difference. Per polarity, the detection threshold is ``frac``
    x the 90th-percentile peak height (so it scales with signal strength), but never below
    ``floor_k`` x the idle noise. Returns (sample_indices, polarity) with polarity 1 = rising.
    """
    d = np.convolve(np.diff(envelope, prepend=envelope[0]), [0.25, 0.5, 0.25], "same")
    noise = 1.4826 * np.median(np.abs(d - np.median(d)))
    idx, pol = [], []
    for sign, polarity in ((1, 1), (-1, 0)):
        x = sign * d
        cand, _ = find_peaks(x, height=floor_k * noise, distance=min_gap)
        if len(cand) == 0:
            continue
        threshold = max(frac * np.percentile(x[cand], 90), floor_k * noise)
        picked, _ = find_peaks(x, height=threshold, distance=min_gap)
        idx += list(picked)
        pol += [polarity] * len(picked)
    order = np.argsort(idx)
    return np.array(idx, dtype=int)[order], np.array(pol, dtype=int)[order]


def edge_state(length, idx, pol):
    """Bit state over time: the polarity of the most recent edge (0 before the first)."""
    last = np.searchsorted(idx, np.arange(length), side="right") - 1
    return np.where(last >= 0, pol[np.maximum(last, 0)], 0) if len(idx) else np.zeros(length, dtype=int)


def majority_bits(stream, start, samples_per_bit, n_bits):
    """One decision per bit: majority vote over the samples inside each bit's window
    (tie -> the sample at the middle of the bit). ``start`` is the first sample of bit 0."""
    bits = np.empty(n_bits, dtype=int)
    for k in range(n_bits):
        a = int(round(start + k * samples_per_bit))
        b = max(int(round(start + (k + 1) * samples_per_bit)), a + 1)
        window = stream[a:b]
        votes = window.sum() * 2 - len(window)
        bits[k] = 1 if votes > 0 else 0 if votes < 0 else stream[(a + b) // 2]
    return bits


def decode_frames(samples, n_bits, threshold_ratio=1.5):
    """Decode every frame burst in a capture into ``n_bits`` bits.

    Returns (frames, envelope, state) where each frame is a dict with the burst's sample
    range, its start-of-frame sample ``sof`` and the decoded ``bits``.
    """
    envelope = demodulate_envelope(samples)
    idx, pol = edge_events(envelope)
    state = edge_state(len(envelope), idx, pol)

    frames = []
    for start, end in detect_frames(envelope, threshold_ratio=threshold_ratio):
        falls = idx[(pol == 0) & (idx >= start - 20) & (idx <= end + 20)]
        if len(falls) == 0:
            continue
        sof = int(falls[0])
        if sof + int(np.ceil(n_bits * SAMPLES_PER_BIT)) + 1 >= len(state):
            continue
        frames.append(dict(start=start, end=end, sof=sof, bits=majority_bits(state, sof, SAMPLES_PER_BIT, n_bits)))
    return frames, envelope, state


# ---------------------------------------------------------------------------
# CAN framing: ground truth and CRC check
# ---------------------------------------------------------------------------

def crc15(bits):
    crc = 0
    for bit in bits:
        feedback = bit ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if feedback:
            crc ^= 0x4599
    return crc


def stuff(bits):
    out, run, last = [], 0, None
    for bit in bits:
        out.append(bit)
        run = run + 1 if bit == last else 1
        last = bit
        if run == 5:
            out.append(1 - bit)
            last, run = 1 - bit, 1
    return out


def destuff(bits):
    out, run, last, i = [], 0, None, 0
    while i < len(bits):
        bit = int(bits[i])
        out.append(bit)
        run = run + 1 if bit == last else 1
        last = bit
        i += 1
        if run == 5 and i < len(bits):      # next bit is a stuff bit: drop it
            last, run = int(bits[i]), 1
            i += 1
    return out


def build_frame(can_id, data=PAYLOAD):
    """Exact bits on the bus for a standard CAN frame, SOF through the CRC delimiter (the part
    driven by the transmitter; ACK/EOF depend on the receivers). Returns (bits, fields) where
    ``fields`` names the part of the frame each wire bit belongs to (stuff bits take the field of
    the bit before them): sof / id / ctrl (RTR, IDE, r0, DLC) / data / crc / delim."""
    bits = [0] + [int(c) for c in f"{can_id:011b}"] + [0, 0, 0] + [int(c) for c in f"{len(data):04b}"]
    fields = ["sof"] + ["id"] * 11 + ["ctrl"] * 7
    for byte in data:
        bits += [int(c) for c in f"{byte:08b}"]
        fields += ["data"] * 8
    bits += [int(c) for c in f"{crc15(bits):015b}"]
    fields += ["crc"] * 15

    out, out_fields, run, last = [], [], 0, None
    for bit, field in zip(bits, fields):
        out.append(bit)
        out_fields.append(field)
        run = run + 1 if bit == last else 1
        last = bit
        if run == 5:
            out.append(1 - bit)
            out_fields.append(field)
            last, run = 1 - bit, 1
    return out + [1], out_fields + ["delim"]


def build_frame_bits(can_id, data=PAYLOAD):
    return build_frame(can_id, data)[0]


def parse_frame(bits):
    """Decode ID/payload from received (stuffed) bits and check the CRC. None if unparseable."""
    d = destuff(bits)
    if len(d) < 19 or d[0] != 0 or d[13] != 0:
        return None
    dlc = min(int("".join(map(str, d[15:19])), 2), 8)
    end = 19 + 8 * dlc
    if len(d) < end + 15:
        return None
    return dict(id=int("".join(map(str, d[1:12])), 2),
                data=tuple(int("".join(map(str, d[19 + 8 * i:27 + 8 * i])), 2) for i in range(dlc)),
                crc_ok=int("".join(map(str, d[end:end + 15])), 2) == crc15(d[:end]))


def scope_frame_bits(scope_path):
    """The frame in an oscilloscope capture, decided bit by bit (majority vote) from its start-of-frame
    edge (clean threshold at the midpoint of the two logic levels; the scope is high-SNR)."""
    data, fs = load_scope_data(scope_path)
    lo, hi = np.percentile(data, 2), np.percentile(data, 98)
    level = (data > (lo + hi) / 2).astype(int)
    edges = np.where(np.diff(level) != 0)[0] + 1
    spb = fs * BIT_PERIOD
    n_bits = int(round((edges[-1] - edges[0]) / spb))
    return majority_bits(level, edges[0], spb, n_bits)


def check_ground_truth(scope_path, can_id=0x10):
    """Generated frame vs the oscilloscope capture -> (matching_bits, compared_bits)."""
    truth, scope = build_frame_bits(can_id), scope_frame_bits(scope_path)
    n = min(len(truth), len(scope))
    return int(np.sum(np.array(truth[:n]) == scope[:n])), n


# ---------------------------------------------------------------------------
# Step 4: score a capture
# ---------------------------------------------------------------------------

NODE_IDS = (0x10, 0x11, 0x12)   # the three ToF nodes: same payload, different ID (and therefore CRC)
TRUTH, MASK = {}, {}
for _id in NODE_IDS:
    _bits, _fields = build_frame(_id)
    TRUTH[_id] = np.array(_bits)
    # ID-agnostic scoring: only the bits every node shares. The ID field differs by design and the
    # CRC is computed from the ID, so both are excluded (the CRC delimiter is a fixed 1 and excluded too).
    MASK[_id] = np.array([f in ("sof", "ctrl", "data") for f in _fields])
N_BITS = max(len(t) for t in TRUTH.values())


def closest_truth(bits, id_agnostic=True):
    """Which node's frame ``bits`` most resembles, and the errors against it.

    id_agnostic=True  compares only the ID-independent bits (SOF, control, payload) and never looks
                      at the ID or CRC, so the ID cannot cause an error. Returns (node, errors, bits compared).
    id_agnostic=False compares the whole frame including ID and CRC.
    """
    best = None
    for node in NODE_IDS:
        truth = TRUTH[node]
        mask = MASK[node] if id_agnostic else np.ones(len(truth), dtype=bool)
        errors = int(np.sum((bits[:len(truth)] != truth) & mask))
        rate = errors / mask.sum()
        if best is None or rate < best[0]:
            best = (rate, node, errors, int(mask.sum()))
    return best[1:]


def frame_ok(bits):
    """A frame decoded correctly: valid CRC, a real node ID and the known payload."""
    parsed = parse_frame(bits)
    return bool(parsed and parsed["crc_ok"] and parsed["id"] in NODE_IDS and parsed["data"] == PAYLOAD)


def score_capture(samples, threshold_ratio=1.5):
    """Decode every frame in a capture and score it.

    Headline BER (``ber``): ID-agnostic -- wrong bits / compared bits over the SOF, control and
    payload bits only. ``ber_full`` is the same frames scored over the whole frame, ID and CRC
    included, against the closest node frame; it is reported to show what the ID would add.
    """
    frames, envelope, state = decode_frames(samples, N_BITS, threshold_ratio)
    for f in frames:
        f["node"], f["errors"], f["n_bits"] = closest_truth(f["bits"])
        f["node_full"], f["errors_full"], f["n_bits_full"] = closest_truth(f["bits"], id_agnostic=False)
        f["ok"] = frame_ok(f["bits"])          # stricter, independent check: valid CRC + known ID + payload
        f["perfect"] = f["errors"] == 0        # no wrong bits among the scored (ID-agnostic) bits
    errors, n_bits = sum(f["errors"] for f in frames), sum(f["n_bits"] for f in frames)
    errors_full, n_bits_full = sum(f["errors_full"] for f in frames), sum(f["n_bits_full"] for f in frames)
    return dict(frames=frames, envelope=envelope, state=state, n_frames=len(frames),
                n_ok=sum(f["ok"] for f in frames), n_perfect=sum(f["perfect"] for f in frames),
                errors=errors, n_bits=n_bits,
                ber=errors / n_bits if n_bits else float("nan"),
                errors_full=errors_full, n_bits_full=n_bits_full,
                ber_full=errors_full / n_bits_full if n_bits_full else float("nan"))


def chance_ber(n_frames=3000, seed=0, id_agnostic=True):
    """BER you would score by decoding pure noise (random bits, same scoring)."""
    rng = np.random.default_rng(seed)
    errors = bits = 0
    for _ in range(n_frames):
        _, err, n = closest_truth(rng.integers(0, 2, N_BITS), id_agnostic)
        errors += err
        bits += n
    return errors / bits
