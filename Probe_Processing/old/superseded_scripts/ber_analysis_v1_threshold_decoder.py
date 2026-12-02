"""
BER analysis pipeline comparing RTL-SDR probe captures against oscilloscope
ground truth for a 500 kbps CAN signal.

Pipeline (per capture pair):
  1. Demodulate the probe IQ to an amplitude envelope (DC removal + Butterworth LPF)
  2. Adaptively binarize both the probe envelope and the scope trace
  3. Auto-align the two bitstreams via cross-correlation
  4. Resample both to one bit-decision per 2 us (500 kbps) using majority voting
  5. Compute the bit error rate between the two resulting bitstreams
  6. Plot the aligned waveforms and report/save the BER

Run directly to process the default probe/scope pair, or call process_pair()
for each entry in a list of (probe_path, scope_path, label) to build a
BER-vs-condition sweep.
"""

import os

import numpy as np
import scipy.io
import matplotlib.pyplot as plt
from scipy.signal import butter, filtfilt, correlate
from scipy.ndimage import uniform_filter1d

BIT_RATE = 500e3
BIT_PERIOD = 1 / BIT_RATE  # 2 us


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_probe_iq(path, sample_rate=2e6):
    samples = np.load(path)
    return samples, sample_rate


def load_scope_data(path):
    mat = scipy.io.loadmat(path)
    time = mat["time"].squeeze()
    data = mat["data"].squeeze()
    sample_interval = mat["sampleInterval"].squeeze()
    sample_rate = float(1.0 / sample_interval)
    return time, data, sample_rate


# ---------------------------------------------------------------------------
# Step 1: demodulate probe IQ to an envelope
# ---------------------------------------------------------------------------

def demodulate_envelope(samples, sample_rate, cutoff_hz=750e3, order=4):
    """DC-removal + magnitude + Butterworth low-pass filter."""
    dc_removed = samples - np.mean(samples)
    magnitude = np.abs(dc_removed)

    nyquist = sample_rate / 2
    b, a = butter(order, cutoff_hz / nyquist, btype="low")
    envelope = filtfilt(b, a, magnitude)
    return envelope


def detect_frames(envelope, sample_rate, min_frame_us=100, max_frame_us=500,
                   merge_gap_us=40, threshold_ratio=3.0):
    """Find complete CAN-frame bursts in a probe envelope.

    A frame shows up as a burst where the envelope's rolling standard
    deviation rises above ``threshold_ratio`` times the idle-channel level
    (its median, since idle dominates the record). The default of 3 is low
    enough to find frames in weak captures (low gain, distant probe); the
    duration limits below keep noise bursts from counting as frames. Nearby active stretches are merged, and bursts
    outside ``[min_frame_us, max_frame_us]`` (glitches, SDR start-up
    transients, AGC steps) or touching either end of the record (cut off)
    are dropped.

    Returns a list of (start_index, end_index) sample pairs.
    """
    window = max(int(round(10 * BIT_PERIOD * sample_rate)), 3)
    if window % 2 == 0:
        window += 1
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

    min_len, max_len = min_frame_us * 1e-6 * sample_rate, max_frame_us * 1e-6 * sample_rate
    return [(int(s), int(e)) for s, e in bursts
            if min_len <= e - s <= max_len and s > 0 and e < len(envelope)]


# ---------------------------------------------------------------------------
# Step 2: adaptive thresholding / binarization
# ---------------------------------------------------------------------------

def adaptive_binarize(signal, sample_rate, window_bits=10,
                       noise_window_bits=100, noise_percentile=75, hysteresis_sigma=3.0):
    """Schmitt-trigger style adaptive binarization.

    A short rolling mean (``window_bits``) tracks the slowly-drifting
    baseline. A noise floor is estimated as the ``noise_percentile`` of the
    rolling standard deviation over a much longer window
    (``noise_window_bits``) -- this represents the typical idle-channel
    noise rather than the larger swings during an active frame. The signal
    only flips state when it crosses ``local_mean +/- hysteresis_sigma *
    noise_floor``, so idle-channel noise (which stays within the band)
    doesn't get binarized as spurious bit transitions, while real
    bit-amplitude swings (which exceed the band) do.
    """
    signal = signal.astype(float)

    mean_window = max(int(round(window_bits * BIT_PERIOD * sample_rate)), 3)
    if mean_window % 2 == 0:
        mean_window += 1
    local_mean = uniform_filter1d(signal, size=mean_window, mode="nearest")

    noise_window = max(int(round(noise_window_bits * BIT_PERIOD * sample_rate)), 3)
    if noise_window % 2 == 0:
        noise_window += 1
    m1 = uniform_filter1d(signal, size=noise_window, mode="nearest")
    m2 = uniform_filter1d(signal ** 2, size=noise_window, mode="nearest")
    local_std = np.sqrt(np.maximum(m2 - m1 ** 2, 0))
    noise_floor = np.percentile(local_std, noise_percentile)

    band = hysteresis_sigma * noise_floor
    upper = local_mean + band
    lower = local_mean - band

    bits = np.empty(len(signal), dtype=np.int8)
    state = signal[0] > local_mean[0]
    for i in range(len(signal)):
        if signal[i] > upper[i]:
            state = True
        elif signal[i] < lower[i]:
            state = False
        bits[i] = state
    return bits


