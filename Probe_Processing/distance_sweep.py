"""
Guided BER-vs-distance sweep for the inductive CAN probe.

    python Probe_Processing/distance_sweep.py

For each location in DISTANCES_MM the script tells you where to put the probe, waits for you
to press Enter, records REPEATS captures and immediately reports how many CAN frames were
decoded correctly. When every location is done it analyzes everything and writes a
self-contained folder, Probe_Processing/sweeps/<date_time>/:

    raw/            the captures (<distance>mm_<n>_probe.npy, git-ignored)
    results/        CSV tables (summary, per capture, per frame, per bit position) + LaTeX/Markdown table
    figures/        fig1..fig4 (png + pdf) and one reference-vs-decoded overlay per location
    summary.md      numbers, definitions, caveats and draft figure captions
    run_info.json   the settings used

At any prompt:  r = redo the previous location,  q = finish early.
    --analyze DIR   re-run only the analysis on an earlier sweep folder
    --gain G / --repeats N / --outdir DIR   override the settings below
"""

import argparse
import datetime
import glob
import json
import os
import re
import sys

import numpy as np

import ber_analysis as ba
import paper_outputs as po

# ---- settings you may want to change ---------------------------------------
DISTANCES_MM = list(range(0, 21))   # 0-20 mm in 1 mm steps; 0 = baseline
GAIN = 20.7        # same gain for every location in a sweep (16.6-28 dB all decode well)
REPEATS = 10       # captures per location
WEAK_FRAMES = 25   # fewer detected frames than this per capture = probe is barely seeing the bus
# -----------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPE_PATH = os.path.join(os.path.dirname(HERE), "Oscilloscope_Processing", "osc_data.mat")
SAMPLE_RATE = 2e6
CENTER_FREQ = 125e6
NUM_SAMPLES = 1024 * 1024
WARMUP_SAMPLES = 256 * 1024
FILE_RE = re.compile(r"^(\d+)mm_(\d+)_probe\.npy$")

name = po.location_name


def prompt_for(distance):
    if distance == 0:
        return "Place the probe at the BASELINE position (0 mm)"
    return f"Set the probe distance to {distance} mm"


def raw_dir_of(run_dir):
    """Captures live in <run>/raw; older sweep folders kept them directly in <run>."""
    raw = os.path.join(run_dir, "raw")
    return raw if os.path.isdir(raw) else run_dir


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------

def capture_set(sdr, distance, repeats, raw_dir):
    sdr.read_samples(WARMUP_SAMPLES)  # discard anything stale from the pause since the last capture
    results = []
    for n in range(1, repeats + 1):
        samples = np.asarray(sdr.read_samples(NUM_SAMPLES), dtype=np.complex64)
        np.save(os.path.join(raw_dir, f"{distance}mm_{n}_probe.npy"), samples)
        results.append(ba.score_capture(samples))
        print(f"\r  recorded {n}/{repeats}", end="", flush=True)
    frames = [r["n_frames"] for r in results]
    bers = [r["ber"] for r in results if r["n_bits"]]
    perfect = sum(r["n_perfect"] for r in results) / max(sum(frames), 1)
    spread = f" (SD {np.std(bers, ddof=1):.4f} across captures)" if len(bers) > 1 else ""
    mean_ber = f"{np.mean(bers):.4f}" if bers else "n/a"
    print(f"\r  {repeats} captures: {np.mean(frames):.1f} frames each, {perfect:.0%} decoded perfectly, mean BER {mean_ber}{spread}")
    if np.mean(frames) < WEAK_FRAMES:
        print(f"  Few frames detected (a good placement gives ~50). Beyond ~15 mm that is expected; "
              f"otherwise type r at the next prompt to redo {name(distance)}.")


