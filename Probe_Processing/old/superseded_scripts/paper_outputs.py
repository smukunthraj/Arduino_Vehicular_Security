"""
Paper-ready tables and figures for one sweep. distance_sweep.py calls build() after scoring;
nothing here talks to the SDR.

Writes into the sweep folder:
    results/   ber_vs_distance.csv, ber_by_capture.csv, per_frame.csv, ber_by_bit_position.csv,
               results_table.md, results_table.tex
    figures/   fig1_ber_vs_distance, fig2_overlay_montage, fig3_error_by_bit_position,
               fig4_ground_truth_validation   (each as .png and .pdf)
               overlays/<location>_overlay.png (reference vs decoded waveform, one per location)
    summary.md numbers, definitions, caveats and draft figure captions
"""

import csv
import datetime
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import ber_analysis as ba

# Colours: blue/orange pair validated for colour-blind separation (CVD delta-E 24.7). The two are also
# told apart by line weight and drawing order, so colour is never the only cue.
REFERENCE = "#eb6834"   # the frame the firmware transmits
DECODED = "#2a78d6"     # decoded from the probe
WRONG = "#e34948"       # a scored bit that was decoded wrong
INK, INK2, GRID, NOT_SCORED = "#0b0b0b", "#52514e", "#e4e3df", "#8a8985"
MONTAGE_MM = (0, 4, 8, 10, 12, 14, 16, 20)

plt.rcParams.update({
    "font.size": 9, "axes.labelsize": 9, "axes.titlesize": 9, "xtick.labelsize": 8, "ytick.labelsize": 8,
    "legend.fontsize": 8, "axes.edgecolor": INK2, "axes.labelcolor": INK, "text.color": INK,
    "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "figure.dpi": 100,
})


def location_name(distance):
    return "Baseline (0 mm)" if distance == 0 else f"{distance} mm"


