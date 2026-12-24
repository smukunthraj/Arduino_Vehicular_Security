# Sweep summary: 2026-10-16_1111

## Setup

- Locations (mm): 0, 3, 6, 9, 10, 11, 12, 15, 18  (0 = baseline)
- Captures per location: 3, each 1,048,576 samples at 2 MS/s (0.524 s), centre 125 MHz
- RTL-SDR gain: 20.7 dB  (script default; the gain was not recorded when this sweep was captured)
- Total: 1,347 frames, 110,516 scored bits

## Results (ID-agnostic)

| Distance (mm) | Frames | Scored bits | BER | 95% CI | No wrong bits (%) | Valid CRC (%) |
|---|---|---|---|---|---|---|
| 0 (baseline) | 153 | 12,546 | 0.0000 | 0.0000-0.0000 | 100 | 100 |
| 3 | 145 | 11,890 | 0.0004 | 0.0000-0.0012 | 99 | 96 |
| 6 | 155 | 12,710 | 0.0110 | 0.0083-0.0141 | 69 | 40 |
| 9 | 153 | 12,553 | 0.0662 | 0.0514-0.0822 | 23 | 8 |
| 10 | 155 | 12,713 | 0.0628 | 0.0506-0.0768 | 17 | 10 |
| 11 | 149 | 12,219 | 0.0891 | 0.0759-0.1041 | 7 | 5 |
| 12 | 155 | 12,713 | 0.1362 | 0.1223-0.1502 | 1 | 0 |
| 15 | 152 | 12,481 | 0.2896 | 0.2754-0.3049 | 0 | 0 |
| 18 | 130 | 10,691 | 0.4158 | 0.3932-0.4379 | 0 | 0 |

- **BER**: wrong scored bits / scored bits, pooled over the location's captures.
- **95% CI**: bootstrap over frames with placement held fixed. It does NOT include probe-placement uncertainty (about +/-1 mm between sweeps in earlier runs).
- **No wrong bits**: share of frames with zero wrong scored bits. **Valid CRC**: share of frames whose own CRC verifies (stricter; the ID and CRC bits are included).
- **Chance level** (decoding random bits): 0.473.

## Quick reads

- Farthest tested distance with BER < 1%: 3 mm
- Farthest tested distance with BER < 10%: 11 mm
- Farthest tested distance with BER < 25%: 12 mm

## How a bit is scored

Envelope (DC removal, magnitude, 750 kHz Butterworth low-pass) -> edge spikes/dips found with adaptive thresholds -> frame bursts located -> bits read on a 2 us grid from each frame's start-of-frame edge (majority vote per bit) -> compared with the exact frame the firmware transmits (ID + payload CA FE 00.. + CRC-15 + bit stuffing). The three nodes (IDs 0x10/0x11/0x12) send the same payload, so the ID and the CRC derived from it are masked out: 82 bits (83 for the 0x10 layout) are scored per frame. The generated 0x10 frame matches the oscilloscope capture on 111/111 bits.

## Figures (draft captions)

- `figures/fig1_ber_vs_distance`: BER (top) and share of frames decoded (bottom) versus probe distance. Large dots: pooled BER with 95% CI over frames; small dots: individual captures; dashed line: chance level.
- `figures/fig2_overlay_montage`: reference and decoded waveforms overlaid, one frame per distance. Each panel shows the median frame (ranked by wrong bits) among that location's frames closest to node 0x11, so every panel uses the same reference bits; it is a typical frame, not the best or worst. Orange (thick): transmitted bits; blue: bits decoded from the probe; red: wrong scored bits; grey: ID/CRC, not scored.
- `figures/overlays/<location>_overlay`: one location in detail, with the probe envelope above (same vertical scale at every location).
- `figures/fig3_error_by_bit_position`: error rate at each bit position of the frame, by distance. Errors concentrate on short, isolated pulses -- the edge-dense CA FE bytes and the single stuff bits inside the zero bytes (stripes every 6 bits at 15 mm) -- while long runs of identical bits decode more reliably.
- `figures/fig4_ground_truth_validation`: generated frame for ID 0x10 overlaid on the oscilloscope trace, validating the reference.

## Caveats to state in the paper

- One message pattern (payload CA FE 00 00 00 00 00 00); BER depends on edge density, so busier traffic would read higher.
- The ID is excluded from BER by design (all nodes send the same payload); recovering the ID is a separate, harder question (see the Valid CRC column).
- The reference is generated from the firmware's ID/payload; validated against a scope capture for ID 0x10 only.
- Frame detection thins out at the largest distances, so BER there is computed on the strongest frames only.
- Distances were set by hand (about +/-1 mm); one probe, one orientation, one bus.