def collect(run_dir, gain, repeats):
    from rtlsdr import RtlSdr

    raw_dir = os.path.join(run_dir, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    with open(os.path.join(run_dir, "run_info.json"), "w") as f:
        json.dump(dict(date=datetime.datetime.now().isoformat(timespec="seconds"), gain_db=gain,
                       captures_per_location=repeats, locations_mm=DISTANCES_MM, sample_rate_hz=SAMPLE_RATE,
                       center_freq_hz=CENTER_FREQ, samples_per_capture=NUM_SAMPLES), f, indent=2)

    sdr = RtlSdr()
    try:
        sdr.sample_rate = SAMPLE_RATE
        sdr.center_freq = CENTER_FREQ
        sdr.gain = gain
        i = 0
        while True:
            at_end = i == len(DISTANCES_MM)
            if at_end:
                prompt, options = "All locations captured. Press Enter to analyze", []
            else:
                prompt, options = prompt_for(DISTANCES_MM[i]) + ", then press Enter to capture", ["q = finish early"]
            if i > 0:
                options.insert(0, f"r = redo {name(DISTANCES_MM[i - 1])}")
            reply = input(f"\n{prompt}  [{', '.join(options)}]: ").strip().lower()

            if reply == "q" and not at_end:
                break
            if reply == "r" and i > 0:
                i -= 1
            elif reply == "":
                if at_end:
                    break
                capture_set(sdr, DISTANCES_MM[i], repeats, raw_dir)
                i += 1
            else:
                print("  (press Enter to continue)")
    finally:
        sdr.close()


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def analyze(run_dir):
    scored = {}
    for path in sorted(glob.glob(os.path.join(raw_dir_of(run_dir), "*_probe.npy"))):
        match = FILE_RE.match(os.path.basename(path))
        if match:
            scored[(int(match.group(1)), int(match.group(2)))] = ba.score_capture(np.load(path))
    if not scored:
        sys.exit(f"No <distance>mm_<n>_probe.npy captures found in {run_dir}")

    info = {}
    info_path = os.path.join(run_dir, "run_info.json")
    if os.path.exists(info_path):
        with open(info_path) as f:
            info = json.load(f)

    chance = ba.chance_ber()
    scope = SCOPE_PATH if os.path.exists(SCOPE_PATH) else None
    if scope:
        match, total = ba.check_ground_truth(scope)
        print(f"Ground-truth check: the frame generated for ID 0x10 matches the oscilloscope capture on {match}/{total} bits")
    summary = po.build(run_dir, scored, chance, scope, info)
    print_summary(summary, chance)
    print(f"\nResults saved in {run_dir}\n  summary.md, results/ (tables), figures/ (fig1-fig4 + overlays/)")


def print_summary(summary, chance):
    print(f"\n  BER = ID-agnostic (SOF, control and payload bits; the ID and its CRC are not scored). chance = {chance:.3f}")
    print("  location          frames   no wrong bits   BER      SD (captures)   95% CI (frames)     BER if ID+CRC counted")
    for s in summary:
        weak = "   <- few frames, BER less reliable" if s["frames_per_capture"] < WEAK_FRAMES else ""
        sd = "  n/a " if s["ber_capture_sd"] != s["ber_capture_sd"] else f"{s['ber_capture_sd']:.4f}"
        print(f"  {name(s['distance_mm']):<16} {s['frames_per_capture']:6.1f}   {s['no_wrong_bits_pct']:9.0f}%     "
              f"{s['ber']:.4f}   {sd}          ({s['ber_ci_low']:.4f} - {s['ber_ci_high']:.4f})     {s['ber_incl_id_crc']:.4f}{weak}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--analyze", metavar="DIR", help="only analyze an existing sweep folder")
    parser.add_argument("--gain", type=float, default=GAIN)
    parser.add_argument("--repeats", type=int, default=REPEATS)
    parser.add_argument("--outdir")
    args = parser.parse_args()

    if args.analyze:
        analyze(args.analyze)
        return

    run_dir = args.outdir or os.path.join(HERE, "sweeps", datetime.datetime.now().strftime("%Y-%m-%d_%H%M"))
    os.makedirs(run_dir, exist_ok=True)
    print(f"Sweep: {', '.join(name(d) for d in DISTANCES_MM)} | gain {args.gain} dB | {args.repeats} captures each")
    print(f"Saving to {run_dir}")
    try:
        collect(run_dir, args.gain, args.repeats)
    except (KeyboardInterrupt, EOFError):
        sys.exit(f"\nStopped. Analyze what was captured with:\n  python Probe_Processing/distance_sweep.py --analyze {run_dir}")
    analyze(run_dir)


if __name__ == "__main__":
    main()
