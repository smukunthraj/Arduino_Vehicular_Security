"""
Run the BER analysis over every capture pair in a directory.

Pairs are matched by label:  <label>_probe.npy  +  <label>_scope.mat

Usage:
    python Probe_Processing/run_sweep.py [--captures DIR] [--results DIR]

Writes one <label>_alignment.png per pair and a ber_results.csv summary into the
results directory.
"""

import argparse
import glob
import os

import matplotlib
matplotlib.use("Agg")

import ber_analysis

HERE = os.path.dirname(os.path.abspath(__file__))


REFERENCE_LABEL = "reference"


def find_pairs(captures_dir):
    """Match <label>_probe.npy to <label>_scope.mat. A probe with no scope file of
    its own falls back to the shared reference_scope.mat, if present (valid while the
    bus traffic being probed is the same as when the reference was recorded)."""
    probes = {os.path.basename(p)[: -len("_probe.npy")]: p
              for p in glob.glob(os.path.join(captures_dir, "*_probe.npy"))}
    scopes = {os.path.basename(p)[: -len("_scope.mat")]: p
              for p in glob.glob(os.path.join(captures_dir, "*_scope.mat"))}
    reference = scopes.pop(REFERENCE_LABEL, None)

    pairs = []
    for label in sorted(probes.keys() | scopes.keys()):
        if label not in probes:
            print(f"WARNING: skipping '{label}' -- no probe file")
        elif label in scopes:
            pairs.append((label, probes[label], scopes[label]))
        elif reference:
            print(f"'{label}': no scope file, using {REFERENCE_LABEL}_scope.mat")
            pairs.append((label, probes[label], reference))
        else:
            print(f"WARNING: skipping '{label}' -- no scope file (add {label}_scope.mat or {REFERENCE_LABEL}_scope.mat)")
    return pairs


def run_sweep(captures_dir, results_dir):
    os.makedirs(results_dir, exist_ok=True)
    pairs = find_pairs(captures_dir)
    if not pairs:
        raise SystemExit(f"No <label>_probe.npy / <label>_scope.mat pairs found in {captures_dir}")

    results = []
    for label, probe_path, scope_path in pairs:
        try:
            results.append(ber_analysis.process_pair(probe_path, scope_path, label=label,
                                                      output_dir=results_dir, show_plot=False))
        except Exception as exc:  # keep sweeping if one capture is bad
            print(f"[{label}] FAILED: {exc}")

    csv_path = os.path.join(results_dir, "ber_results.csv")
    with open(csv_path, "w") as f:
        f.write("label,ber,errors,n_bits\n")
        for r in results:
            f.write(f"{r['label']},{r['ber']},{r['errors']},{r['n_bits']}\n")
    print(f"Saved {len(results)}/{len(pairs)} results to {csv_path}")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--captures", default=os.path.join(HERE, "captures"))
    parser.add_argument("--results", default=os.path.join(HERE, "results"))
    args = parser.parse_args()
    run_sweep(args.captures, args.results)
