# Paper summary: process and results

"Agile CANBUS Sniffer Via Software-Defined Radio Based Inductive Sensing". This summary is for writing
the Methodology and Results sections. Every number below is measured and comes from the results files
listed in section 9. None of it is simulated. For the full technical detail behind each step, see
`METHODOLOGY_NOTES.md`.

---

## 1. What the system does (one paragraph)

A small inductor held near, but not touching, the CAN bus wires picks up the magnetic field of the bus
current. Because the coil responds to *changes* in current, it produces a short spike at every CAN bit
edge. The coil signal is upconverted and recorded by a low-cost RTL-SDR. Software recovers the frame bits
from those spikes, with no electrical connection to the bus. The probe's output is scored against the
known transmitted frames, which gives a bit error rate (BER) as a function of probe distance and probe
placement.

## 2. Hardware

**CAN bus testbed**
- Arduino Uno R4 Minima boards with SN65HVD230 CAN transceivers.
- Three transmitting nodes with standard 11-bit IDs 0x10, 0x11 and 0x12.
- Each node sends one data frame every 7 ms: DLC 8, payload `CA FE 00 00 00 00 00 00`.
  - The three frames differ only in ID, and therefore in CRC and stuff-bit pattern.
  - Together that is 428.6 frames/s, 10.5% bus load at 500 kbit/s.
- Bit rate: 500 kbit/s.
- On the bus, a frame is 110-111 bits from SOF through the CRC delimiter (stuff bits included).

**Pickup and receiver**
- **Probe:** 0.1 mH inductor on an SMA cable.
  - Electrically it is a first-order high-pass of the bus current, with τ = L/R = 0.1 mH / 50 Ω = 2 µs.
  - So it senses edges, not bus levels.
- **Upconverter:** Nooelec Ham It Up (125 MHz local oscillator).
- **Receiver:** Nooelec NESDR SMArt v5 (RTL-SDR, R820T tuner), tuned to 125 MHz.
  - Sample rate 2.0 MS/s, which is 4 samples per bit at 500 kbit/s.
  - Fixed gain 20.7 dB.
  - The local oscillator leaks through the upconverter and acts as an AM carrier. The probe signal rides
    on it, so the magnitude (envelope) of the received signal follows the probe voltage.
- **Reference:** Tektronix MSO24 oscilloscope on the bus (10 MS/s), used to check the generated reference
  frames.

## 3. Data sets

| Data set | Used for | Conditions | Per condition |
|---|---|---|---|
| **Sweep A** (2026-10-16) | BER and SNR versus distance | Probe over CAN-H at 0, 3, 6, 9, 10, 11, 12, 15 and 18 mm | 3 captures × 0.524 s; about 153 frames and 16,800 bits |
| **Session B** (2026-12-21) | Repeatability at contact; probe placement | Probe over CAN-H at 0 and 2 mm; over CAN-H, over CAN-L, and centred between the wires at 5 mm | 5 captures × 4 s; about 8,560 frames and 945,000 bits |

- Sweep A used an earlier version of the transmit firmware (same payload) and **only two nodes were
  transmitting: 0x11 every 39.3 ms and 0x12 every 13.8 ms** (measured from the recordings; about 97
  frames/s together, so about 75% of Sweep A's frames are from 0x12). Node 0x10 produced no activity at
  all in any Sweep A recording: every detected burst decodes as a 0x11 or 0x12 frame, and there are no
  edges above 5x noise outside them. An inverted 0x10 frame would still show up as a burst, so 0x10 was
  silent, not dropped. A likely cause is that the old sketches wait for a USB serial connection before
  sending; this was not recorded. Session B used the final firmware (all three nodes, 428.6 frames/s;
  e.g. 571 frames from each node in the first 0 mm capture, all with the same polarity).
- Distance is measured from the wire insulation (0 mm = touching).
- Within a condition, captures were taken back to back without moving the probe.
- All transmitting boards sat on one side of the probe along the bus. This matters because a transmitter's
  current flows toward both terminations, so the sign of the spikes depends on which side of the probe the
  sender is.
- Both data sets were scored with the same final decoder (section 4).
- Session B also contains CAN-H distances from 4 to 22 mm. They are **not** used for the distance result;
  section 6.4 explains why.
- A bit-rate sweep (125-1000 kbit/s) was planned and not recorded.

## 4. Decoding method

Each capture is processed as follows:

1. **Envelope.**
   - Remove the mean of the IQ samples.
   - Take the magnitude.
   - Low-pass filter: 4th-order Butterworth at 750 kHz, applied forward and backward (zero phase).
2. **Frame bursts.**
   - Compute a rolling standard deviation of the envelope over a 10-bit window.
   - Mark activity where it exceeds 1.5× its median.
   - Merge gaps shorter than 20 bits.
   - Keep bursts of 50-1000 bits.
3. **Edge detection.** On the smoothed first difference of the envelope:
   - Positive peaks are rising edges and negative peaks are falling edges.
   - **Threshold:** for each polarity, 0.4 × the 90th percentile of peak heights, but at least 3 × the
     robust noise level (median absolute deviation).
   - **Spacing:** edges of the same polarity must be at least 3/4 bit apart.
   - **Refractory window:** an edge of opposite polarity arriving within 3/4 bit is dropped.
   - **Decay rejection:** within 2τ (4 µs) after an edge, an opposite edge must be at least half as steep.
     Weaker ones are the spike's own decay, not a real edge.
4. **Bits.**
   - The bus level is held at the polarity of the most recent edge.
   - The start-of-frame (SOF) edge anchors the frame's bit grid.
   - Each bit is a majority vote over its samples.
   - Back-to-back frames inside one burst are separated and each one is decoded.
5. **Polarity.** The spike sign depends on the wire under the probe, the coil orientation, and the side
   the transmitters are on.
   - Each capture is decoded both ways.
   - One polarity is chosen per probe placement: the one giving more frames with a valid CRC across all
     that placement's captures.
   - The choice was unambiguous every time; the other polarity gave 0 valid frames.

**Ground truth.** The exact on-bus bit sequence of each node's frame (ID, control, data, CRC-15, bit
stuffing, CRC delimiter) is generated in software from the known firmware. Each decoded frame is scored
against the node whose frame it matches best. An oscilloscope capture of node 0x10's frame matches the
generated frame **111/111 bits**.

