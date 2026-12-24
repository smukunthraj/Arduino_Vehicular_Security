"""
Guided capture session for the inductive CAN probe: distance, bit-rate and placement sweeps.

    python Probe_Processing/run_experiment.py                  start a new session
    python Probe_Processing/run_experiment.py --session DIR    continue a session (captures already on disk are skipped)
    python Probe_Processing/run_experiment.py --session DIR --redo 500k_CAN-H_5mm_t3
                                                               record one capture again
    python Probe_Processing/run_experiment.py --analyze DIR    analyze a session (no SDR needed)
    python Probe_Processing/run_experiment.py --check-sdr 1000 2 s test capture (bit rate in kbit/s), nothing saved
    python Probe_Processing/run_experiment.py --plan           list the steps

The script walks through STEPS below. Before each step it tells you what to set (probe distance,
placement, and when to reflash the boards for a new bit rate), waits for Enter, records TRIALS captures
and prints a quick check of each one. At the prompt:  s = skip this step,  r = redo the previous step,
q = quit (continue later with --session).

Session folder, Probe_Processing/sessions/<date_time>/:
    raw/<condition>_t<n>_probe.npy   IQ samples (complex64, git-ignored)
    raw/<condition>_t<n>.json        sidecar: sample rate / centre frequency / gain read back from the dongle,
                                     host timestamps, condition, firmware settings, git commit
    scope/<condition>.mat (or .csv)  oscilloscope captures you save from the MSO24 (see the prompts)
    results/, figures/, summary.md   written by --analyze
"""

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

import ber_analysis as ba

# ---- the experiment: change here if needed ----------------------------------
DISTANCES_MM = [0, 2, 4, 5, 6, 8, 10, 12, 15, 18, 22]     # distance sweep at 500k, CAN-H
SWEEP_DISTANCE_MM = 5                                    # bit-rate and placement sweeps are done here
TRIALS = 5                                               # captures per condition
CAPTURE_S = 4.0                                          # seconds per capture (~1,700 frames)
GAIN_DB = 20.7                                           # fixed for the whole session
SAMPLE_RATE = {125_000: 2.0e6, 250_000: 2.0e6, 500_000: 2.0e6, 1_000_000: 2.4e6}
CENTER_FREQ = 125e6
TX_PERIOD_MS = 7                                         # must match firmware/CanTx
N_TX_NODES = 3
# -----------------------------------------------------------------------------

BASE_RATE, BASE_PLACEMENT = 500_000, "CAN-H"
WARMUP_S = 0.25           # discarded at the start of every capture (tuner/AGC settling, stale buffers)
CHUNK_BYTES = 256 * 1024  # bytes per USB callback (128k IQ samples)
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PLACEMENT_TEXT = {"CAN-H": "on the CAN-H wire", "CAN-L": "on the CAN-L wire", "centered": "centered between CAN-H and CAN-L"}


def condition_key(bit_rate, placement, distance_mm):
    return f"{bit_rate // 1000}k_{placement}_{distance_mm}mm"


def experiments_of(c):
    """Which sweeps a condition belongs to. The baseline (500k, CAN-H, 5 mm) is shared by all three."""
    out = []
    if c["bit_rate"] == BASE_RATE and c["placement"] == BASE_PLACEMENT:
        out.append("distance")
    if c["placement"] == BASE_PLACEMENT and c["distance_mm"] == SWEEP_DISTANCE_MM:
        out.append("bitrate")
    if c["bit_rate"] == BASE_RATE and c["distance_mm"] == SWEEP_DISTANCE_MM:
        out.append("placement")
    return out


def build_steps():
    """Ordered to need as few reflashes as possible: everything at 500k first, then the other bit rates."""
    steps = [dict(bit_rate=BASE_RATE, placement=BASE_PLACEMENT, distance_mm=d) for d in DISTANCES_MM]
    steps += [dict(bit_rate=BASE_RATE, placement=p, distance_mm=SWEEP_DISTANCE_MM) for p in ("CAN-L", "centered")]
    steps += [dict(bit_rate=r, placement=BASE_PLACEMENT, distance_mm=SWEEP_DISTANCE_MM) for r in (1_000_000, 250_000, 125_000)]
    for s in steps:
        s["key"] = condition_key(s["bit_rate"], s["placement"], s["distance_mm"])
        s["experiments"] = experiments_of(s)
        # oscilloscope validation: once per bit rate, at the sweep distance on CAN-H (includes the baseline)
        s["scope"] = s["placement"] == BASE_PLACEMENT and s["distance_mm"] == SWEEP_DISTANCE_MM
    return steps


