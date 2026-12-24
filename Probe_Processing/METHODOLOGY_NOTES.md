# Methodology notes for the paper

Hand this file to the writing chats. It describes exactly what the code does, every choice that the
Methodology section should state, and what changed from earlier versions of the analysis. For a
shorter process-and-results summary written for the paper, see `PAPER_SUMMARY.md`.

**Status (2026-12-21): data collection is done.** The paper uses two measured sessions, both scored by
the same final decoder:

| Paper result | Data | Where (under `Probe_Processing/`) |
|---|---|---|
| BER and SNR vs distance | October 2026 sweep (section 9) | `sweeps/2026-10-16_1111/final_analysis/` |
| Placement (CAN-H / CAN-L / centered), 0 mm and 2 mm repeatability, waveform figure | December 2026 session (section 11) | `sessions/2026-12-21_1432/` |
| Bit-rate sweep | not recorded (dropped for time) | |

The December CAN-H distance points beyond 2 mm are **not** used for the distance curve; why is in
section 11. Nothing here is simulated data; the synthetic signal in `tests/` is used only to test the code.

---

## 1. Testbed and traffic

- Bus: Arduino Uno R4 Minima nodes with SN65HVD230 transceivers, standard 11-bit IDs.
- Traffic generator: `firmware/CanTx`, flashed on three boards (IDs 0x10, 0x11, 0x12). Each sends one data
  frame every 7 ms: DLC 8, payload `CA FE 00 00 00 00 00 00`. All three send the same payload; only the ID
  (and therefore the CRC and stuff-bit pattern) differs.
- Frame length on the bus: 110-111 bits SOF through CRC delimiter (incl. stuff bits), 122-123 bits with ACK,
  EOF and intermission.
- Aggregate rate: 428.6 frames/s at every bit rate. Bus load: 42% at 125 kbit/s, 21% at 250k, 10.5% at
  500k, 5.2% at 1000k.
- Bit rates tested: 125, 250, 500, 1000 kbit/s (Arduino_CAN `CanBitRate`). Baseline: 500 kbit/s.
- The earlier time-of-flight sketches sent the same frame but were paced by the sensor (about 50 frames/s
  per node) and blocked until a USB serial monitor connected. CanTx removes both.

## 2. RF chain and capture

- Pickup: 0.1 mH inductor on an SMA cable, held a set distance from the wire insulation. Electrical model:
  first-order high-pass of the bus current, `V_out(s) = (M R / L) * s*tau/(1 + s*tau) * I_b(s)`,
  tau = L/R = 0.1 mH / 50 ohm = 2 us. So the probe senses current *changes* (edges), not bus levels.
- Nooelec Ham It Up Nano upconverter (125 MHz LO) into a Nooelec NESDR SMArt v5 (RTL-SDR) tuned to 125 MHz.
  The LO leaks through and acts as an AM carrier: the probe signal rides on it as amplitude modulation, which
  is why the envelope follows the probe voltage. The raw-spectrum figure shows this near-0 Hz carrier.
- Sample rate: **2.000 MS/s** for 125k, 250k and 500k (16, 8 and 4 samples per bit); **2.4 MS/s** at 1000k
  (2.4 samples per bit). The real rate is read back from the dongle and stored with every capture
  (2.0 MS/s requested gives 2,000,000.05 S/s).
- Gain: fixed at 20.7 dB for the whole session (read back and stored).
- **Probe position along the bus:** the probe sits on a stretch of bus where all three transmitting boards
  are on the same side of it (e.g. between the last board and a terminating resistor). Reason: a
  transmitter's current flows from it toward both terminations, so the direction of the current past the
  probe, and therefore the sign of every spike, depends on which side of the probe the transmitter is.
  Measured on 2026-12-21 in diagnostic test captures before Session B (not part of either data set):
  with node 0x10 on the far side, 100% of its cleanly decoded frames came out
  inverted, against 0% for 0x11 and 0x12, and its spikes were about 1.5x larger. `--check-sdr` reports
  this per node before a session.
- Each capture is 4 s (about 1,700 frames, about 190,000 bits), recorded with continuous asynchronous USB
  streaming, after discarding the first 0.25 s. 5 captures (trials) per condition, taken back to back
  without moving the probe.
