"""
Live signal meter for positioning the probe. Records back-to-back and prints, for each
recording, how strongly the CAN signal is being picked up. Ctrl-C to stop.

Usage:
    python Probe_Processing/check_probe.py [--gain G]

Columns:
  CAN excess  power just beside the carrier (100-300 kHz) vs far from it (600-900 kHz).
              ~0 dB = nothing but noise; a good capture sits around +10 dB.
  frames      complete CAN frames found (same detector collect_probe.py uses)
  level/clip  carrier level (0-1, full scale = 1) and % of samples hitting the ADC limit;
              clipping squashes the modulation, so lower --gain if it is above ~1%.
"""

import argparse

import numpy as np
from scipy.signal import welch

from ber_analysis import demodulate_envelope, detect_frames

SAMPLE_RATE = 2e6
CENTER_FREQ = 125e6
NUM_SAMPLES = 1024 * 1024


def can_excess_db(samples):
    freqs, power = welch(samples - samples.mean(), fs=SAMPLE_RATE, nperseg=4096, return_onesided=False)
    freqs = np.abs(freqs)
    near = power[(freqs > 100e3) & (freqs < 300e3)].mean()
    far = power[(freqs > 600e3) & (freqs < 900e3)].mean()
    return 10 * np.log10(near / far)


def verdict(excess_db, frames):
    """Follows the frame count (collect_probe.py's acceptance test, 3+ frames); the
    CAN excess only grades how strong the accepted signal is."""
    if frames >= 3:
        return "signal OK" if excess_db > 5 else "signal OK (weak)"
    if frames > 0:
        return "marginal -- collect_probe would reject"
    return "NO CAN SIGNAL"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gain", default="auto", help="'auto' or a fixed gain in dB (e.g. 20.7)")
    args = parser.parse_args()
    gain = args.gain if args.gain == "auto" else float(args.gain)

    from rtlsdr import RtlSdr

    sdr = RtlSdr()
    try:
        sdr.sample_rate = SAMPLE_RATE
        sdr.center_freq = CENTER_FREQ
        sdr.gain = gain
        sdr.read_samples(256 * 1024)
        print("CAN excess   frames   level   clip     verdict   (Ctrl-C to stop)")
        while True:
            samples = np.asarray(sdr.read_samples(NUM_SAMPLES), dtype=np.complex64)
            envelope = demodulate_envelope(samples, SAMPLE_RATE)
            excess = can_excess_db(samples)
            frames = len(detect_frames(envelope, SAMPLE_RATE))
            clip = np.mean((np.abs(samples.real) >= 0.99) | (np.abs(samples.imag) >= 0.99))
            note = "  <- lower --gain" if clip > 0.01 else ""
            print(f"{excess:+8.1f} dB {frames:8d} {envelope.mean():7.2f} {clip:6.1%}   {verdict(excess, frames)}{note}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        sdr.close()


if __name__ == "__main__":
    main()