def git_commit():
    try:
        sha = subprocess.check_output(["git", "-C", REPO, "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.call(["git", "-C", REPO, "diff", "--quiet", "--", "Probe_Processing/ber_analysis.py",
                                 "Probe_Processing/run_experiment.py", "firmware"]) != 0
        return sha + ("-dirty" if dirty else "")
    except Exception:
        return "unknown"


def capture_path(session, key, trial):
    return os.path.join(session, "raw", f"{key}_t{trial}_probe.npy")


# ---------------------------------------------------------------------------
# SDR
# ---------------------------------------------------------------------------

class Sdr:
    """Opens the dongle only for the length of one capture, so a USB drop-out while you are positioning the
    probe can't break the session. If the USB link fails during a capture it reconnects and tries again."""
    RETRIES = 3

    def __init__(self):
        self.rate = SAMPLE_RATE[BASE_RATE]
        self.dev = None

    def set_rate(self, rate):
        self.rate = rate

    def _open(self):
        from rtlsdr import RtlSdr
        self.dev = RtlSdr()
        self.dev.sample_rate = self.rate
        self.dev.center_freq = CENTER_FREQ
        self.dev.gain = GAIN_DB

    def close(self):
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None

    def record(self, seconds):
        for attempt in range(1, self.RETRIES + 1):
            try:
                self._open()
                return self._record(seconds)
            except Exception as err:          # LibUSBError / IOError when the dongle drops off USB
                print(f"  SDR USB error ({err}); reconnecting, attempt {attempt} of {self.RETRIES}...")
                time.sleep(3)
            finally:
                self.close()
        sys.exit("The RTL-SDR keeps dropping off USB. Plug it straight into the Mac (not through a hub), "
                 "then continue with --session.")

    def _record(self, seconds):
        """Continuous streaming read (librtlsdr async, 15 USB buffers in flight) so long records have no
        gaps between chunks. Returns (iq complex64, info). ``wall_s`` vs ``samples / rate`` shows whether
        the host kept up: a ratio well above 1 means samples were dropped."""
        actual_rate = float(self.dev.sample_rate)
        n_warm = int(WARMUP_S * actual_rate) * 2
        n_bytes = int(seconds * actual_rate) * 2
        need = n_warm + n_bytes
        chunks, got, t_first = [], [0], [None]

        def callback(values, _ctx):
            if t_first[0] is None:
                t_first[0] = time.time()
            chunks.append(bytes(values))
            got[0] += len(values)
            if got[0] >= need:
                self.dev.cancel_read_async()

        host_start = datetime.datetime.now().astimezone()
        t0 = time.time()
        self.dev.read_bytes_async(callback, CHUNK_BYTES)
        t_end = time.time()
        raw = np.frombuffer(b"".join(chunks), dtype=np.uint8)[n_warm:n_warm + n_bytes]
        iq = (raw.astype(np.float32) / 127.5 - 1.0).view(np.complex64)
        streamed_s = (t_end - t_first[0]) if t_first[0] else float("nan")
        expected_s = (got[0] - CHUNK_BYTES) / 2 / actual_rate   # time covered after the first buffer arrived
        info = dict(sample_rate_hz=actual_rate, center_freq_hz=float(self.dev.center_freq),
                    gain_db=float(self.dev.gain), freq_correction_ppm=int(self.dev.freq_correction),
                    samples=int(len(iq)), warmup_samples_discarded=n_warm // 2,
                    host_start=host_start.isoformat(timespec="milliseconds"),
                    host_end=datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"),
                    wall_s=round(t_end - t0, 4), streaming_ratio=round(streamed_s / expected_s, 4) if expected_s > 0 else None)
        return iq, info

    def close(self):
        self.dev.close()