- Every capture has a JSON sidecar: actual sample rate, centre frequency, gain, host timestamps, condition,
  firmware settings and git commit.

## 3. Signal processing (per capture)

1. **Envelope:** subtract the mean of the IQ record, take the magnitude, then a 4th-order Butterworth
   low-pass at 750 kHz, applied forward and backward (zero phase).
2. **Frame bursts:** rolling standard deviation of the envelope over a 10-bit window. A sample is "active"
   when that exceeds 1.5 times its median (the idle level). Active stretches closer than 20 bits are
   merged. Bursts are kept if they are 50-1000 bits long and don't touch the ends of the record.
3. **Edge detection:** smoothed first difference of the envelope (kernel [0.25, 0.5, 0.25]). Positive
   peaks are rising CAN edges (dominant to recessive), negative peaks are falling edges.
   - **Threshold:** for each polarity, 0.4 times the 90th percentile of candidate peak heights, but never
     below 3 times the robust noise level (1.4826 times the median absolute deviation).
   - **Spacing:** peaks of the same polarity must be at least 3/4 bit apart.
   - **Refractory window (new):** an edge arriving less than 3/4 bit after an edge of the opposite polarity
     is dropped.
   - **Decay rejection (new):** within 2 tau (4 us) after an edge, an opposite-polarity edge counts only if
     its slope is at least half that edge's slope. A spike decays back with tau = 2 us, and that decay can
     look like a weaker opposite edge 1-2 bits later at 500k.
4. **Bit state:** between edges, the bit equals the polarity of the most recent edge.
5. **Frame decoding:** the first falling edge in a burst is the start of frame (SOF) and anchors that
   frame's bit grid. Each bit is a majority vote over the samples in its bit window (ties go to the
   centre sample).
   - **Back-to-back frames (new):** when frames follow each other after arbitration, the search for the
     next SOF resumes after this frame's ACK slot, and every frame in the burst is decoded.
6. **Capture polarity (new):** the sign of every spike depends on the wire under the probe (CAN-L current
   flows opposite to CAN-H), the coil orientation, and which side of the probe the transmitters are on.
   Every capture is decoded both ways: normal (SOF = dip) and inverted (SOF = spike, all bits inverted).
   One polarity is then chosen **per placement** (CAN-H, CAN-L, centered), shared by all its distances and
   trials, because the geometry sets it, not the distance. The choice is the polarity with more
   valid-CRC frames summed over that placement's captures. It uses only the frames' own CRCs, not the
   reference frames, and is stored per capture (`polarity` column). In the 2026-12-21 session the margin
   was total: CAN-H inverted, CAN-L normal (1,104 against 0), centered inverted (6,096 against 0).
7. **Reference frame:** the exact on-bus bits for each node are generated in software: SOF, ID, RTR, IDE,
   r0, DLC, data, CRC-15 (polynomial 0x4599), bit stuffing over SOF through CRC, then the CRC delimiter.
   Each decoded frame is scored against the node whose whole frame it matches best.

## 4. Metrics

All metrics are computed per capture, then pooled per condition (sums of errors and bits over the 5 trials).

- **BER (stuffed), headline:** wrong bits divided by compared bits over the whole frame, SOF through the CRC
  delimiter, stuff bits included. ID and CRC are included.
- **BER (destuffed):** the same frames, counting only bit positions that are not stuff bits in the reference
  frame. It is *not* computed by running a destuffer on the decoded bits, because one decoding error
  would shift every later bit and inflate the count.
- **BER (ID-agnostic):** only SOF, control and payload bits, with ID and CRC masked. This was the headline
  in the October 2026 sweep; it's kept for comparison only.
- **95% confidence intervals:** exact Clopper-Pearson binomial intervals on pooled errors/bits. With 0
  errors in N bits the two-sided 95% upper bound is about 3.7/N (the one-sided "rule of three" gives 3/N), about 4e-6 for a 5-trial condition (about 950,000 bits).
  Caveat: bit errors within a frame are not independent, so this interval is optimistic. The spread of
  per-capture BER (`ber_capture_sd`) is reported alongside it.
