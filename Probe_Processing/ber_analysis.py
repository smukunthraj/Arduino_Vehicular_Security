"""
BER analysis for the inductive CAN probe (RTL-SDR near the CAN lines).

How a capture is scored
  1. Demodulate the IQ samples to an amplitude envelope (DC removal, magnitude, Butterworth low-pass).
     The upconverter's LO leaks through and acts as an AM carrier, so the envelope rises and falls
     with the probe voltage.
  2. Find CAN-frame bursts in the envelope (detect_frames): stretches where the envelope's rolling
     standard deviation is well above its idle level.
  3. Decode each burst. The inductive pickup responds to dI/dt (first-order high-pass, tau = L/R
     = 2 us), so the envelope shows a sharp spike on every rising CAN edge and a dip on every
     falling edge -- it does NOT follow the bus level. edge_events() finds those spikes/dips with
     adaptive thresholds (scaled to the capture's own spike amplitude) and each one sets the bit
     state (spike -> 1, dip -> 0). The first dip in a burst is the start-of-frame edge, which fixes
     the bit grid; each bit is decided by a majority vote over the samples in its bit window.
     Frames sent back to back (after arbitration) share one burst; every start-of-frame in the
     burst is decoded.
  4. Compare every decoded frame against the exact bits the firmware transmits (build_frame:
     ID + payload + CRC-15 + bit stuffing). All nodes send the same payload, so each frame is
     scored against whichever node's frame it matches best (whole frame, ID and CRC included).

Metrics per frame (all against that node's frame, SOF through the CRC delimiter):
  errors_all / n_all          every wire bit, stuff bits included  -> "BER (stuffed)", the headline
  errors_destuffed / n_destuffed  only the bits that are not stuff bits -> "BER (destuffed)"
  errors / n_bits             only the bits all nodes share (SOF, control, payload) -> "ID-agnostic",
                              kept for comparison with the October 2026 sweep

Everything that depends on timing takes ``sample_rate`` and ``bit_rate``; nothing assumes 2 MS/s or
500 kbit/s except the defaults.
"""

import numpy as np
import scipy.io
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, filtfilt, find_peaks
from scipy.stats import beta

BIT_RATE = 500e3
BIT_PERIOD = 1 / BIT_RATE            # 2 us at the default bit rate
PROBE_FS = 2e6                       # default; real captures carry their own rate in the sidecar JSON
SAMPLES_PER_BIT = PROBE_FS * BIT_PERIOD

# What the transmit nodes send (see firmware/CanTx): same payload, IDs 0x10/0x11/0x12
PAYLOAD = (0xCA, 0xFE, 0, 0, 0, 0, 0, 0)
NODE_IDS = (0x10, 0x11, 0x12)
PROBE_TAU = 2e-6  # pickup time constant L/R = 0.1 mH / 50 ohm
TAIL_BITS = 12   # after the CRC delimiter: ACK slot, ACK delimiter, 7-bit EOF, 3-bit intermission


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_probe_iq(path):
    return np.load(path)


def load_scope_data(path):
    """An oscilloscope trace saved on the Tektronix MSO24: MATLAB ``.mat`` (fields ``data`` and
    ``sampleInterval``) or ``.csv`` (header lines, then time,voltage rows). Returns (volts, sample_rate)."""
    if path.lower().endswith(".csv"):
        rows = []
        with open(path) as f:
            for line in f:
                parts = line.strip().split(",")
                try:
                    rows.append((float(parts[-2]), float(parts[-1])))
                except (ValueError, IndexError):
                    continue          # header line
        t, data = np.array(rows).T
        return data, float(1.0 / np.median(np.diff(t)))
    mat = scipy.io.loadmat(path)
    data = mat["data"].squeeze()
    sample_rate = float(1.0 / mat["sampleInterval"].squeeze())
    return data, sample_rate