def record_trial(sdr, session, step, trial):
    rate = SAMPLE_RATE[step["bit_rate"]]
    sdr.set_rate(rate)
    iq, info = sdr.record(CAPTURE_S)
    path = capture_path(session, step["key"], trial)
    np.save(path, iq)
    sidecar = dict(condition=dict(experiments=step["experiments"], bit_rate=step["bit_rate"], placement=step["placement"],
                                  distance_mm=step["distance_mm"], payload_mode="FIXED", trial=trial),
                   key=step["key"], sample_rate_requested_hz=rate, center_freq_requested_hz=CENTER_FREQ,
                   gain_requested_db=GAIN_DB, **info,
                   firmware=dict(sketch="firmware/CanTx", node_ids=list(ba.NODE_IDS), tx_period_ms=TX_PERIOD_MS,
                                 payload=" ".join(f"{b:02X}" for b in ba.PAYLOAD)),
                   git_commit=git_commit())
    with open(path.replace("_probe.npy", ".json"), "w") as f:
        json.dump(sidecar, f, indent=2)

    r = ba.score_capture(iq, sample_rate=info["sample_rate_hz"], bit_rate=step["bit_rate"])
    expected = N_TX_NODES * 1000 / TX_PERIOD_MS * len(iq) / info["sample_rate_hz"]
    warn = ""
    if info["streaming_ratio"] and info["streaming_ratio"] > 1.02:
        warn += f"  WARNING: host fell behind the dongle (ratio {info['streaming_ratio']}), samples were likely dropped"
    if r["n_frames"] < 0.5 * expected and step["distance_mm"] <= 10:
        warn += "  WARNING: few frames -- are all three boards sending at this bit rate?"
    print(f"  trial {trial}: {r['n_frames']} frames (~{expected:.0f} sent), {r['polarity']}, BER {r['ber_stuffed']:.4f}, "
          f"SNR {r['snr_db']:.1f} dB{warn}")


# ---------------------------------------------------------------------------
# Guided session
# ---------------------------------------------------------------------------

def instructions(step, prev):
    lines = []
    if prev is None or prev["bit_rate"] != step["bit_rate"]:
        br = f"BR_{step['bit_rate'] // 1000}k"
        if prev is None:
            lines.append(f"Make sure all three CanTx boards are flashed with BIT_RATE {br} (NODE_ID 0x10/0x11/0x12) and powered.")
        else:
            lines.append(f"REFLASH all three CanTx boards with BIT_RATE {br} (keep each board's NODE_ID). "
                         f"Any other node on the bus must use {br} too, or be unplugged.")
    lines.append(f"Put the probe {PLACEMENT_TEXT[step['placement']]}, "
                 + ("touching the insulation (0 mm)." if step["distance_mm"] == 0 else f"{step['distance_mm']} mm from the insulation."))
    return lines


def scope_instructions(session, step):
    spf = 1e6 / step["bit_rate"] * 135
    return [f"OSCILLOSCOPE CHECK: on the MSO24, probe CAN-H (or CAN-L, either works), trigger on the first edge, "
            f"record at least {spf:.0f} us, and save the waveform (File > Save As > Waveform, MATLAB .mat or .csv)",
            f"  to: {os.path.join(session, 'scope', step['key'])}.mat   (copy it there from the USB stick any time before --analyze)"]


def run_session(session, redo=None):
    steps = build_steps()
    os.makedirs(os.path.join(session, "raw"), exist_ok=True)
    os.makedirs(os.path.join(session, "scope"), exist_ok=True)
    if redo:
        key, _, trial = redo.rpartition("_t")
        step = next((s for s in steps if s["key"] == key), None)
        if step is None or not trial.isdigit():
            sys.exit(f"Unknown capture {redo!r}. Names look like {steps[0]['key']}_t1")
        todo = [(step, [int(trial)])]
    else:
        todo = [(s, [t for t in range(1, TRIALS + 1) if not os.path.exists(capture_path(session, s["key"], t))]) for s in steps]

    remaining = sum(len(t) for _, t in todo)
    if remaining == 0:
        print("Every capture in this session is already on disk.")
        return
    print(f"Session: {session}\n{remaining} captures to record, {CAPTURE_S:g} s each, gain {GAIN_DB} dB.")

    sdr = Sdr()
    try:
        i, prev = 0, None
        while i < len(todo):
            step, trials = todo[i]
            if not trials:
                i += 1
                continue
            print(f"\n=== {step['key']}  ({', '.join(step['experiments'])} sweep)  [{len(trials)} capture(s)] ===")
            for line in instructions(step, prev):
                print("  " + line)
            reply = input("  Press Enter to record  [s = skip, r = redo previous step, q = quit]: ").strip().lower()
            if reply == "q":
                break
            if reply == "s":
                i += 1
                continue
            if reply == "r" and i > 0:
                todo[i - 1] = (todo[i - 1][0], list(range(1, TRIALS + 1)))   # record all its trials again
                i -= 1
                continue
            if reply:
                continue
            for t in trials:
                record_trial(sdr, session, step, t)
            if step["scope"] and not redo:
                for line in scope_instructions(session, step):
                    print("  " + line)
                input("  Press Enter when the scope capture is saved: ")
            prev = step
            i += 1
    finally:
        sdr.close()
    print(f"\nDone for now. Analyze with:\n  .venv/bin/python Probe_Processing/run_experiment.py --analyze {session}")


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def legacy_meta(session, path):
    """Metadata for a capture from an older sweep folder (raw/<d>mm_<trial>_probe.npy + run_info.json, no
    per-capture sidecars), e.g. sweeps/2026-10-16_1111: 500 kbit/s, probe over CAN-H. Only what run_info.json
    records is filled in; the firmware's send rate was not recorded, so no detection rate."""
    m = re.match(r"(\d+)mm_(\d+)_probe\.npy$", os.path.basename(path))
    info_path = os.path.join(session, "run_info.json")
    if not m or not os.path.exists(info_path):
        return None
    with open(info_path) as f:
        info = json.load(f)
    c = dict(bit_rate=500_000, placement="CAN-H", distance_mm=int(m.group(1)), trial=int(m.group(2)))
    return dict(condition=c, key=condition_key(500_000, "CAN-H", c["distance_mm"]),
                sample_rate_hz=info["sample_rate_hz"], center_freq_hz=info["center_freq_hz"], gain_db=info.get("gain_db"), firmware=None,
                streaming_ratio=None, legacy=True)