## 5. Metrics

- **BER (headline):** wrong bits ÷ compared bits over the whole frame, SOF through the CRC delimiter,
  stuff bits included. Errors are pooled over a condition's captures.
- **BER without stuff bits:** the same frames, counting only bit positions that are not stuff bits.
- **95% confidence interval:** exact Clopper-Pearson on the pooled counts. With 0 errors in N bits, the
  upper bound is about 3.7/N.
- **Frame error rate (FER):** share of decoded frames with at least one wrong bit.
- **Valid-CRC rate:** share of frames whose own CRC checks. This is independent of the reference frames.
  Stuff bits are removed by position (the bit after five equal bits) without checking their value, and the
  CRC delimiter is not checked, so a frame whose only errors are in stuff bits still passes. That is why
  valid-CRC can exceed the error-free share: at Session B 0 mm, 89.1% valid CRC against 83.5% error-free.
  The 486 frames (5.7%) in between all have their errors only in stuff bits; 484 have a single error, at
  the first stuff bit (bit 5, after the SOF and the four leading 0s of the ID, all dominant). Their ID,
  data and CRC are recovered correctly, but a standard CAN controller would reject them with a stuff error.
- **Detection rate:** frames decoded ÷ frames sent (nominal 428.6 frames/s). Only available for Session B.
- **Edge SNR:** 20·log10(S/N) on the slope signal the decoder thresholds.
  - S = 90th percentile of edge peaks inside frames.
  - N = robust noise standard deviation.
  - With no signal present it reads about 12 dB, so about 12 dB means "nothing above noise".
- **Chance level:** decoding random bits scores BER 0.47.

## 6. Results

### 6.1 BER versus distance (Sweep A, probe over CAN-H)

| Distance (mm) | Frames | Bits | Bit errors | BER [95% CI] | BER without stuff bits | FER | Valid CRC | Edge SNR (dB) |
|---|---|---|---|---|---|---|---|---|
| 0 | 153 | 16,830 | 0 | 0 [0, 2.2×10⁻⁴] | 0 | 0.000 | 100% | 30.5 |
| 3 | 153 | 16,830 | 5 | 3.0×10⁻⁴ [9.7×10⁻⁵, 6.9×10⁻⁴] | 3.3×10⁻⁴ | 0.013 | 98.7% | 25.5 |
| 6 | 155 | 17,050 | 190 | 1.1×10⁻² [9.6×10⁻³, 1.3×10⁻²] | 1.2×10⁻² | 0.387 | 62.6% | 20.8 |
| 9 | 153 | 16,836 | 1,129 | 6.7×10⁻² [6.3×10⁻², 7.1×10⁻²] | 6.7×10⁻² | 0.908 | 10.5% | 17.5 |
| 10 | 155 | 17,053 | 1,265 | 7.4×10⁻² [7.0×10⁻², 7.8×10⁻²] | 7.3×10⁻² | 0.910 | 11.6% | 16.5 |
| 11 | 153 | 16,831 | 1,706 | 1.0×10⁻¹ [9.7×10⁻², 1.1×10⁻¹] | 9.6×10⁻² | 0.961 | 5.9% | 15.7 |
| 12 | 155 | 17,053 | 2,583 | 1.5×10⁻¹ [1.5×10⁻¹, 1.6×10⁻¹] | 1.4×10⁻¹ | 1.000 | 0% | 15.1 |
| 15 | 152 | 16,739 | 5,133 | 3.1×10⁻¹ [3.0×10⁻¹, 3.1×10⁻¹] | 2.8×10⁻¹ | 1.000 | 0% | 13.7 |
| 18 | 130 | 14,327 | 5,801 | 4.0×10⁻¹ [4.0×10⁻¹, 4.1×10⁻¹] | 3.9×10⁻¹ | 1.000 | 0% | 12.8 |