def _save(fig, path_no_ext, formats=("png", "pdf")):
    for ext in formats:
        fig.savefig(f"{path_no_ext}.{ext}", dpi=200 if ext == "png" else None, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def frame_rows(scored):
    rows = []
    for (d, n), r in sorted(scored.items()):
        for i, f in enumerate(r["frames"]):
            rows.append(dict(distance_mm=d, capture=n, frame=i, start_ms=round(f["start"] / ba.PROBE_FS * 1e3, 3),
                             layout="0x10" if f["node"] == 0x10 else "0x11/0x12",
                             scored_bits=f["n_bits"], wrong_bits=f["errors"], no_wrong_bits=int(f["perfect"]),
                             closest_node_incl_id=f"0x{f['node_full']:02X}", wrong_bits_incl_id_crc=f["errors_full"],
                             crc_valid=int(f["ok"])))
    return rows


def capture_rows(scored):
    return [dict(distance_mm=d, capture=n, frames=r["n_frames"], frames_no_wrong_bits=r["n_perfect"],
                 frames_crc_valid=r["n_ok"], scored_bits=r["n_bits"], wrong_bits=r["errors"], ber=r["ber"],
                 ber_incl_id_crc=r["ber_full"]) for (d, n), r in sorted(scored.items())]


def summary_rows(scored, n_boot=2000, seed=0):
    """One row per location, pooled over its captures. The 95% interval is a bootstrap over frames
    (placement held fixed) -- it does not include probe-placement uncertainty."""
    rng = np.random.default_rng(seed)
    out = []
    for d in sorted({k[0] for k in scored}):
        caps = [r for (dd, _), r in sorted(scored.items()) if dd == d]
        frames = [f for r in caps for f in r["frames"]]
        wrong = np.array([f["errors"] for f in frames], float)
        bits = np.array([f["n_bits"] for f in frames], float)
        if len(frames):
            idx = rng.integers(0, len(frames), (n_boot, len(frames)))
            lo, hi = np.percentile(wrong[idx].sum(1) / bits[idx].sum(1), [2.5, 97.5])
            ber = wrong.sum() / bits.sum()
            incl = sum(f["errors_full"] for f in frames) / sum(f["n_bits_full"] for f in frames)
        else:
            ber = lo = hi = incl = float("nan")
        cap_bers = [r["ber"] for r in caps if r["n_bits"]]
        cap_mean = float(np.mean(cap_bers)) if cap_bers else float("nan")
        cap_sd = float(np.std(cap_bers, ddof=1)) if len(cap_bers) > 1 else float("nan")
        out.append(dict(distance_mm=d, captures=len(caps), frames=len(frames),
                        frames_per_capture=round(len(frames) / len(caps), 1), scored_bits=int(bits.sum()),
                        wrong_bits=int(wrong.sum()), ber=ber, ber_capture_mean=cap_mean, ber_capture_sd=cap_sd,
                        ber_ci_low=lo, ber_ci_high=hi, ber_capture_min=min(cap_bers) if cap_bers else float("nan"),
                        ber_capture_max=max(cap_bers) if cap_bers else float("nan"),
                        no_wrong_bits_pct=100 * np.mean([f["perfect"] for f in frames]) if frames else float("nan"),
                        crc_valid_pct=100 * np.mean([f["ok"] for f in frames]) if frames else float("nan"),
                        ber_incl_id_crc=incl))
    return out


def bit_position_errors(scored):
    """Error rate at each wire-bit position of the frame (scored bits only), per location. Uses frames in the
    0x11/0x12 layout, which share bit positions; 0x10-layout frames (rare, mostly noise) are left out."""
    truth, mask = ba.TRUTH[0x11], ba.MASK[0x11]
    length = len(truth)
    out = {}
    for d in sorted({k[0] for k in scored}):
        wrong, total, used, skipped = np.zeros(length), np.zeros(length), 0, 0
        for (dd, _), r in scored.items():
            if dd != d:
                continue
            for f in r["frames"]:
                if f["node"] == 0x10:
                    skipped += 1
                    continue
                wrong += (f["bits"][:length] != truth) & mask
                total += mask
                used += 1
        out[d] = (wrong, total, used, skipped)
    return out


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def write_bit_position_csv(path, positions):
    fields = ba.build_frame(0x11)[1]
    rows = []
    for d, (wrong, total, used, skipped) in positions.items():
        for k in range(len(fields)):
            rows.append(dict(distance_mm=d, wire_bit=k, field=fields[k], scored=int(ba.MASK[0x11][k]),
                             frames_used=used, wrong=int(wrong[k]), compared=int(total[k]),
                             error_rate=(wrong[k] / total[k]) if total[k] else ""))
    write_csv(path, rows)


def _fmt(x, nd=4):
    return "n/a" if x != x else f"{x:.{nd}f}"


def write_result_tables(results_dir, summary):
    header = ["Distance (mm)", "Captures", "Frames", "Scored bits", "BER", "SD across captures", "95% CI (frames)",
              "No wrong bits (%)", "Valid CRC (%)"]
    body = [[("0 (baseline)" if s["distance_mm"] == 0 else str(s["distance_mm"])), str(s["captures"]), str(s["frames"]),
             f"{s['scored_bits']:,}", _fmt(s["ber"]), _fmt(s["ber_capture_sd"]),
             f"{_fmt(s['ber_ci_low'])}-{_fmt(s['ber_ci_high'])}",
             f"{s['no_wrong_bits_pct']:.0f}", f"{s['crc_valid_pct']:.0f}"] for s in summary]
    md = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(r) + " |" for r in body]
    with open(os.path.join(results_dir, "results_table.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    tex = ["% requires \\usepackage{booktabs}", "\\begin{tabular}{rrrrrrrrr}", "\\toprule",
           " & ".join(h.replace("%", "\\%") for h in header) + " \\\\", "\\midrule"]
    tex += [" & ".join(c.replace("0 (baseline)", "0 (baseline)").replace("-", "--") for c in r) + " \\\\" for r in body]
    tex += ["\\bottomrule", "\\end{tabular}"]
    tex = [line.replace(",", "{,}") if line.count("&") else line for line in tex]
    with open(os.path.join(results_dir, "results_table.tex"), "w") as f:
        f.write("\n".join(tex) + "\n")


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------

def _xticks(ax, distances):
    ax.set_xticks(distances)
    ax.set_xticklabels([f"{d}\n(baseline)" if d == 0 else str(d) for d in distances])


def fig_ber_vs_distance(path, summary, scored, chance):
    d = np.array([s["distance_mm"] for s in summary])
    ber = np.array([s["ber"] for s in summary])
    mean = np.array([s["ber_capture_mean"] for s in summary])
    sd = np.nan_to_num(np.array([s["ber_capture_sd"] for s in summary]))
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8.4, 5.6), sharex=True,
                                 gridspec_kw=dict(height_ratios=[2.2, 1.2], hspace=0.1))
    for (dd, _), r in scored.items():
        if r["n_bits"]:
            a1.plot(dd, r["ber"], "o", ms=3.5, color=DECODED, alpha=0.35, mew=0)
    a1.errorbar(d, mean, yerr=[np.minimum(sd, mean), sd], fmt="-o", color=DECODED, ms=5, lw=1.5, capsize=2)
    a1.axhline(chance, color=INK2, ls="--", lw=1)
    a1.text(d.max(), chance + 0.012, f"chance level ({chance:.2f})", ha="right", color=INK2, fontsize=8)
    a1.legend(handles=[Line2D([], [], color=DECODED, marker="o", ms=5, lw=1.5, label="mean BER over the location's captures (bars: +/-1 SD across captures)"),
                       Line2D([], [], color=DECODED, marker="o", ms=3.5, lw=0, alpha=0.5, label="BER of each capture")],
              loc="upper left", frameon=False)
    a1.set_ylabel("Bit error rate (ID-agnostic)")
    a1.set_ylim(0, 0.56)
    a1.margins(x=0.03)
    a2.plot(d, [s["no_wrong_bits_pct"] for s in summary], "-o", color=DECODED, ms=4, lw=1.5, label="no wrong payload bits")
    a2.plot(d, [s["crc_valid_pct"] for s in summary], "--s", color=INK2, ms=4, lw=1.2, label="valid CRC (ID and CRC included)")
    a2.set_ylabel("Frames decoded (%)")
    a2.set_ylim(-3, 103)
    a2.legend(loc="upper right", frameon=False)
    a2.set_xlabel("Probe distance (mm)")
    _xticks(a2, d)
    _save(fig, path)