- **Frame error rate (FER):** fraction of decoded frames with at least one wrong bit.
- **Valid-CRC rate:** fraction of decoded frames whose own CRC verifies and whose ID and payload are known.
  This is an independent check that doesn't use the reference frame.
  Stuff bits are removed by position (the bit after five equal bits) without checking their value, and the
  CRC delimiter is not checked, so a frame whose only errors are in stuff bits still passes. That is why
  valid-CRC can exceed the error-free share: at Session B 0 mm, 89.1% valid CRC against 83.5% error-free.
  The 486 frames (5.7%) in between all have their errors only in stuff bits; 484 have a single error, at
  the first stuff bit (bit 5, after the SOF and the four leading 0s of the ID, all dominant). Their ID,
  data and CRC are recovered correctly, but a standard CAN controller would reject them with a stuff error.
- **Frame detection rate:** frames decoded divided by frames sent. "Sent" is the nominal 428.6 frames/s times
  the capture length (no monitor node logs the real count), so it is approximate within the boards'
  clock tolerance and any frames lost to transmit-buffer back-off.
- **Edge SNR:** `20 log10(S / N)` on the slope signal the decoder thresholds (smoothed first difference
  of the envelope). S is the 90th percentile of slope peaks (either sign, above 3N) inside frame bursts;
  N is the robust (MAD) standard deviation of the slope over the whole capture. With no signal it reads
  about 12 dB (the largest noise peaks), so values near 12 dB mean "nothing detected". It replaces an
  earlier variance-based envelope SNR, which was erratic (it ranged from -5 to +22 dB across five
  back-to-back 0 mm captures with the same signal and noise).
- **Chance level:** BER from scoring random bits the same way: 0.471 for the whole frame, 0.473 for
  ID-agnostic.

## 5. Ground truth and validation

- **Main ground truth:** the reference frames generated from the known firmware (section 3, step 7). There's
  no monitor/logger node. With a fixed, known payload and three known IDs it isn't needed.
- **Oscilloscope check:** Tektronix MSO24, 10 MS/s. One existing capture at 500k (no new ones were taken). The
  generated frame is compared bit by bit with the trace. The existing capture (`osc_data.mat`, channel CH2,
  node 0x10, 500k) matches **111/111 bits**. Correction to earlier notes: that trace is **CAN-L**, not CAN-H
  (idle 2.3 V, dominant 1.4 V). The code works out the polarity itself, so either wire can be probed.
- **Software tests** (`tests/test_ber_analysis.py`):
  - CRC-15 standard check value (0x059E for "123456789");
  - stuffing and destuffing round trips;
  - the known frame parses with a valid CRC;
  - end to end on a synthetic signal built with the high-pass model above plus noise: all frames recovered
    with 0 bit errors at 125k, 250k and 500k (2 MS/s) and at 1000k (2.4 MS/s).

## 6. Experiment matrix

| Sweep | Bit rate | Placement | Distance (mm) | Trials |
|---|---|---|---|---|
| Distance | 500k | CAN-H | 0, 2, 4, 5, 6, 8, 10, 12, 15, 18, 22 | 5 |
| Bit rate | 125k, 250k, 500k, 1000k | CAN-H | 5 | 5 |
| Placement | 500k | CAN-H, CAN-L, centred between wires | 5 | 5 |

- The 500k / CAN-H / 5 mm condition is the shared baseline and is recorded once for all three sweeps.
  Total: 16 conditions, 80 captures.
- **What was actually recorded:** the December session has the 13 conditions at 500k (65 captures).
  The bit-rate sweep was not recorded. No new oscilloscope captures were taken; the existing
  `osc_data.mat` is the reference check. The distance curve in the paper comes from the October sweep
  (9 distances, 3 captures each), not from the December CAN-H distances (section 11 says why).
- Distance is measured from the wire insulation (0 = touching).
- Payload sweep: dropped; see the limitations section.

## 7. What changed from the earlier analysis (state the new version in the paper)

1. **Headline BER now covers the whole frame** (ID and CRC included), scored against the best-matching node.
   Before: ID and CRC were masked ("ID-agnostic").