def load_session(session):
    """Score every capture in the session. Returns a list of dicts (sidecar + scores; envelopes dropped)."""
    caps = []
    for path in sorted(glob.glob(os.path.join(session, "raw", "*_probe.npy"))):
        meta_path = path.replace("_probe.npy", ".json")
        if os.path.exists(meta_path):
            with open(meta_path) as f:
                meta = json.load(f)
        else:
            meta = legacy_meta(session, path)
            if meta is None:
                print(f"  skipping {os.path.basename(path)}: no sidecar JSON")
                continue
        c = meta["condition"]
        iq = np.load(path)
        both = {}
        for pol in ("normal", "inverted"):
            both[pol] = ba.score_capture(iq, sample_rate=meta["sample_rate_hz"], bit_rate=c["bit_rate"], polarity=pol)
            for k in ("envelope", "state"):
                both[pol].pop(k)
        r = both["normal"]
        r["_both"] = both
        r.update(meta=meta, path=path, key=meta["key"], trial=c["trial"], bit_rate=c["bit_rate"],
                 placement=c["placement"], distance_mm=c["distance_mm"], experiments=experiments_of(c))
        fw = meta["firmware"]
        r["frames_expected"] = (len(fw["node_ids"]) * 1000 / fw["tx_period_ms"] * r["duration_s"]   # nominal send rate
                                if fw else float("nan"))
        caps.append(r)
    return choose_polarity(caps)


def choose_polarity(caps):
    """One polarity per probe placement (wire), shared by all its distances and trials: the geometry sets it
    (wire under the probe, coil orientation, side of the transmitters), not the distance. Chosen by the total
    number of frames with a valid CRC over all of that placement's captures (ties -> normal)."""
    out = []
    for placement in sorted({c["placement"] for c in caps}):
        group = [c for c in caps if c["placement"] == placement]
        ok = {p: sum(c["_both"][p]["n_ok"] for c in group) for p in ("normal", "inverted")}
        pol = "inverted" if ok["inverted"] > ok["normal"] else "normal"
        print(f"  placement {placement}: polarity {pol} (valid-CRC frames: normal {ok['normal']}, inverted {ok['inverted']})")
        for c in group:
            chosen = dict(c["_both"][pol])
            for k in ("meta", "path", "key", "trial", "bit_rate", "placement", "distance_mm", "experiments", "frames_expected"):
                chosen[k] = c[k]
            out.append(chosen)
    for c in sorted(out, key=lambda c: (c["key"], c["trial"])):
        print(f"  {os.path.basename(c['path'])}: {c['n_frames']} frames, BER {c['ber_stuffed']:.4f}")
    return out