What it shows:
- **No bit errors at contact,** and fewer than 1 error in 3,000 bits at 3 mm, with 98.7% of frames
  passing their own CRC.
- **Graceful degradation:** BER is about 1% at 6 mm and 7% at 9-10 mm. From 12 mm, every frame has at
  least one error.
- **18 mm:** BER approaches chance (0.47), the SNR reaches the noise floor (about 12 dB), and fewer
  frames are detected (130, against about 153 elsewhere).
- **Edge SNR falls steadily with distance,** from 30.5 dB to 12.8 dB, following the BER.
- Removing stuff bits from the count barely changes the BER. The errors are not concentrated in stuff
  bits.

### 6.2 Repeatability at contact (Session B, CAN-H, 0 mm)

| Trial (4 s each) | BER |
|---|---|
| 1 | 2×10⁻⁴ |
| 2 | 4×10⁻⁴ |
| 3 | 1.9×10⁻² |
| 4 | 2.9×10⁻³ |
| 5 | 1.6×10⁻³ |
| **Pooled** (8,564 frames, 944,895 bits, 4,494 errors) | **4.8×10⁻³** [4.6×10⁻³, 4.9×10⁻³] |

- All frames were detected (99.9% of the frames sent).
- 89.1% of frames passed their own CRC, and FER was 0.165.
- Edge SNR was 29.4 dB, the same as Sweep A at 0 mm (30.5 dB).
- At 2 mm: BER 1.1×10⁻², FER 0.399, edge SNR 20.7 dB, 99.9% of frames detected.
- **Interpretation:** with the probe fixed and the signal and noise unchanged, BER still varied about
  100× between 4 s captures. The size of the edges drifted by up to 2.5× within a capture, which points to
  slow drift in the receive chain gain. Frames caught at a low point lose single-bit pulses below the
  detection threshold. Report this as a limitation. It also shows that a single short capture can
  overstate performance; Sweep A's 0 mm result (0 errors in 16,830 bits) should be read with that in mind.

### 6.3 Probe placement (Session B, 5 mm)

| Placement | Frames | Detection | BER [95% CI] | FER | Valid CRC | Edge SNR (dB) |
|---|---|---|---|---|---|---|
| Centred between CAN-H and CAN-L | 8,563 | 99.9% | 1.2×10⁻² [1.1×10⁻², 1.2×10⁻²] | 0.305 | 71.2% | 21.0 |
| Over CAN-L | 8,566 | 99.9% | 6.2×10⁻² [6.2×10⁻², 6.3×10⁻²] | 0.888 | 12.9% | 16.8 |
| Over CAN-H | 4,917 | 57% | 0.41 (near chance) | 1.000 | 0% | 12.3 |

- **Centring the probe between the two wires gave the best result:** about 9 dB more edge SNR than over
  CAN-H at the same distance.
- **Explanation consistent with this:** CAN-H and CAN-L carry equal and opposite currents. Between the
  wires their magnetic fields add. Outside the pair they partly cancel, more so with distance. A pickup
  centred on the pair therefore couples most strongly.
- **Polarity:** CAN-L placement gives the opposite spike polarity to CAN-H, as expected from the opposite
  current. The decoder handles either.

### 6.4 Why Session B's CAN-H distances are not used for the distance curve

- In Session B, the CAN-H signal fell to the noise floor by 5 mm. In Sweep A, BER was still 1% at 6 mm.
- Both sessions show the same SNR at 0 mm, and the noise level was the same in every capture. So the
  receiver performed the same in both; the difference is in how the coil sat relative to the wire pair
  in that run.
- What to state in the paper: usable range depends strongly on coil position and orientation relative to
  the wire pair (see also 6.3). The two sessions are reported separately and not combined.

### 6.5 Validation

- **Scope check:** the oscilloscope frame from node 0x10 matches the generated reference frame bit for
  bit (111/111).
- **Code tests:**
  - CRC-15 standard check value.
  - Bit stuffing and destuffing.
  - End-to-end decoding of a synthetic signal built from the high-pass probe model: 0 errors at 125, 250
    and 500 kbit/s, and 1000 kbit/s at 2.4 MS/s.
  - These synthetic signals are used only to test the code, never as results.