def pick_frame(scored, distance):
    """The median frame (by wrong bits) among this location's 0x11-closest frames, so every location shows the same
    reference bits. Returns (capture, frame_index, frame, reference_node)."""
    cands = [(n, i, f) for (dd, n), r in scored.items() if dd == distance
             for i, f in enumerate(r["frames"]) if f["node"] != 0x10]
    preferred = [c for c in cands if c[2]["node_full"] == 0x11]
    pool = sorted(preferred or cands, key=lambda c: (c[2]["errors"], c[0], c[1]))
    if not pool:
        return None
    n, i, f = pool[len(pool) // 2]
    return n, i, f, (0x11 if preferred else f["node"])


def draw_overlay(ax, frame, ref_node):
    """Reference (thick, orange) and decoded (thin, blue, drawn on top) bits on one axis; wrong scored bits shaded."""
    truth, mask = ba.TRUTH[ref_node], ba.MASK[ref_node]
    length = len(truth)
    t = np.arange(length + 1) * ba.BIT_PERIOD * 1e6
    decoded = frame["bits"][:length]
    wrong = (decoded != truth) & mask
    pad = lambda a: np.r_[a, False]
    ax.fill_between(t, -0.2, 1.2, where=pad(~mask), step="post", color=NOT_SCORED, alpha=0.2, lw=0)
    ax.fill_between(t, -0.2, 1.2, where=pad(wrong), step="post", color=WRONG, alpha=0.32, lw=0)
    ax.step(t, np.r_[truth, truth[-1]], where="post", color=REFERENCE, lw=3.4, alpha=0.9)
    ax.step(t, np.r_[decoded, decoded[-1]], where="post", color=DECODED, lw=1.2)
    ax.set_ylim(-0.2, 1.2)
    ax.set_yticks([0, 1])
    ax.set_xlim(-3, t[-1] + 3)
    ax.grid(axis="y", visible=False)
    return int(wrong.sum()), int(mask.sum())


def _legend_handles():
    return [Line2D([], [], color=REFERENCE, lw=3.4, label="Reference (frame the firmware transmits)"),
            Line2D([], [], color=DECODED, lw=1.2, label="Decoded from probe"),
            Patch(color=WRONG, alpha=0.32, label="Wrong bit"),
            Patch(color=NOT_SCORED, alpha=0.2, label="Not scored (ID, CRC)")]


def fig_overlay_montage(path, scored, distances):
    shown = [d for d in MONTAGE_MM if d in distances] or list(distances)
    fig, axes = plt.subplots(len(shown), 1, figsize=(7.4, 1.05 * len(shown) + 1.1), sharex=True)
    axes = np.atleast_1d(axes)
    for ax, d in zip(axes, shown):
        pick = pick_frame(scored, d)
        ax.set_ylabel(location_name(d), rotation=0, ha="right", va="center", labelpad=8, fontsize=8)
        if pick is None:
            ax.text(0.5, 0.5, "no frames detected", ha="center", va="center", transform=ax.transAxes, color=INK2)
            continue
        wrong, n_scored = draw_overlay(ax, pick[2], pick[3])
        ax.text(1.01, 0.5, f"{wrong}/{n_scored}\nwrong", transform=ax.transAxes, ha="left", va="center", fontsize=7.5, color=INK2)
    axes[-1].set_xlabel("Time from start-of-frame (µs)")
    fig.legend(handles=_legend_handles(), loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, 1.02))
    fig.tight_layout(rect=(0, 0, 0.95, 0.93), h_pad=0.4)
    _save(fig, path)