def scope_logic(data):
    """Scope trace -> logic level (1 = recessive), threshold at the midpoint of the two levels. The record
    starts on an idle (recessive) bus, which sets the polarity, so CAN-H and CAN-L both work."""
    lo, hi = np.percentile(data, 2), np.percentile(data, 98)
    level = (data > (lo + hi) / 2).astype(int)
    if level[: max(len(level) // 100, 5)].mean() < 0.5:
        level = 1 - level
    return level


# ---------------------------------------------------------------------------
# Step 1: envelope
# ---------------------------------------------------------------------------

def demodulate_envelope(samples, sample_rate=PROBE_FS, cutoff_hz=750e3, order=4):
    """DC-removal + magnitude + Butterworth low-pass (zero-phase)."""
    magnitude = np.abs(samples - np.mean(samples))
    b, a = butter(order, cutoff_hz / (sample_rate / 2), btype="low")
    return filtfilt(b, a, magnitude)


# ---------------------------------------------------------------------------
# Step 2: frame bursts
# ---------------------------------------------------------------------------

def detect_frames(envelope, sample_rate=PROBE_FS, bit_rate=BIT_RATE, min_frame_bits=50, max_frame_bits=1000,
                  merge_gap_bits=20, threshold_ratio=1.5):
    """Find CAN-frame bursts: stretches where the envelope's rolling standard deviation (10-bit window)
    exceeds ``threshold_ratio`` x its idle level (the median). Bursts shorter than ``min_frame_bits``
    (glitches) or longer than ``max_frame_bits`` (AGC steps; several back-to-back frames fit) and bursts
    touching either end of the record are dropped. Returns [(start_sample, end_sample), ...]."""
    spb = sample_rate / bit_rate
    window = max(int(round(10 * spb)), 3) | 1
    mean = uniform_filter1d(envelope, size=window, mode="nearest")
    mean_sq = uniform_filter1d(envelope ** 2, size=window, mode="nearest")
    local_std = np.sqrt(np.maximum(mean_sq - mean ** 2, 0))
    active = local_std > threshold_ratio * np.median(local_std)

    edges = np.diff(np.r_[0, active.astype(np.int8), 0])
    starts, ends = np.where(edges == 1)[0], np.where(edges == -1)[0]
    if len(starts) == 0:
        return []
    merge_gap = merge_gap_bits * spb
    bursts = [[starts[0], ends[0]]]
    for start, end in zip(starts[1:], ends[1:]):
        if start - bursts[-1][1] < merge_gap:
            bursts[-1][1] = end
        else:
            bursts.append([start, end])
    lo, hi = min_frame_bits * spb, max_frame_bits * spb
    return [(int(s), int(e)) for s, e in bursts if lo <= e - s <= hi and s > 0 and e < len(envelope)]


# ---------------------------------------------------------------------------
# Step 3: edge decoding
# ---------------------------------------------------------------------------

def edge_slope(envelope):
    """Smoothed first difference of the envelope (kernel [0.25, 0.5, 0.25])."""
    return np.convolve(np.diff(envelope, prepend=envelope[0]), [0.25, 0.5, 0.25], "same")


def edge_events(envelope, frac=0.4, floor_k=3.0, min_gap=3, refractory=0, decay_window=0, decay_ratio=0.5):
    """Locate the spikes (rising CAN edges) and dips (falling edges) in the envelope.

    Works on the smoothed first difference. Per polarity, the detection threshold is ``frac``
    x the 90th-percentile peak height (so it scales with signal strength), but never below
    ``floor_k`` x the idle noise (robust MAD estimate). ``min_gap`` and ``refractory`` are in samples.
    Returns (sample_indices, polarity) with polarity 1 = rising.
    """
    d = edge_slope(envelope)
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
    idx, pol = np.array(idx, dtype=int)[order], np.array(pol, dtype=int)[order]
    if refractory and len(idx):
        # The pickup's response to an edge is a spike that decays back with tau = 2 us; the decay
        # (and the filter's rebound) can look like an edge of the opposite polarity right after the
        # real one. Drop an edge that follows an opposite-polarity edge by less than ``refractory``
        # samples (no real CAN edge pair is closer than one bit).
        # Beyond that, up to ``decay_window`` samples (about 2 tau) after an edge, an opposite-polarity edge
        # must be at least ``decay_ratio`` times as steep as that edge; weaker ones are the decay.
        height = np.abs(d[idx])
        keep = np.ones(len(idx), dtype=bool)
        last_i, last_p, last_h = idx[0], pol[0], height[0]
        for k in range(1, len(idx)):
            if pol[k] != last_p:
                gap = idx[k] - last_i
                if gap < refractory or (gap < decay_window and height[k] < decay_ratio * last_h):
                    keep[k] = False
                    continue
            last_i, last_p, last_h = idx[k], pol[k], height[k]
        idx, pol = idx[keep], pol[keep]
    return idx, pol


def edge_min_gap(samples_per_bit):
    """Smallest spacing between two same-polarity edges: 3/4 of a bit (3 samples at 4 samples/bit)."""
    return max(1, int(round(0.75 * samples_per_bit, 3)))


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


def pick_sof(sel, height, weak_ratio=0.5):
    """Index of the start-of-frame among the edges ``sel`` found at the start of a frame (any polarity):
    the first one, unless it is less than ``weak_ratio`` times as steep as the edge after it -- then it is
    noise just before the frame and the next edge is the SOF."""
    k = sel[0]
    if len(sel) > 1 and height[k] < weak_ratio * height[sel[1]]:
        k = sel[1]
    return k


def decode_frames(samples, n_bits, threshold_ratio=1.5, sample_rate=PROBE_FS, bit_rate=BIT_RATE, auto_polarity=False,
                  decay_tau_mult=2.0, decay_ratio=0.5, invert_all=False):
    """Decode every frame in a capture into ``n_bits`` bits.

    Returns (frames, envelope, state, bursts) where each frame is a dict with its burst's sample range,
    its start-of-frame sample ``sof``, the decoded ``bits`` and ``inverted``. A burst can hold several
    frames sent back to back; after each frame the search for the next start-of-frame resumes past the
    frame's ACK, EOF and intermission.

    Polarity: a transmitter's current flows from it toward both terminations, so the current past the
    probe -- and the sign of every spike -- depends on which side of the probe the transmitting node is.
    The measurements place the probe so that every transmitter is on the same side (all frames start with
    a dip). auto_polarity=True instead takes each frame's first edge as its SOF whatever its sign and
    inverts frames that start with a spike (pick_sof); it works at close range but noise edges fool it at
    low SNR, so it is a diagnostic (run_experiment.py --check-sdr), not part of the scoring.
    """
    spb = sample_rate / bit_rate
    envelope = demodulate_envelope(samples, sample_rate)
    # Windows in samples, rounded to 1/1000 sample: the dongle's real rate (e.g. 2,000,000.05 S/s) must not
    # move a window edge from exactly 3 samples to 3.0000001 and change which edges are kept.
    idx, pol = edge_events(envelope, min_gap=edge_min_gap(spb), refractory=round(0.75 * spb, 3),
                           decay_window=round(decay_tau_mult * PROBE_TAU * sample_rate, 3), decay_ratio=decay_ratio)
    state = edge_state(len(envelope), idx, pol)
    height = np.abs(edge_slope(envelope)[idx])
    if auto_polarity:
        starts_all, start_pol = idx, pol
    else:
        sof_pol = 1 if invert_all else 0          # inverted capture: the SOF shows as a spike
        starts_all, start_pol = idx[pol == sof_pol], pol[pol == sof_pol]
    margin = 5 * spb                       # 20 samples at 500 kbit/s and 2 MS/s
    # Start-of-frame to where the search for the next one may begin: past this frame's ACK slot (its last
    # falling edge, at most n_bits after SOF) and 3 bits before the earliest next SOF (a frame one bit
    # shorter than n_bits, + ACK slot/delimiter, EOF and intermission).
    span = (n_bits + TAIL_BITS - 4) * spb
    need = int(np.ceil(n_bits * spb)) + 1

    bursts = detect_frames(envelope, sample_rate, bit_rate, threshold_ratio=threshold_ratio)
    frames = []
    for start, end in bursts:
        search = start - margin
        first = True
        while True:
            sel = np.flatnonzero((starts_all >= search) & (starts_all <= end + margin))
            if len(sel) == 0:
                break
            k = sel[0]
            if auto_polarity:
                k = pick_sof(sel, height)
            sof = int(starts_all[k])
            inverted = bool(start_pol[k] == 1)
            # a following frame needs room to be a frame (its burst extends well past its SOF)
            if not first and sof > end - 40 * spb:
                break
            if sof + need >= len(state):
                break
            bits = majority_bits(state, sof, spb, n_bits)
            frames.append(dict(start=start, end=end, sof=sof, inverted=inverted, bits=1 - bits if inverted else bits))
            first = False
            search = sof + span
    return frames, envelope, state, bursts


# ---------------------------------------------------------------------------
# CAN framing: ground truth and CRC check
# ---------------------------------------------------------------------------

def crc15(bits):
    """CAN CRC-15, polynomial 0x4599, initial value 0."""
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


def frame_layout(can_id, data=PAYLOAD):
    """Exact bits on the bus for a standard data frame, SOF through the CRC delimiter (the part driven by
    the transmitter; the ACK slot is driven by the receivers). Returns (bits, fields, is_stuff):
    ``fields`` names the part of the frame each wire bit belongs to (a stuff bit takes the field of the
    bit before it): sof / id / ctrl (RTR, IDE, r0, DLC) / data / crc / delim. ``is_stuff`` marks the
    stuff bits."""
    bits = [0] + [int(c) for c in f"{can_id:011b}"] + [0, 0, 0] + [int(c) for c in f"{len(data):04b}"]
    fields = ["sof"] + ["id"] * 11 + ["ctrl"] * 7
    for byte in data:
        bits += [int(c) for c in f"{byte:08b}"]
        fields += ["data"] * 8
    bits += [int(c) for c in f"{crc15(bits):015b}"]
    fields += ["crc"] * 15

    out, out_fields, is_stuff, run, last = [], [], [], 0, None
    for bit, field in zip(bits, fields):
        out.append(bit)
        out_fields.append(field)
        is_stuff.append(False)
        run = run + 1 if bit == last else 1
        last = bit
        if run == 5:
            out.append(1 - bit)
            out_fields.append(field)
            is_stuff.append(True)
            last, run = 1 - bit, 1
    return out + [1], out_fields + ["delim"], is_stuff + [False]


def build_frame(can_id, data=PAYLOAD):
    """(bits, fields) of frame_layout, SOF through the CRC delimiter."""
    bits, fields, _ = frame_layout(can_id, data)
    return bits, fields


def build_frame_bits(can_id, data=PAYLOAD):
    return build_frame(can_id, data)[0]


def bus_frame_bits(can_id, data=PAYLOAD):
    """The full frame as it appears on the bus with a receiver present: SOF .. CRC delimiter, ACK slot
    (dominant, driven by the receivers), ACK delimiter and 7-bit EOF."""
    return build_frame_bits(can_id, data) + [0, 1] + [1] * 7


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


def scope_frame_bits(scope_path, bit_rate=BIT_RATE):
    """The first frame in an oscilloscope capture, decided bit by bit (majority vote) from its start-of-frame
    edge (scope_logic: clean threshold; the scope is high-SNR). Returns
    (bits, level, fs, sof_sample)."""
    data, fs = load_scope_data(scope_path)
    level = scope_logic(data)
    edges = np.where(np.diff(level) != 0)[0] + 1
    spb = fs / bit_rate
    sof = edges[0]
    n_bits = int(round((edges[-1] - sof) / spb))
    return majority_bits(level, sof, spb, n_bits), level, fs, sof


def check_ground_truth(scope_path, can_id=None, bit_rate=BIT_RATE):
    """Generated frame vs the oscilloscope capture -> (matching_bits, compared_bits, node).
    With can_id=None the node whose frame matches best is used."""
    scope = scope_frame_bits(scope_path, bit_rate)[0]
    best = None
    for node in ([can_id] if can_id is not None else NODE_IDS):
        truth = build_frame_bits(node)
        n = min(len(truth), len(scope))
        match = int(np.sum(np.array(truth[:n]) == scope[:n]))
        if best is None or match > best[0]:
            best = (match, n, node)
    return best


# ---------------------------------------------------------------------------
# Step 4: score a capture
# ---------------------------------------------------------------------------

TRUTH, MASK, STUFF = {}, {}, {}
for _id in NODE_IDS:
    _bits, _fields, _stuff = frame_layout(_id)
    TRUTH[_id] = np.array(_bits)
    # ID-agnostic scoring: only the bits every node shares (the ID differs by design and the CRC is
    # computed from the ID, so both are excluded; the CRC delimiter is excluded too).
    MASK[_id] = np.array([f in ("sof", "ctrl", "data") for f in _fields])
    STUFF[_id] = np.array(_stuff)
N_BITS = max(len(t) for t in TRUTH.values())


def closest_truth(bits, id_agnostic=True):
    """Which node's frame ``bits`` most resembles, and the errors against it.

    id_agnostic=True  compares only the ID-independent bits (SOF, control, payload) and never looks
                      at the ID or CRC. Returns (node, errors, bits compared).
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


def estimate_snr_db(envelope, bursts, sample_rate=PROBE_FS, bit_rate=BIT_RATE):
    """SNR of the envelope: signal power = envelope variance inside frame bursts minus the variance in the
    idle gaps between them; noise power = the idle variance. Idle samples within 10 bits of a burst are
    left out. Returns (snr_db, active_var, idle_var); snr_db is nan when it cannot be estimated."""
    guard = int(10 * sample_rate / bit_rate)
    active = np.zeros(len(envelope), dtype=bool)
    near = np.zeros(len(envelope), dtype=bool)
    for s, e in bursts:
        active[s:e] = True
        near[max(s - guard, 0):e + guard] = True
    idle = ~near
    if active.sum() < 10 or idle.sum() < 10:
        return float("nan"), float("nan"), float("nan")
    idle_var = float(np.var(envelope[idle]))
    active_var = float(np.mean((envelope[active] - np.mean(envelope[idle])) ** 2))
    signal = active_var - idle_var
    snr = 10 * np.log10(signal / idle_var) if signal > 0 and idle_var > 0 else float("nan")
    return float(snr), active_var, idle_var


def estimate_edge_snr_db(envelope, bursts):
    """Edge SNR: 20 log10(edge strength / noise) on the slope signal the decoder thresholds. Edge strength =
    90th percentile of the slope peaks (either sign, above 3x noise) inside frame bursts; noise = robust
    (MAD) standard deviation of the slope over the whole capture. nan when fewer than 10 peaks are found."""
    d = np.abs(edge_slope(envelope))
    noise = 1.4826 * np.median(np.abs(edge_slope(envelope) - np.median(edge_slope(envelope))))
    peaks, _ = find_peaks(d, height=3 * noise)
    inside = np.zeros(len(peaks), dtype=bool)
    for s, e in bursts:
        inside |= (peaks >= s) & (peaks < e)
    if inside.sum() < 10 or noise <= 0:
        return float("nan")
    return float(20 * np.log10(np.percentile(d[peaks[inside]], 90) / noise))


def score_frame(bits):
    """All per-frame scores for one decoded frame (see the module docstring)."""
    f = {}
    f["node"], f["errors"], f["n_bits"] = closest_truth(bits)
    f["node_full"], f["errors_full"], f["n_bits_full"] = closest_truth(bits, id_agnostic=False)
    truth, stuffed = TRUTH[f["node_full"]], STUFF[f["node_full"]]
    wrong = bits[:len(truth)] != truth
    f["errors_all"], f["n_all"] = int(wrong.sum()), len(truth)
    f["errors_destuffed"], f["n_destuffed"] = int((wrong & ~stuffed).sum()), int((~stuffed).sum())
    f["ok"] = frame_ok(bits)          # stricter, independent check: valid CRC + known ID + payload
    f["perfect"] = f["errors"] == 0   # no wrong bits among the ID-agnostic bits
    f["frame_error"] = f["errors_all"] > 0
    return f


def score_capture(samples, threshold_ratio=1.5, sample_rate=PROBE_FS, bit_rate=BIT_RATE, auto_polarity=False,
                  polarity="auto"):
    """Decode every frame in a capture and score it (see the module docstring for the metrics).

    polarity: "normal" (SOF = dip), "inverted" (SOF = spike, every bit inverted), or "auto": decode both ways
    and keep "inverted" only if it gives at least 5 frames with a valid CRC and at least twice as many as
    "normal". The whole capture shares one
    polarity: it is set by the wire under the probe (CAN-L current flows opposite to CAN-H), the coil
    orientation and which side of the probe the transmitters are on."""
    if polarity == "auto" and not auto_polarity:
        a = score_capture(samples, threshold_ratio, sample_rate, bit_rate, polarity="normal")
        b = score_capture(samples, threshold_ratio, sample_rate, bit_rate, polarity="inverted")
        # switch only on clear evidence: at long range almost nothing decodes either way
        return b if b["n_ok"] >= max(5, 2 * a["n_ok"]) else a
    frames, envelope, state, bursts = decode_frames(samples, N_BITS, threshold_ratio, sample_rate, bit_rate,
                                                    auto_polarity, invert_all=polarity == "inverted")
    for f in frames:
        f.update(score_frame(f["bits"]))
    total = lambda key: sum(f[key] for f in frames)
    rate = lambda e, n: e / n if n else float("nan")
    snr_db = estimate_edge_snr_db(envelope, bursts)
    out = dict(frames=frames, envelope=envelope, state=state, bursts=bursts, n_frames=len(frames),
               n_ok=total("ok"), n_perfect=total("perfect"), n_frame_errors=total("frame_error"),
               n_inverted=total("inverted"), polarity="per-frame" if auto_polarity else polarity,
               snr_db=snr_db, duration_s=len(samples) / sample_rate, sample_rate=sample_rate, bit_rate=bit_rate)
    for key, n_key in (("errors", "n_bits"), ("errors_full", "n_bits_full"), ("errors_all", "n_all"),
                       ("errors_destuffed", "n_destuffed")):
        out[key], out[n_key] = total(key), total(n_key)
    out["ber"] = rate(out["errors"], out["n_bits"])                       # ID-agnostic (October 2026 headline)
    out["ber_full"] = rate(out["errors_full"], out["n_bits_full"])
    out["ber_stuffed"] = rate(out["errors_all"], out["n_all"])            # new headline
    out["ber_destuffed"] = rate(out["errors_destuffed"], out["n_destuffed"])
    out["fer"] = rate(out["n_frame_errors"], len(frames))
    return out


def clopper_pearson(errors, n, confidence=0.95):
    """Exact (Clopper-Pearson) binomial interval for errors/n. With 0 errors the upper bound is about 3/n."""
    if n == 0:
        return float("nan"), float("nan")
    alpha = 1 - confidence
    lo = 0.0 if errors == 0 else float(beta.ppf(alpha / 2, errors, n - errors + 1))
    hi = 1.0 if errors == n else float(beta.ppf(1 - alpha / 2, errors + 1, n - errors))
    return lo, hi


def chance_ber(n_frames=3000, seed=0, id_agnostic=True):
    """BER you would score by decoding pure noise (random bits, same scoring)."""
    rng = np.random.default_rng(seed)
    errors = bits = 0
    for _ in range(n_frames):
        _, err, n = closest_truth(rng.integers(0, 2, N_BITS), id_agnostic)
        errors += err
        bits += n
    return errors / bits