- **Polarity choice:** made from each frame's own CRC, not from the reference. The chosen polarity gave
  hundreds to thousands of valid frames; the other gave none.
- **No dropped samples:** all Session B captures streamed at the expected rate (ratio 1.0002-1.0005).

## 7. Key findings (for the abstract and conclusion)

1. A contactless inductive probe with a low-cost RTL-SDR recovers complete CAN frames (ID, data and CRC)
   at 500 kbit/s:
   - error-free at contact in Sweep A (0 errors in 16,830 bits);
   - BER 3×10⁻⁴ at 3 mm.
2. Performance degrades smoothly with distance: about 1% BER at 6 mm, 7% at 9-10 mm, and near chance by
   18 mm. The edge SNR tracks this from 30.5 dB down to the 12.8 dB noise floor.
3. Probe placement matters as much as distance: at 5 mm, centring the probe between CAN-H and CAN-L gave
   1.2% BER, against 6.2% over CAN-L and no usable decoding over CAN-H in that session.
4. Long captures (945,000 bits per condition) show that BER at contact varies between captures, from
   2×10⁻⁴ to 2×10⁻²; the pooled value is 4.8×10⁻³. This is attributed to slow gain drift in the receive
   chain.

## 8. Limitations to state

- **Message pattern:** one fixed payload; busier or random payloads were not tested.
- **Bit rate:** only 500 kbit/s was measured.
- **Equipment:** one probe, one receiver chain at fixed gain, and one bus.
- **Distances:** set by hand, to about ±1 mm.
- **Distance sweep size:** Sweep A is small (3 short captures per distance, about 17,000 bits). Its 0 mm
  result is "no errors in 16,830 bits" (upper bound 2.2×10⁻⁴), not "error-free".
- **Repeatability:** captures within a condition were back to back, so their spread reflects capture
  noise, not re-placing the probe.
- **Sensitivity to placement:** range depends strongly on coil position and orientation (sections 6.3
  and 6.4).
- **Gain drift:** slow gain drift in the receive chain causes capture-to-capture BER variation
  (section 6.2).
- **Confidence intervals:** they assume independent bit errors, so they are optimistic.
- **Detection rate:** based on the nominal send rate, not a logged count. It is not available for
  Sweep A.
- **Transmitter side:** all transmitters were on one side of the probe. A sender on the other side
  produces inverted spikes. That could in principle reveal which side a frame came from; this was not
  evaluated.

## 9. Figures and files

| Use | File (under `Probe_Processing/`) | Suggested caption |
|---|---|---|
| BER vs distance | `sweeps/2026-10-16_1111/final_analysis/figures/fig_ber_vs_distance.pdf` | BER versus probe distance from the CAN-H insulation at 500 kbit/s, with and without stuff bits. Error bars: 95% Clopper-Pearson intervals. Open triangle: zero errors, plotted at the 95% upper bound. Dotted line: chance (0.47). |
| SNR vs distance | `sweeps/2026-10-16_1111/final_analysis/figures/fig_snr_vs_distance.pdf` | Edge SNR versus probe distance. About 12 dB is the level with no signal present. |
| Placement | `sessions/2026-12-21_1432/figures/fig_ber_vs_placement.pdf` | BER at 5 mm with the probe over CAN-H, over CAN-L, or centred between the wires. |
| Waveform example | `sessions/2026-12-21_1432/figures/fig_waveform_overlay.pdf` | One frame from node 0x10: reference bus logic recorded by the oscilloscope (top; a separate recording of the same frame, which is identical every time it is sent), probe envelope (middle), transmitted and decoded bits (bottom), probe at 0 mm. The frame was taken automatically from trial 1 (the median frame among those with errors); its 4 bit errors are shaded. |
| Received spectrum | `sessions/2026-12-21_1432/figures/fig_raw_spectrum.pdf` | Spectrum of the received IQ signal around the 125 MHz LO-feedthrough carrier. |
| Tables | `.../final_analysis/results/results_table.tex` (Sweep A), `sessions/2026-12-21_1432/results/results_table.tex` (Session B) | Ready to paste; also as `.md`. |
| All metrics | `results/results.csv` in each folder | One row per capture and per condition. |

- The figures in `sessions/2026-12-21_1432/figures/` named `fig_ber_vs_distance` and
  `fig_snr_vs_distance` are Session B's CAN-H distances. Do not use them.
- Do not use the older files in `sweeps/2026-10-16_1111/results/` and `figures/` either; they come from
  superseded scripts.

## 10. Wording to avoid

- Don't say the sniffer was tested at several bit rates. Only 500 kbit/s was measured.
- Don't call the 0 mm result "error-free" without the bit count. Use "no errors in 16,830 bits", and
  mention the Session B variation.
- Don't merge Sweep A and Session B into one distance curve.
- Don't call the edge SNR an RF or link SNR. It is measured on the decoder's edge signal.