2. **Stuffed and destuffed BER** are both reported (section 4). Before: stuffed only, without saying so.
3. **Refractory window** of 3/4 bit and **decay rejection** (within 2 tau, opposite edges must be at least
   half as steep) added to edge detection. Both remove the spike's decay being read as an opposite edge.
   The refractory window is essential at 125k and 250k (each bit lasts 4 or 2 time constants). The decay
   rule fixes strong spikes at 500k: it took the 2026-12-21 test capture from BER 0.014 to 0.0014, and it
   lowers the October BER at 3-9 mm (6 mm: 0.018 to 0.011, section 9).
4. **Back-to-back frames** are now split and decoded. Before, a burst holding two frames was decoded as one
   frame or dropped.
5. **Timing parameters are defined in bits**, so they scale with bit rate. At 500k / 2 MS/s they equal the
   old values: 100-500 us burst limits became 50-1000 bits, 40 us merge gap became 20 bits, and the
   3-sample minimum edge spacing became 3/4 bit.
6. **Statistics:** exact Clopper-Pearson intervals on pooled bits. Before: bootstrap over frames.
7. **Larger dataset (December session):** about 945,000 bits per condition, against about 17,000 per
   distance in the October sweep that the distance curve uses.
8. **Probe position along the bus specified** (section 2): all transmitters on one side of the probe.
   Polarity is chosen once per placement (section 3, step 6). A per-frame detector was also tried: it works
   at close range, but noise fools it beyond about 8 mm, so it is used only as the placement check.
9. **Sample rate read from the device and stored per capture.** Correction: all captures, old and new, are
   2.0 MS/s. An old code comment said 2.048 MS/s, but the code always requested 2.0 MS/s. Scoring the
   October 0 mm capture as 2.048 MS/s gives BER 0.37 instead of 0.0000, which confirms the true rate is 2.0.
   No rate correction belongs in the paper.

Decoder choice: the edge decoder (step 3) is the method. An older decoder that thresholded the envelope
level and aligned it to the scope by global cross-correlation was dropped. It assumes the envelope follows
the bus level, which the high-pass pickup (tau = 2 us) doesn't provide; at 125k, where each bit lasts four
time constants, the envelope is only spikes. The edge decoder gives 0 errors at 0 mm in the October
sweep.

## 8. Things the paper should say as limitations

- **One message pattern** (fixed payload `CA FE 00 ...`). BER depends on edge density; random or busier
  payloads were not tested.
- **One fixed-gain receiver chain;** one probe, one orientation, one bus.
- **Distances set by hand** (about +/-1 mm).
- **Trials are back to back without re-seating the probe,** so the trial-to-trial spread measures capture
  noise, not placement repeatability.
- **CP intervals assume independent bit errors** (optimistic). Frame-level spread is reported too.
- **Choosing the closest of three node frames** biases BER slightly low when BER is high, near chance.
  It is negligible at low BER.
- **Frame detection rate uses the nominal send rate,** not a logged count.
- **At large distances only the stronger frames are detected,** so BER there is conditional on detection.
- **Edge SNR is a property of the decoder's slope signal,** not a link SNR at the antenna. Its floor with
  no signal is about 12 dB.
- **Receiver gain wanders slowly** (edge size varied by up to 2.5x within one 4 s capture, not explained by
  the carrier level). Frames caught at a low point lose single-bit pulses below the detection threshold,
  which is why 0 mm trials range from BER 2e-4 to 2e-2. A per-frame threshold was tried; it helped some
  conditions and hurt others, so it was not adopted.
- **1000k has only 2.4 samples per bit,** which limits performance at that rate.
- **Probe position along the bus matters:** spike polarity depends on which side of the probe the
  transmitter is. All measurements use a position with every transmitter on one side. (This could also be
  a feature: polarity reveals which side a frame came from, a first step toward locating the sender.
  It is not evaluated here.)

## 9. October 2026 sweep: the distance result used in the paper (measured)

Folder: `Probe_Processing/sweeps/2026-10-16_1111` (raw captures), re-scored with the final decoder into
`final_analysis/`. Command:
`.venv/bin/python Probe_Processing/run_experiment.py --analyze Probe_Processing/sweeps/2026-10-16_1111 --out Probe_Processing/sweeps/2026-10-16_1111/final_analysis`