# ---------------------------------------------------------------------------
# Step 3: cross-correlation alignment
# ---------------------------------------------------------------------------

def align_signals(probe_bits, probe_fs, scope_bits, scope_fs):
    """Resample both bitstreams to a shared sample rate (over their full,
    generally *different*, durations), then slide the shorter one across
    the longer one to find the best-matching window via cross-correlation.

    Returns (probe_aligned, scope_aligned, common_fs).
    """
    common_fs = max(probe_fs, scope_fs)

    probe_t = np.arange(len(probe_bits)) / probe_fs
    scope_t = np.arange(len(scope_bits)) / scope_fs

    probe_up = (np.interp(np.arange(0, probe_t[-1], 1 / common_fs), probe_t, probe_bits) > 0.5).astype(float)
    scope_up = (np.interp(np.arange(0, scope_t[-1], 1 / common_fs), scope_t, scope_bits) > 0.5).astype(float)

    if len(probe_up) >= len(scope_up):
        long_sig, short_sig, long_is_probe = probe_up, scope_up, True
    else:
        long_sig, short_sig, long_is_probe = scope_up, probe_up, False

    corr = correlate(long_sig - long_sig.mean(), short_sig - short_sig.mean(),
                      mode="valid", method="fft")
    best_offset = int(np.argmax(corr))

    long_aligned = long_sig[best_offset: best_offset + len(short_sig)]
    short_aligned = short_sig

    n = min(len(long_aligned), len(short_aligned))
    long_aligned, short_aligned = long_aligned[:n], short_aligned[:n]

    if long_is_probe:
        probe_aligned, scope_aligned = long_aligned, short_aligned
    else:
        probe_aligned, scope_aligned = short_aligned, long_aligned

    return probe_aligned.astype(np.int8), scope_aligned.astype(np.int8), common_fs


# ---------------------------------------------------------------------------
# Step 4: resample to one bit-decision per bit period via majority vote
# ---------------------------------------------------------------------------

def majority_vote_bits(bits, fs, bit_period=BIT_PERIOD):
    samples_per_bit = max(int(round(bit_period * fs)), 1)
    n_bits = len(bits) // samples_per_bit
    trimmed = bits[: n_bits * samples_per_bit].reshape(n_bits, samples_per_bit)
    return (trimmed.mean(axis=1) > 0.5).astype(np.int8)


# ---------------------------------------------------------------------------
# Step 5: bit error rate
# ---------------------------------------------------------------------------

def compute_ber(bits_a, bits_b):
    n = min(len(bits_a), len(bits_b))
    if n == 0:
        return float("nan"), 0, 0
    a, b = bits_a[:n], bits_b[:n]
    errors = int(np.sum(a != b))
    return errors / n, errors, n


# ---------------------------------------------------------------------------
# Step 6: plotting
# ---------------------------------------------------------------------------