def fig_overlay_single(path, scored, distance, env_ylim):
    pick = pick_frame(scored, distance)
    if pick is None:
        return
    n, i, frame, ref_node = pick
    env = scored[(distance, n)]["envelope"]
    a, b = max(frame["sof"] - 10, 0), min(frame["sof"] + int(ba.SAMPLES_PER_BIT * (len(ba.TRUTH[ref_node]) + 3)), len(env))
    seg = env[a:b] - np.median(env[a:b])
    t = (np.arange(a, b) - frame["sof"]) / ba.PROBE_FS * 1e6
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10, 4.6), sharex=True, gridspec_kw=dict(height_ratios=[1.3, 1], hspace=0.1))
    a1.plot(t, seg, "-", color=DECODED, lw=1)
    a1.set_ylim(*env_ylim)
    a1.set_ylabel("Probe envelope\n(minus its median)")
    wrong, n_scored = draw_overlay(a2, frame, ref_node)
    a2.set_xlabel("Time from start-of-frame (µs)")
    a2.set_ylabel("Bit value")
    a1.set_title(f"{location_name(distance)}  -  capture {n}, frame {i}:  {wrong} of {n_scored} scored bits wrong", fontsize=9)
    a2.legend(handles=_legend_handles(), loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, -0.32))
    fig.savefig(path + ".png", dpi=170, bbox_inches="tight")
    plt.close(fig)


def _envelope_ylim(scored, distances):
    """Same vertical scale for every location's envelope (set by the strongest, closest one)."""
    pick = pick_frame(scored, distances[0])
    if pick is None:
        return (-0.2, 0.2)
    n, _, frame, ref_node = pick
    env = scored[(distances[0], n)]["envelope"]
    a, b = max(frame["sof"] - 10, 0), frame["sof"] + int(ba.SAMPLES_PER_BIT * len(ba.TRUTH[ref_node]))
    seg = env[a:b] - np.median(env[a:b])
    lo, hi = seg.min(), seg.max()
    pad = 0.1 * (hi - lo)
    return (lo - pad, hi + pad)


def fig_bit_position_heatmap(path, positions):
    distances = list(positions)
    length = len(ba.TRUTH[0x11])
    fields = ba.build_frame(0x11)[1]
    mask = ba.MASK[0x11]
    matrix = np.full((len(distances), length), np.nan)
    for r, d in enumerate(distances):
        wrong, total, _, _ = positions[d]
        ok = total > 0
        matrix[r, ok] = wrong[ok] / total[ok]
    cmap = plt.get_cmap("Blues").copy()
    cmap.set_bad("#d9d8d4")
    fig, ax = plt.subplots(figsize=(8.4, 0.3 * len(distances) + 1.9))
    im = ax.imshow(matrix, aspect="auto", cmap=cmap, vmin=0, vmax=0.5, interpolation="nearest")
    ax.set_yticks(range(len(distances)))
    ax.set_yticklabels([location_name(d) for d in distances])
    ax.set_xlabel("Bit position in the frame (wire bits, including stuff bits)")
    ax.grid(False)
    spans = {}
    for k, name in enumerate(fields):
        spans.setdefault(name, [k, k])[1] = k
    labels = {"sof": "SOF", "id": "ID", "ctrl": "ctrl", "data": "data  (CA FE 00 00 00 00 00 00)", "crc": "CRC"}
    sec = ax.secondary_xaxis("top")
    sec.set_xticks([(a + b) / 2 for n, (a, b) in spans.items() if n in labels])
    sec.set_xticklabels([labels[n] for n in spans if n in labels], fontsize=8)
    sec.tick_params(length=0)
    sec.spines["top"].set_visible(False)
    for n, (a, b) in spans.items():
        if n in labels and n != "sof":
            ax.axvline(a - 0.5, color="white", lw=1.2)
    cb = fig.colorbar(im, ax=ax, pad=0.015, fraction=0.04)
    cb.set_label("Bit error rate")
    cb.outline.set_visible(False)
    ax.text(0.0, -0.17, "Grey = not scored (ID and CRC differ between the three nodes).", transform=ax.transAxes, fontsize=7.5, color=INK2)
    _save(fig, path)