Setup as recorded in `run_info.json`: 500 kbit/s, probe over CAN-H, 2.0 MS/s, 125 MHz, gain 20.7 dB (the
script default; the gain was not logged at the time), 3 back-to-back captures of 1,048,576 samples
(0.524 s) per distance. The decoder found about 97 frames/s, from **two nodes only**: 0x11 every
39.3 ms and 0x12 every 13.8 ms. Node 0x10 left no trace in any capture (every burst decodes as 0x11 or
0x12, and there are no edges above 5x noise outside the decoded frames), so it was not transmitting; an
inverted frame would still have formed a burst. The old sketches block until a USB serial monitor
connects, a likely but unconfirmed cause. That sweep used an earlier version of the
firmware, whose send period was not recorded, so no detection rate can be given for it. Polarity: normal
for all captures (chosen per placement as in section 3; 444 valid-CRC frames normal against 0 inverted).

| Distance (mm) | Frames | BER stuffed [95% CI] | BER destuffed | FER | Edge SNR (dB) |
|---|---|---|---|---|---|
| 0 | 153 | 0 [0, 2.2e-04] | 0 | 0.000 | 30.5 |
| 3 | 153 | 2.97e-04 [9.6e-05, 6.9e-04] | 3.30e-04 | 0.013 | 25.5 |
| 6 | 155 | 1.11e-02 [9.6e-03, 1.3e-02] | 1.24e-02 | 0.387 | 20.8 |
| 9 | 153 | 6.71e-02 [6.3e-02, 7.1e-02] | 6.69e-02 | 0.908 | 17.5 |
| 10 | 155 | 7.42e-02 [7.0e-02, 7.8e-02] | 7.27e-02 | 0.910 | 16.5 |
| 11 | 153 | 1.01e-01 [9.7e-02, 1.1e-01] | 9.62e-02 | 0.961 | 15.7 |
| 12 | 155 | 1.51e-01 [1.5e-01, 1.6e-01] | 1.42e-01 | 1.000 | 15.1 |
| 15 | 152 | 3.07e-01 [3.0e-01, 3.1e-01] | 2.82e-01 | 1.000 | 13.7 |
| 18 | 130 | 4.05e-01 [4.0e-01, 4.1e-01] | 3.90e-01 | 1.000 | 12.8 |

How to read it:
- Error-free at contact; about 3 errors in 10,000 bits at 3 mm; 1 in 100 at 6 mm. Beyond about 9 mm nearly
  every frame has an error, and by 18 mm the output is close to chance (0.47).
- Edge SNR falls smoothly from 30.5 dB to 12.8 dB, which is the no-signal floor (section 4).
- The 0 mm SNR matches the December session's 0 mm (29.4 dB), so the receive chain performed the same in
  both sessions; the difference between them is in the CAN-H probe geometry (section 11).
- Earlier whole-frame vs ID-agnostic comparison: at 6 mm the old ID-agnostic BER was 0.004 against 0.011
  whole-frame. The extra errors fall in the ID and CRC fields, which the old headline didn't count.
- Limits to state: 3 captures (about 0.5 s each) per distance, so about 17,000 bits per point and the
  95% CI floor at 0 errors is 2.2e-4; the captures were back to back, so they don't measure placement
  repeatability. The December session gives the repeatability picture at 0 mm (section 11).

Figures: `final_analysis/figures/fig_ber_vs_distance` and `fig_snr_vs_distance` (PDF for the paper).
Ignore the `fig_waveform_overlay` in that folder; the paper's overlay comes from the December session.

## 10. Where the final numbers and figures are

Under `Probe_Processing/`:

- Distance (October): `sweeps/2026-10-16_1111/final_analysis/results/results_table.md` / `.tex` /
  `results.csv`, and `final_analysis/figures/fig_ber_vs_distance.pdf`, `fig_snr_vs_distance.pdf`.
- Placement, 0 mm repeatability, overlay (December): `sessions/2026-12-21_1432/results/` and
  `sessions/2026-12-21_1432/figures/fig_ber_vs_placement.pdf`, `fig_waveform_overlay.pdf` (source frame in
  `fig_waveform_overlay_source.txt`), `fig_raw_spectrum.pdf`.
