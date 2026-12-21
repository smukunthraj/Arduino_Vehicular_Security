"""
Paper figures and tables for one session (called by run_experiment.py --analyze).

All figures: vector PDF, 3.5 in wide (one IEEE column), same fonts and colours.
    figures/fig_ber_vs_distance.pdf    BER (log) vs distance, stuffed and destuffed, 95% Clopper-Pearson bars
    figures/fig_snr_vs_distance.pdf    envelope SNR vs distance
    figures/fig_ber_vs_bitrate.pdf     BER vs bit rate (5 mm, CAN-H)
    figures/fig_ber_vs_placement.pdf   BER vs placement (5 mm, 500k)
    figures/fig_waveform_overlay.pdf   one frame: oscilloscope, probe envelope, decoded vs transmitted bits
    figures/fig_raw_spectrum.pdf       spectrum of a raw capture (LO feedthrough near 0 Hz)
    results/results_table.md / .tex    one row per condition
"""

import glob
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from scipy.signal import welch

import ber_analysis as ba

STUFFED = "#2a78d6"     # blue
DESTUFFED = "#eb6834"   # orange (blue/orange pair is colour-blind safe; markers and line styles differ too)
WRONG = "#e34948"
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
WIDTH = 3.5

plt.rcParams.update({
    "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8, "xtick.labelsize": 7, "ytick.labelsize": 7,
    "legend.fontsize": 7, "axes.edgecolor": INK2, "axes.labelcolor": INK, "text.color": INK,
    "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.5, "lines.linewidth": 1.1, "lines.markersize": 4,
    "pdf.fonttype": 42, "font.family": "serif",
})


def _save(fig, path):
    fig.savefig(path + ".pdf", bbox_inches="tight")
    fig.savefig(path + ".png", dpi=200, bbox_inches="tight")   # quick look only; use the PDF in the paper
    plt.close(fig)


MIN_DETECTION = 0.10   # conditions where fewer frames than this were detected are not plotted (BER is meaningless)


def _conditions(rows, experiment):
    return [r for r in rows if r["row_type"] == "condition" and experiment in r["experiments"].split("+")
            and not r["detection_rate"] < MIN_DETECTION]          # nan (send rate unknown) is kept


def _ber_series(ax, x, rows, kind, color, marker, ls, label, offset=0.0):
    """Points with 95% CI bars; a condition with zero errors is drawn as an open down-triangle at its upper bound."""
    xs = np.asarray(x, float) + offset
    ber = np.array([r[f"ber_{kind}"] for r in rows])
    lo = np.array([r[f"ber_{kind}_ci_low"] for r in rows])
    hi = np.array([r[f"ber_{kind}_ci_high"] for r in rows])
    ok = np.isfinite(ber)
    xs, ber, lo, hi, rows = xs[ok], ber[ok], lo[ok], hi[ok], [r for r, k in zip(rows, ok) if k]
    nz = ber > 0
    ax.errorbar(xs[nz], ber[nz], yerr=[ber[nz] - lo[nz], hi[nz] - ber[nz]], fmt=marker, ls="none", color=color,
                capsize=2, elinewidth=0.8, label=label)
    if (~nz).any():
        ax.plot(xs[~nz], hi[~nz], "v", mfc="white", color=color, ls="none")
    if ls != "none" and nz.sum() > 1:
        ax.plot(xs[nz], ber[nz], ls=ls, color=color, lw=0.8, alpha=0.7)
    return (~nz).any()