def fig_ground_truth(path, scope_path):
    data, fs = ba.load_scope_data(scope_path)
    lo, hi = np.percentile(data, 2), np.percentile(data, 98)
    level = (data > (lo + hi) / 2).astype(int)
    sof = np.where(np.diff(level) != 0)[0][0] + 1
    t = (np.arange(len(data)) - sof) / fs * 1e6
    truth = np.array(ba.build_frame_bits(0x10))
    tb = np.arange(len(truth) + 1) * ba.BIT_PERIOD * 1e6
    match, total = ba.check_ground_truth(scope_path)
    fig, ax = plt.subplots(figsize=(10, 2.9))
    ax.plot(t, data, color=INK2, lw=0.9)
    ax.step(tb, lo + np.r_[truth, truth[-1]] * (hi - lo), where="post", color=REFERENCE, lw=2.6, alpha=0.8)
    ax.set_xlim(-12, tb[-1] + 12)
    ax.set_xlabel("Time from start-of-frame (µs)")
    ax.set_ylabel("Oscilloscope voltage (V)")
    ax.legend(handles=[Line2D([], [], color=INK2, lw=0.9, label="Oscilloscope trace (node ID 0x10)"),
                       Line2D([], [], color=REFERENCE, lw=2.6, alpha=0.8, label="Generated frame for ID 0x10")],
              loc="upper center", frameon=False, ncol=2, bbox_to_anchor=(0.5, -0.32))
    ax.text(0.0, 1.05, f"{match} of {total} generated bits match the oscilloscope", transform=ax.transAxes, fontsize=9, weight="bold")
    _save(fig, path)


# ---------------------------------------------------------------------------
# summary.md and driver
# ---------------------------------------------------------------------------

def _farthest_below(summary, limit):
    ok = [s["distance_mm"] for s in summary if s["ber"] == s["ber"] and s["ber"] < limit]
    return f"{max(ok)} mm" if ok else "none tested"