- `results.csv` has one row per capture and one per condition (`row_type`) with every metric in section 4.
- `scope_validation.csv` (December folder): generated frame vs oscilloscope, 111/111 bits.
- Do not use the older files directly in `sweeps/2026-10-16_1111/results/` and `figures/`; they come from
  the superseded scripts.

## 11. Session 2026-12-21 (500 kbit/s, distance + placement), measured

Folder: `Probe_Processing/sessions/2026-12-21_1432`. 13 conditions, 5 captures of 4 s each (about 1,713 frames
and 189,000 bits per capture). Probe on the bus stretch beyond the last transmitter, all boards on one side;
coil orientation fixed for the whole session. All 3 boards were detected at about 428 frames/s.

| Condition | Frames | BER stuffed [95% CI] | BER destuffed | FER | Edge SNR (dB) |
|---|---|---|---|---|---|
| CAN-H 0 mm | 8,564 | 4.8e-03 [4.6e-03, 4.9e-03] | 8.2e-04 | 0.165 | 29.4 |
| CAN-H 2 mm | 8,562 | 1.1e-02 [1.1e-02, 1.1e-02] | 1.2e-02 | 0.399 | 20.7 |
| CAN-H 4 mm | 8,564 | 1.7e-01 | 1.6e-01 | 0.991 | 14.7 |
| CAN-H 5 mm | 4,917 (57% detected) | 0.41 (near chance 0.47) | 0.38 | 1.000 | 12.3 |
| CAN-H 6, 8 mm | 422, 102 | 0.42, 0.41 | | 1.000 | 11.9 |
| CAN-H 10-22 mm | 0-1 | not detected | | | |
| CAN-L 5 mm | 8,566 | 6.2e-02 | 6.2e-02 | 0.888 | 16.8 |
| centered 5 mm | 8,563 | 1.2e-02 [1.1e-02, 1.2e-02] | 1.2e-02 | 0.305 | 21.0 |

How to read it:
- **0 mm:** trials 1-2 gave BER 2e-4 and 4e-4; trials 3-5 gave 1.9e-2, 2.9e-3 and 1.6e-3, at the same
  signal and noise. This is the receiver gain wander (section 8); the pooled 4.8e-3 includes it.
- **Usable range on CAN-H at this spot was about 2-4 mm,** much shorter than October (BER 1% at 6 mm,
  7% at 9-10 mm). Noise was the same in every capture (slope noise 2.6-2.8 x 1e-3); the signal fell from about
  30 dB to the 12 dB floor between 0 and 5 mm.
- **Centered (21 dB) and CAN-L (17 dB) at 5 mm beat CAN-H at 5 mm (12 dB).** Physically, CAN-H and CAN-L
  carry opposite currents. Between the wires their fields add; outside the pair they cancel more and more
  with distance. So a pickup centred between the wires couples best. It is also possible that the coil's
  angle or path changed while setting the CAN-H spacers.
- **Decision (2026-12-21): the paper's distance curve uses the October sweep (section 9).** The December
  CAN-H distances beyond 2 mm are not used. Both sessions show the same SNR at 0 mm, but December's CAN-H
  signal fell off far faster, which points to the probe geometry in that run rather than the receiver.
  If the paper mentions it, state this as a limitation: the range depends strongly on how the coil sits
  relative to the wire pair. Don't present the two sessions as one dataset.
- From December the paper uses the placement comparison at 5 mm, the 0 mm repeatability (five 4 s
  trials with BER from 2e-4 to 2e-2, pooled 4.8e-3), and the waveform overlay.

Figures for this session are in `sessions/2026-12-21_1432/figures/` (PDF for the paper, PNG to preview):
- `fig_ber_vs_distance`, `fig_snr_vs_distance`: December CAN-H distances. **Not for the paper** (see the
  decision above); they are kept as a record.
- `fig_ber_vs_placement`: CAN-H, CAN-L and centered at 5 mm.
- `fig_waveform_overlay`: scope logic, probe envelope and decoded bits for one frame from node 0x10. The frame
  comes from the 0 mm capture, trial 1, not hand-picked. The code takes the median frame among those with
  errors, so this one shows 4 errors at the start of the identifier. The scope trace is the
  October `osc_data.mat` (a frame from node 0x10, which matches the generated frame 111/111). It records only
  the bus logic, which does not depend on where the probe is, so it pairs with any distance.