def metric_row(row_type, caps, **ident):
    errors_s, bits_s = sum(c["errors_all"] for c in caps), sum(c["n_all"] for c in caps)
    errors_d, bits_d = sum(c["errors_destuffed"] for c in caps), sum(c["n_destuffed"] for c in caps)
    frames = sum(c["n_frames"] for c in caps)
    expected = sum(c["frames_expected"] for c in caps)
    nan = float("nan")
    lo_s, hi_s = ba.clopper_pearson(errors_s, bits_s)
    lo_d, hi_d = ba.clopper_pearson(errors_d, bits_d)
    cap_bers = [c["ber_stuffed"] for c in caps if c["n_all"]]
    snrs = [c["snr_db"] for c in caps if c["snr_db"] == c["snr_db"]]
    return dict(row_type=row_type, **ident, captures=len(caps),
                sample_rate_hz=caps[0]["meta"]["sample_rate_hz"], seconds=round(sum(c["duration_s"] for c in caps), 3),
                frames=frames, frames_expected=round(expected) if expected == expected else nan,
                detection_rate=frames / expected if expected == expected and expected else nan,
                bits_stuffed=bits_s, errors_stuffed=errors_s, ber_stuffed=errors_s / bits_s if bits_s else nan,
                ber_stuffed_ci_low=lo_s, ber_stuffed_ci_high=hi_s,
                bits_destuffed=bits_d, errors_destuffed=errors_d, ber_destuffed=errors_d / bits_d if bits_d else nan,
                ber_destuffed_ci_low=lo_d, ber_destuffed_ci_high=hi_d,
                ber_id_agnostic=(sum(c["errors"] for c in caps) / sum(c["n_bits"] for c in caps)) if bits_s else nan,
                frame_errors=sum(c["n_frame_errors"] for c in caps),
                fer=sum(c["n_frame_errors"] for c in caps) / frames if frames else nan,
                crc_valid_pct=100 * sum(c["n_ok"] for c in caps) / frames if frames else nan,
                snr_db=float(np.mean(snrs)) if snrs else nan,
                ber_capture_sd=float(np.std(cap_bers, ddof=1)) if len(cap_bers) > 1 else nan,
                streaming_ratio_max=max((c["meta"].get("streaming_ratio") or 0) for c in caps))


def tidy_rows(caps):
    rows = []
    for c in sorted(caps, key=lambda c: (c["key"], c["trial"])):
        rows.append(metric_row("capture", [c], condition=c["key"], experiments="+".join(c["experiments"]),
                               bit_rate=c["bit_rate"], placement=c["placement"], distance_mm=c["distance_mm"], trial=c["trial"],
                               polarity=c["polarity"]))
    for key in sorted({c["key"] for c in caps}):
        group = [c for c in caps if c["key"] == key]
        g = group[0]
        rows.append(metric_row("condition", group, condition=key, experiments="+".join(g["experiments"]),
                               bit_rate=g["bit_rate"], placement=g["placement"], distance_mm=g["distance_mm"], trial="",
                               polarity="+".join(sorted({c["polarity"] for c in group}))))
    return rows


def scope_checks(session):
    out = []
    for path in sorted(glob.glob(os.path.join(session, "scope", "*.mat")) + glob.glob(os.path.join(session, "scope", "*.csv"))):
        key = os.path.splitext(os.path.basename(path))[0]
        bit_rate = int(key.split("k_")[0]) * 1000
        match, total, node = ba.check_ground_truth(path, bit_rate=bit_rate)
        out.append(dict(scope_file=os.path.relpath(path, session), condition=key, bit_rate=bit_rate,
                        node=f"0x{node:02X}", bits_compared=total, bits_matching=match, mismatches=total - match))
        print(f"  scope {key}: generated frame for 0x{node:02X} matches {match}/{total} bits")
    return out


def write_csv(path, rows):
    import csv
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def analyze(session, out=None):
    """Score a session and write results/ and figures/ into ``out`` (default: the session folder)."""
    out = out or session
    print(f"Scoring {session}")
    caps = load_session(session)
    if not caps:
        sys.exit("No captures with sidecars found.")
    os.makedirs(os.path.join(out, "results"), exist_ok=True)
    rows = tidy_rows(caps)
    write_csv(os.path.join(out, "results", "results.csv"), rows)
    scope = scope_checks(session)
    if scope:
        write_csv(os.path.join(out, "results", "scope_validation.csv"), scope)

    import figures
    figures.build(session, caps, rows, scope, out=out)

    print("\n  condition                  frames  detect   BER stuffed (95% CI)              BER destuffed   FER     SNR dB")
    for r in rows:
        if r["row_type"] != "condition":
            continue
        print(f"  {r['condition']:<25} {r['frames']:7d}  {r['detection_rate']:5.2f}   {r['ber_stuffed']:.2e} "
              f"({r['ber_stuffed_ci_low']:.1e} - {r['ber_stuffed_ci_high']:.1e})   {r['ber_destuffed']:.2e}      "
              f"{r['fer']:.3f}   {r['snr_db']:5.1f}")
    print(f"\nResults in {os.path.join(out, 'results')}, figures in {os.path.join(out, 'figures')}")