def write_summary_md(path, run_dir, summary, info, chance, scope_check):
    total_frames = sum(s["frames"] for s in summary)
    total_bits = sum(s["scored_bits"] for s in summary)
    gain = info.get("gain_db", "not recorded")
    note = info.get("note", "")
    with open(os.path.join(run_dir, "results", "results_table.md")) as f:
        table = f.read()
    lines = [f"# Sweep summary: {os.path.basename(os.path.normpath(run_dir))}", "",
             "## Setup", "",
             f"- Locations (mm): {', '.join(str(s['distance_mm']) for s in summary)}  (0 = baseline)",
             f"- Captures per location: {info.get('captures_per_location', summary[0]['captures'])}, each "
             f"{info.get('samples_per_capture', 1048576):,} samples at {info.get('sample_rate_hz', 2e6) / 1e6:g} MS/s "
             f"({info.get('samples_per_capture', 1048576) / info.get('sample_rate_hz', 2e6):.3f} s), centre {info.get('center_freq_hz', 125e6) / 1e6:g} MHz",
             f"- RTL-SDR gain: {gain}" + (" dB" if isinstance(gain, (int, float)) else "") + (f"  ({note})" if note else ""),
             f"- Total: {total_frames:,} frames, {total_bits:,} scored bits", "",
             "## Results (ID-agnostic)", "", table,
             "- **BER**: wrong scored bits / scored bits, pooled over the location's captures.",
             "- **SD across captures**: standard deviation of the per-capture BER over the location's repeat captures. Because the "
             "captures are taken back to back, it measures capture-to-capture noise at one placement, NOT probe-placement repeatability.",
             "- **95% CI (frames)**: bootstrap over frames, placement held fixed. Neither it nor the SD includes probe-placement "
             "uncertainty (about +/-1 mm between sweeps in earlier runs).",
             "- **No wrong bits**: share of frames with zero wrong scored bits. **Valid CRC**: share of frames whose own CRC verifies "
             "(stricter; the ID and CRC bits are included).", f"- **Chance level** (decoding random bits): {chance:.3f}.", "",
             "## Quick reads", "",
             f"- Farthest tested distance with BER < 1%: {_farthest_below(summary, 0.01)}",
             f"- Farthest tested distance with BER < 10%: {_farthest_below(summary, 0.10)}",
             f"- Farthest tested distance with BER < 25%: {_farthest_below(summary, 0.25)}", "",
             "## How a bit is scored", "",
             "Envelope (DC removal, magnitude, 750 kHz Butterworth low-pass) -> edge spikes/dips found with adaptive thresholds -> "
             "frame bursts located -> bits read on a 2 us grid from each frame's start-of-frame edge (majority vote per bit) -> "
             "compared with the exact frame the firmware transmits (ID + payload CA FE 00.. + CRC-15 + bit stuffing). The three nodes "
             "(IDs 0x10/0x11/0x12) send the same payload, so the ID and the CRC derived from it are masked out: 82 bits (83 for the 0x10 "
             "layout) are scored per frame. " + (f"The generated 0x10 frame matches the oscilloscope capture on {scope_check[0]}/{scope_check[1]} bits." if scope_check else ""), "",
             "## Figures (draft captions)", "",
             "- `figures/fig1_ber_vs_distance`: BER (top) and share of frames decoded (bottom) versus probe distance. Large dots: mean BER over the location's captures with +/-1 SD across captures; small dots: individual captures; dashed line: chance level.",
             "- `figures/fig2_overlay_montage`: reference and decoded waveforms overlaid, one frame per distance. Each panel shows the median frame (ranked by wrong bits) among that location's frames closest to node 0x11, so every panel uses the same reference bits; it is a typical frame, not the best or worst. Orange (thick): transmitted bits; blue: bits decoded from the probe; red: wrong scored bits; grey: ID/CRC, not scored.",
             "- `figures/overlays/<location>_overlay`: one location in detail, with the probe envelope above (same vertical scale at every location).",
             "- `figures/fig3_error_by_bit_position`: error rate at each bit position of the frame, by distance. Errors concentrate on short, isolated pulses -- the edge-dense CA FE bytes and the single stuff bits inside the zero bytes (stripes every 6 bits at 15 mm) -- while long runs of identical bits decode more reliably.",
             "- `figures/fig4_ground_truth_validation`: generated frame for ID 0x10 overlaid on the oscilloscope trace, validating the reference.", "",
             "## Caveats to state in the paper", "",
             "- One message pattern (payload CA FE 00 00 00 00 00 00); BER depends on edge density, so busier traffic would read higher.",
             "- The ID is excluded from BER by design (all nodes send the same payload); recovering the ID is a separate, harder question (see the Valid CRC column).",
             "- The reference is generated from the firmware's ID/payload; validated against a scope capture for ID 0x10 only.",
             "- Frame detection thins out at the largest distances, so BER there is computed on the strongest frames only.",
             "- Distances were set by hand (about +/-1 mm); one probe, one orientation, one bus."]
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def build(run_dir, scored, chance, scope_path=None, info=None):
    info = info or {}
    results_dir, fig_dir = os.path.join(run_dir, "results"), os.path.join(run_dir, "figures")
    os.makedirs(os.path.join(fig_dir, "overlays"), exist_ok=True)
    os.makedirs(results_dir, exist_ok=True)

    summary = summary_rows(scored)
    positions = bit_position_errors(scored)
    distances = [s["distance_mm"] for s in summary]
    write_csv(os.path.join(results_dir, "ber_vs_distance.csv"), summary)
    write_csv(os.path.join(results_dir, "ber_by_capture.csv"), capture_rows(scored))
    write_csv(os.path.join(results_dir, "per_frame.csv"), frame_rows(scored))
    write_bit_position_csv(os.path.join(results_dir, "ber_by_bit_position.csv"), positions)
    write_result_tables(results_dir, summary)

    fig_ber_vs_distance(os.path.join(fig_dir, "fig1_ber_vs_distance"), summary, scored, chance)
    fig_overlay_montage(os.path.join(fig_dir, "fig2_overlay_montage"), scored, distances)
    ylim = _envelope_ylim(scored, distances)
    for d in distances:
        fig_overlay_single(os.path.join(fig_dir, "overlays", f"{d}mm_overlay"), scored, d, ylim)
    fig_bit_position_heatmap(os.path.join(fig_dir, "fig3_error_by_bit_position"), positions)
    scope_check = None
    if scope_path and os.path.exists(scope_path):
        fig_ground_truth(os.path.join(fig_dir, "fig4_ground_truth_validation"), scope_path)
        scope_check = ba.check_ground_truth(scope_path)
    write_summary_md(os.path.join(run_dir, "summary.md"), run_dir, summary, info, chance, scope_check)
    return summary
