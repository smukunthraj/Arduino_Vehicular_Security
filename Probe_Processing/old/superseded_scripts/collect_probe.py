"""
Collect one RTL-SDR probe capture (inductive pickup near the CAN lines) and save
it as captures/<label>_probe.npy.

Usage:
    python Probe_Processing/collect_probe.py <label> [--min-frames N] [--retries R]
                                             [--gain G] [--save-anyway] [--force]

The RTL-SDR has no hardware trigger, so the "trigger" is checked in software:
after each recording the probe envelope is searched for complete CAN-frame bursts
(ber_analysis.detect_frames). The capture is only saved once it contains at least
--min-frames complete frames; otherwise it is discarded and re-recorded, up to
--retries times. This also catches a mis-placed probe or a stopped testbench.

<label> names the test condition (e.g. "baseline", "dist_10cm") and is shared with
the oscilloscope reference captures/<label>_scope.mat used by run_sweep.py.
"""

import argparse
import os
import sys

import numpy as np

from ber_analysis import demodulate_envelope, detect_frames

SAMPLE_RATE = 2e6
CENTER_FREQ = 125e6          # 125 MHz upconverter + 500 kHz
NUM_SAMPLES = 1024 * 1024    # ~0.52 s, same record length as the original captures
WARMUP_SAMPLES = 256 * 1024  # discarded: tuner/AGC settle after the SDR starts
CAPTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures")


def record(sdr):
    return np.asarray(sdr.read_samples(NUM_SAMPLES), dtype=np.complex64)


def collect(min_frames=3, retries=3, gain="auto", threshold_ratio=3.0):
    """Record until the capture holds >= min_frames complete CAN frames.

    Returns (samples, n_frames, triggered); ``triggered`` is False if every
    attempt fell short, in which case the last recording is returned.
    """
    from rtlsdr import RtlSdr  # imported here so the module loads without the dongle

    sdr = RtlSdr()
    try:
        sdr.sample_rate = SAMPLE_RATE
        sdr.center_freq = CENTER_FREQ
        sdr.gain = gain
        sdr.read_samples(WARMUP_SAMPLES)

        for attempt in range(1, retries + 1):
            samples = record(sdr)
            frames = detect_frames(demodulate_envelope(samples, SAMPLE_RATE), SAMPLE_RATE,
                                   threshold_ratio=threshold_ratio)
            print(f"Attempt {attempt}/{retries}: {len(frames)} complete CAN frame(s) detected")
            if len(frames) >= min_frames:
                return samples, len(frames), True
    finally:
        sdr.close()
    return samples, len(frames), False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("label", help="condition label shared with the scope reference")
    parser.add_argument("--min-frames", type=int, default=3,
                        help="complete CAN frames required in the capture (default %(default)s)")
    parser.add_argument("--retries", type=int, default=3, help="recording attempts (default %(default)s)")
    parser.add_argument("--threshold-ratio", type=float, default=3.0,
                        help="frame-detection sensitivity: burst activity vs idle noise (lower = more sensitive, default %(default)s)")
    parser.add_argument("--gain", default="auto", help="'auto' or a fixed gain in dB (e.g. 20.7)")
    parser.add_argument("--outdir", default=CAPTURE_DIR)
    parser.add_argument("--save-anyway", action="store_true",
                        help="save even if too few frames were detected (e.g. weak-signal conditions)")
    parser.add_argument("--force", action="store_true", help="overwrite an existing capture")
    args = parser.parse_args()

    path = os.path.join(args.outdir, f"{args.label}_probe.npy")
    if os.path.exists(path) and not args.force:
        sys.exit(f"{path} already exists (use --force to overwrite)")

    gain = args.gain if args.gain == "auto" else float(args.gain)
    samples, n_frames, triggered = collect(args.min_frames, args.retries, gain, args.threshold_ratio)

    if not triggered and not args.save_anyway:
        sys.exit(f"Only {n_frames} complete frame(s) in the last attempt (need {args.min_frames}); nothing saved.\n"
                 "Check the testbench is transmitting and the probe placement, or use --save-anyway.")

    os.makedirs(args.outdir, exist_ok=True)
    np.save(path, samples)
    note = "" if triggered else "  (WARNING: below --min-frames)"
    print(f"Saved {len(samples)} samples with {n_frames} complete frame(s) to {path}{note}")


if __name__ == "__main__":
    main()