def check_sdr(bit_rate):
    """Record 2 s, report whether the host kept up and what the probe sees. Saves nothing."""
    sdr = Sdr()
    try:
        sdr.set_rate(SAMPLE_RATE[bit_rate])
        iq, info = sdr.record(2.0)
    finally:
        sdr.close()
    r = ba.score_capture(iq, sample_rate=info["sample_rate_hz"], bit_rate=bit_rate)
    ok = info["streaming_ratio"] is not None and info["streaming_ratio"] <= 1.02
    print(f"sample rate {info['sample_rate_hz']:.0f} S/s, gain {info['gain_db']} dB, {info['samples']:,} samples in "
          f"{info['wall_s']} s, streaming ratio {info['streaming_ratio']} ({'OK, no dropped samples' if ok else 'samples DROPPED'})")
    print(f"{r['n_frames']} frames (~{N_TX_NODES * 1000 / TX_PERIOD_MS * 2:.0f} sent), BER {r['ber_stuffed']:.4f}, SNR {r['snr_db']:.1f} dB")
    # Placement check: decode again letting each frame pick its own polarity, and see whose frames flip.
    a = ba.score_capture(iq, sample_rate=info["sample_rate_hz"], bit_rate=bit_rate, auto_polarity=True)
    flipped = {}
    for f in a["frames"]:
        p = ba.parse_frame(f["bits"])
        if p and p["crc_ok"] and p["id"] in ba.NODE_IDS:
            flipped.setdefault(p["id"], []).append(f["inverted"])
    for node in ba.NODE_IDS:
        v = flipped.get(node, [])
        print(f"  node 0x{node:02X}: {len(v)} frames decoded cleanly" + (f", {100 * np.mean(v):.0f}% of them upside down" if v else ""))
    bad = [n for n in ba.NODE_IDS if flipped.get(n) and np.mean(flipped[n]) > 0.5]
    if bad and len(bad) < len(ba.NODE_IDS):
        print("  PLACEMENT PROBLEM: board(s) " + ", ".join(f"0x{n:02X}" for n in bad) + " are on the other side of the probe "
              "(their current passes the probe in the opposite direction). Move the probe along the bus so that all "
              "three transmitting boards are on the same side of it, e.g. between the last board and the terminating resistor.")
    elif flipped:
        print(f"  Placement OK: all boards' frames have the same polarity ({r['polarity']}; either is fine).")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", help="session folder to continue (default: a new one)")
    parser.add_argument("--redo", metavar="CAPTURE", help="record one capture again, e.g. 500k_CAN-H_5mm_t3")
    parser.add_argument("--analyze", metavar="DIR", help="only analyze a session folder")
    parser.add_argument("--out", metavar="DIR", help="with --analyze: write results/ and figures/ here instead")
    parser.add_argument("--plan", action="store_true", help="print the steps and exit")
    parser.add_argument("--check-sdr", metavar="KBPS", type=int, nargs="?", const=500,
                        help="2 s test capture at the sample rate for this bit rate (default 500); nothing is saved")
    args = parser.parse_args()

    if args.plan:
        for s in build_steps():
            print(f"{s['key']:<22} {TRIALS} x {CAPTURE_S:g} s  {'+'.join(s['experiments']):<26} {'+ scope' if s['scope'] else ''}")
        return
    if args.analyze:
        analyze(args.analyze, args.out)
        return
    if args.check_sdr:
        check_sdr(args.check_sdr * 1000)
        return
    session = args.session or os.path.join(HERE, "sessions", datetime.datetime.now().strftime("%Y-%m-%d_%H%M"))
    try:
        run_session(session, args.redo)
    except (KeyboardInterrupt, EOFError):
        print(f"\nStopped. Continue later with:\n  .venv/bin/python Probe_Processing/run_experiment.py --session {session}")


if __name__ == "__main__":
    main()