def _ber_axes(ax, any_zero, chance):
    ax.set_yscale("log")
    ax.axhline(chance, color=INK2, ls=":", lw=0.8)
    ax.text(ax.get_xlim()[1], chance * 1.15, "chance", ha="right", va="bottom", fontsize=6.5, color=INK2)
    ax.set_ylabel("Bit error rate")
    handles = [Line2D([], [], color=STUFFED, marker="o", ls="-", label="on-bus bits (stuffed)"),
               Line2D([], [], color=DESTUFFED, marker="s", ls="--", label="stuff bits removed")]
    if any_zero:
        handles.append(Line2D([], [], color=INK2, marker="v", mfc="white", ls="none", label="0 errors: 95% upper bound"))
    ax.legend(handles=handles, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.02), ncol=2,
              handletextpad=0.4, columnspacing=1.0)


def fig_ber_vs_distance(path, rows, chance):
    rows = sorted(_conditions(rows, "distance"), key=lambda r: r["distance_mm"])
    if not rows:
        return
    d = [r["distance_mm"] for r in rows]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.4))
    z1 = _ber_series(ax, d, rows, "stuffed", STUFFED, "o", "-", "stuffed", -0.15)
    z2 = _ber_series(ax, d, rows, "destuffed", DESTUFFED, "s", "--", "destuffed", 0.15)
    ax.set_xlabel("Probe distance from insulation (mm)")
    ax.set_xticks(d)
    _ber_axes(ax, z1 or z2, chance)
    _save(fig, path)


def fig_snr_vs_distance(path, rows):
    rows = sorted(_conditions(rows, "distance"), key=lambda r: r["distance_mm"])
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(WIDTH, 2.0))
    ax.plot([r["distance_mm"] for r in rows], [r["snr_db"] for r in rows], "-o", color=STUFFED)
    ax.set_xlabel("Probe distance from insulation (mm)")
    ax.set_ylabel("Edge SNR (dB)")
    ax.set_xticks([r["distance_mm"] for r in rows])
    _save(fig, path)


def fig_ber_categories(path, rows, experiment, key, order, labels, xlabel, chance):
    rows = [r for r in _conditions(rows, experiment)]
    rows = sorted([r for r in rows if r[key] in order], key=lambda r: order.index(r[key]))
    if not rows:
        return
    x = np.arange(len(rows))
    fig, ax = plt.subplots(figsize=(WIDTH, 2.2))
    z1 = _ber_series(ax, x, rows, "stuffed", STUFFED, "o", "none", "stuffed", -0.08)
    z2 = _ber_series(ax, x, rows, "destuffed", DESTUFFED, "s", "none", "destuffed", 0.08)
    ax.set_xticks(x)
    ax.set_xticklabels([labels[order.index(r[key])] for r in rows])
    ax.set_xlim(-0.5, len(rows) - 0.5)
    ax.set_xlabel(xlabel)
    ax.grid(axis="x", visible=False)
    _ber_axes(ax, z1 or z2, chance)
    _save(fig, path)


def _baseline_capture(caps):
    """Trial 1 of the closest 500 kbit/s CAN-H distance (trial 1, not the best trial, so it is not hand-picked)."""
    base = [c for c in caps if c["bit_rate"] == 500_000 and c["placement"] == "CAN-H"]
    return sorted(base, key=lambda c: (c["distance_mm"], c["trial"]))[0] if base else (caps[0] if caps else None)


def _scope_file(session, cap):
    """The scope trace records only the bus logic, so any capture of it at the same bit rate will do."""
    exact = os.path.join(session, "scope", f"{cap['key']}.mat")
    if os.path.exists(exact):
        return exact
    kbps = cap["bit_rate"] // 1000
    same_rate = sorted(glob.glob(os.path.join(session, "scope", f"{kbps}k_*.mat")))
    return same_rate[0] if same_rate else exact