def plot_results(probe_env, probe_fs, probe_bits, scope_data, scope_fs, scope_bits,
                  probe_sym, scope_sym, title="", save_path=None):
    fig, axes = plt.subplots(4, 1, figsize=(12, 12))

    t_probe = np.arange(len(probe_env)) / probe_fs
    axes[0].plot(t_probe, probe_env, label="Probe envelope", color="tab:blue")
    axes[0].plot(np.arange(len(probe_bits)) / probe_fs, probe_bits * probe_env.max(),
                  label="Probe binarized", color="tab:cyan", alpha=0.5)
    axes[0].set_title(f"Probe envelope & binarization {title}")
    axes[0].set_xlabel("Time (s)")
    axes[0].legend()

    t_scope = np.arange(len(scope_data)) / scope_fs
    axes[1].plot(t_scope, scope_data, label="Scope data", color="tab:orange")
    axes[1].plot(np.arange(len(scope_bits)) / scope_fs, scope_bits * np.max(scope_data),
                  label="Scope binarized", color="tab:red", alpha=0.5)
    axes[1].set_title("Scope data & binarization")
    axes[1].set_xlabel("Time (s)")
    axes[1].legend()

    n = min(len(probe_sym), len(scope_sym))
    t_sym = np.arange(n) * BIT_PERIOD
    axes[2].step(t_sym, probe_sym[:n], where="post", label="Probe bits")
    axes[2].step(t_sym, scope_sym[:n] + 1.2, where="post", label="Scope bits (offset)")
    axes[2].set_title("Aligned bitstreams (500 kbps)")
    axes[2].set_xlabel("Time (s)")
    axes[2].legend()

    mismatches = probe_sym[:n] != scope_sym[:n]
    axes[3].step(t_sym, probe_sym[:n], where="post", label="Probe bits", color="tab:blue")
    axes[3].step(t_sym, scope_sym[:n], where="post", label="Scope bits", color="tab:orange",
                  linestyle="--", alpha=0.8)
    axes[3].fill_between(t_sym, 0, 1, where=mismatches, step="post",
                          color="red", alpha=0.2, label="Mismatch")
    axes[3].set_title(f"Overlaid bitstreams (BER = {mismatches.mean():.3f})")
    axes[3].set_xlabel("Time (s)")
    axes[3].set_ylim(-0.2, 1.2)
    axes[3].legend()

    fig.tight_layout()
    if save_path:
        fig.savefig(save_path, dpi=150)
    return fig


# ---------------------------------------------------------------------------
# Pipeline driver
# ---------------------------------------------------------------------------

# Probe captures tend to be long, mostly-idle records: a wide noise-floor
# window (~100 bit periods) at a high percentile robustly characterizes the
# idle-channel noise without being skewed by the brief active frames.
DEFAULT_PROBE_BINARIZE_KWARGS = dict(window_bits=10, noise_window_bits=100,
                                      noise_percentile=75, hysteresis_sigma=3.0)

# Scope captures tend to be short and continuously "busy": a narrow
# (~1 bit period) noise-floor window at a low percentile avoids mistaking
# real bit-amplitude swings for noise.
DEFAULT_SCOPE_BINARIZE_KWARGS = dict(window_bits=10, noise_window_bits=1,
                                      noise_percentile=25, hysteresis_sigma=3.0)


def process_pair(probe_path, scope_path, label="capture", output_dir=".",
                  probe_sample_rate=2e6, cutoff_hz=750e3, filter_order=4,
                  probe_binarize_kwargs=None, scope_binarize_kwargs=None,
                  show_plot=True):
    """Run the full demod -> binarize -> align -> bit-decision -> BER
    pipeline on a single probe/scope capture pair."""
    probe_binarize_kwargs = {**DEFAULT_PROBE_BINARIZE_KWARGS, **(probe_binarize_kwargs or {})}
    scope_binarize_kwargs = {**DEFAULT_SCOPE_BINARIZE_KWARGS, **(scope_binarize_kwargs or {})}

    probe_samples, probe_fs = load_probe_iq(probe_path, probe_sample_rate)
    _, scope_data, scope_fs = load_scope_data(scope_path)

    probe_env = demodulate_envelope(probe_samples, probe_fs, cutoff_hz, filter_order)

    probe_bits = adaptive_binarize(probe_env, probe_fs, **probe_binarize_kwargs)
    scope_bits = adaptive_binarize(scope_data, scope_fs, **scope_binarize_kwargs)

    probe_aligned, scope_aligned, common_fs = align_signals(probe_bits, probe_fs, scope_bits, scope_fs)

    probe_sym = majority_vote_bits(probe_aligned, common_fs)
    scope_sym = majority_vote_bits(scope_aligned, common_fs)

    ber, errors, n = compute_ber(probe_sym, scope_sym)
    print(f"[{label}] BER = {ber:.6f} ({errors}/{n} bits)")

    save_path = os.path.join(output_dir, f"{label}_alignment.png")
    fig = plot_results(probe_env, probe_fs, probe_bits, scope_data, scope_fs, scope_bits,
                        probe_sym, scope_sym, title=f"({label})", save_path=save_path)
    if show_plot:
        plt.show()
    else:
        plt.close(fig)

    return {"label": label, "ber": ber, "errors": errors, "n_bits": n}


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(here)

    captures = [
        {
            "probe_path": os.path.join(here, "probe_readings.npy"),
            "scope_path": os.path.join(repo_root, "Oscilloscope_Processing", "osc_data.mat"),
            "label": "default",
        },
    ]

    results = [process_pair(output_dir=here, **capture) for capture in captures]

    results_path = os.path.join(here, "ber_results.csv")
    with open(results_path, "w") as f:
        f.write("label,ber,errors,n_bits\n")
        for r in results:
            f.write(f"{r['label']},{r['ber']},{r['errors']},{r['n_bits']}\n")

    print(f"Saved results to {results_path}")