def fig_waveform_overlay(path, caps, session):
    cap = _baseline_capture(caps)
    if cap is None or not cap["frames"]:
        return
    fs, br = cap["meta"]["sample_rate_hz"], cap["bit_rate"]
    spb = fs / br
    # a frame with errors if there is one (so errors are visible), otherwise the first frame
    # Same node as the oscilloscope capture (so both panels show the same frame bits); among those, the
    # median frame with errors if there are any (so errors are visible), otherwise the first.
    scope_path = _scope_file(session, cap)
    has_scope = os.path.exists(scope_path)
    pool = cap["frames"]
    if has_scope:
        scope_node = ba.check_ground_truth(scope_path, bit_rate=br)[2]
        pool = [f for f in pool if f["node_full"] == scope_node] or pool
    with_err = [f for f in pool if f["errors_all"] > 0]
    frame = sorted(with_err, key=lambda f: f["errors_all"])[len(with_err) // 2] if with_err else pool[0]
    node = frame["node_full"]
    truth = ba.TRUTH[node]
    n = len(truth)
    env = ba.demodulate_envelope(np.load(cap["path"]), fs)
    a, b = max(frame["sof"] - int(4 * spb), 0), min(frame["sof"] + int((n + 4) * spb), len(env))
    t_env = (np.arange(a, b) - frame["sof"]) / fs * 1e6
    tb = np.arange(n + 1) / br * 1e6

    panels = 3 if has_scope else 2
    fig, axes = plt.subplots(panels, 1, figsize=(WIDTH, 0.95 * panels + 0.5), sharex=True)
    k = 0
    if has_scope:
        data, sfs = ba.load_scope_data(scope_path)
        _, _, _, sof = ba.scope_frame_bits(scope_path, br)
        ts = (np.arange(len(data)) - sof) / sfs * 1e6
        axes[0].plot(ts, data, color=INK2, lw=0.7)
        axes[0].set_ylabel("Scope (V)")
        k = 1
    axes[k].plot(t_env, env[a:b] - np.median(env[a:b]), color=STUFFED, lw=0.7)
    axes[k].set_ylabel("Probe\nenvelope")
    axes[k].set_yticks([])
    ax = axes[-1]
    bits = frame["bits"][:n]
    wrong = bits != truth
    ax.fill_between(tb, -0.2, 1.2, where=np.r_[wrong, False], step="post", color=WRONG, alpha=0.3, lw=0)
    ax.step(tb, np.r_[truth, truth[-1]], where="post", color=DESTUFFED, lw=2.4, alpha=0.85)
    ax.step(tb, np.r_[bits, bits[-1]], where="post", color=STUFFED, lw=0.9)
    ax.set_ylim(-0.2, 1.2)
    ax.set_yticks([0, 1])
    ax.set_ylabel("Bit")
    ax.set_xlabel("Time from start of frame (µs)")
    ax.set_xlim(-4 / br * 1e6, (n + 4) / br * 1e6)
    for axx in axes:
        axx.grid(axis="y", visible=False)
    ax.legend(handles=[Line2D([], [], color=DESTUFFED, lw=2.4, label="transmitted"),
                       Line2D([], [], color=STUFFED, lw=0.9, label="decoded from probe"),
                       Patch(color=WRONG, alpha=0.3, label=f"bit error ({int(wrong.sum())})")],
              loc="upper center", bbox_to_anchor=(0.5, -0.55), ncol=3, frameon=False)
    fig.align_ylabels(axes)
    _save(fig, path)
    return dict(capture=os.path.basename(cap["path"]), sof_sample=frame["sof"], node=f"0x{node:02X}",
                errors=int(wrong.sum()), scope=os.path.basename(scope_path) if has_scope else None)


def fig_raw_spectrum(path, caps):
    cap = _baseline_capture(caps)
    if cap is None:
        return
    fs = cap["meta"]["sample_rate_hz"]
    iq = np.load(cap["path"])
    f, p = welch(iq, fs=fs, nperseg=8192, return_onesided=False, detrend=False)
    order = np.argsort(f)
    f, p = f[order], 10 * np.log10(p[order] + 1e-20)
    fig, ax = plt.subplots(figsize=(WIDTH, 2.0))
    ax.plot(f / 1e3, p, color=STUFFED, lw=0.7)
    peak = np.argmax(p)
    ax.annotate("LO feedthrough", xy=(f[peak] / 1e3, p[peak]), xytext=(fs / 1e3 * 0.12, p[peak] - 3),
                fontsize=6.5, color=INK2, arrowprops=dict(arrowstyle="->", color=INK2, lw=0.6))
    ax.set_xlabel(f"Frequency offset from {cap['meta']['center_freq_hz'] / 1e6:g} MHz (kHz)")
    ax.set_ylabel("PSD (dB/Hz, rel.)")
    ax.set_xlim(f[0] / 1e3, f[-1] / 1e3)
    _save(fig, path)


def write_table(results_dir, rows):
    cond = [r for r in rows if r["row_type"] == "condition"]
    cond.sort(key=lambda r: (r["bit_rate"], r["placement"], r["distance_mm"]))
    header = ["Bit rate", "Placement", "Distance (mm)", "Frames", "Detected (%)", "Bits", "BER stuffed (95% CI)",
              "BER destuffed", "FER", "SNR (dB)"]
    sci = lambda x: "0" if x == 0 else f"{x:.1e}"
    body = [[f"{r['bit_rate'] // 1000}k", r["placement"], str(r["distance_mm"]), f"{r['frames']:,}",
             f"{100 * r['detection_rate']:.0f}", f"{r['bits_stuffed']:,}",
             f"{sci(r['ber_stuffed'])} [{sci(r['ber_stuffed_ci_low'])}@@{sci(r['ber_stuffed_ci_high'])}]",
             sci(r["ber_destuffed"]), f"{r['fer']:.3f}", f"{r['snr_db']:.1f}"] for r in cond]
    md = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    md += ["| " + " | ".join(c.replace("@@", ", ") for c in b) + " |" for b in body]
    with open(os.path.join(results_dir, "results_table.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    tex = ["% requires \\usepackage{booktabs}", "\\begin{tabular}{lllrrrrrrr}", "\\toprule",
           " & ".join(h.replace("%", "\\%") for h in header) + " \\\\", "\\midrule"]
    tex += [" & ".join(c.replace(",", "{,}").replace("@@", ", ") for c in b) + " \\\\" for b in body]
    tex += ["\\bottomrule", "\\end{tabular}"]
    with open(os.path.join(results_dir, "results_table.tex"), "w") as f:
        f.write("\n".join(tex) + "\n")


def build(session, caps, rows, scope, out=None):
    out = out or session
    fig_dir, results_dir = os.path.join(out, "figures"), os.path.join(out, "results")
    os.makedirs(fig_dir, exist_ok=True)
    chance = ba.chance_ber(id_agnostic=False)
    fig_ber_vs_distance(os.path.join(fig_dir, "fig_ber_vs_distance"), rows, chance)
    fig_snr_vs_distance(os.path.join(fig_dir, "fig_snr_vs_distance"), rows)
    fig_ber_categories(os.path.join(fig_dir, "fig_ber_vs_bitrate"), rows, "bitrate", "bit_rate",
                       [125_000, 250_000, 500_000, 1_000_000], ["125", "250", "500", "1000"], "Bit rate (kbit/s)", chance)
    fig_ber_categories(os.path.join(fig_dir, "fig_ber_vs_placement"), rows, "placement", "placement",
                       ["CAN-H", "CAN-L", "centered"], ["over CAN-H", "over CAN-L", "centered"], "Probe placement (5 mm)", chance)
    overlay = fig_waveform_overlay(os.path.join(fig_dir, "fig_waveform_overlay"), caps, session)
    fig_raw_spectrum(os.path.join(fig_dir, "fig_raw_spectrum"), caps)
    write_table(results_dir, rows)
    if overlay:
        with open(os.path.join(fig_dir, "fig_waveform_overlay_source.txt"), "w") as f:
            f.write("".join(f"{k}: {v}\n" for k, v in overlay.items()))
