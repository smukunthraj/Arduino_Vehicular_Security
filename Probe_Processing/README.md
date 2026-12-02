# Probe processing

Measures how well an inductive pickup + RTL-SDR (125 MHz upconverter, 2 MS/s) can read the testbench's
500 kbps CAN traffic at different probe distances.

## Run a sweep

```bash
source .venv/bin/activate
python Probe_Processing/distance_sweep.py
```

The script walks through the locations in `DISTANCES_MM` (0 = baseline, then 1, 2, 3 ... 20 mm), waits for you
to place the probe and press Enter, records 10 captures (`REPEATS`), and reports how many CAN frames decoded
correctly, the mean BER and its standard deviation across the captures right away. At any prompt: `r` redoes the previous location, `q` finishes early.
When it's done it analyzes everything and writes one self-contained folder, `sweeps/<date_time>/`:

| Path | What it is |
|---|---|
| `summary.md` | start here: setup, results table, quick reads, draft figure captions, caveats |
| `figures/fig1_ber_vs_distance` | mean BER with +/-1 SD across captures + % of frames decoded, vs distance (`.png` and `.pdf`) |
| `figures/fig2_overlay_montage` | reference vs decoded waveform overlaid, one frame per distance |
| `figures/fig3_error_by_bit_position` | where in the frame the errors fall, by distance |
| `figures/fig4_ground_truth_validation` | generated reference frame overlaid on the oscilloscope trace (111/111 bits) |
| `figures/overlays/<location>_overlay.png` | one location in detail: probe envelope (same scale at every location) + overlay |
| `results/ber_vs_distance.csv` | summary per location (BER, SD across captures, 95% CI over frames, frames, % decoded, ...) |
| `results/ber_by_capture.csv`, `per_frame.csv`, `ber_by_bit_position.csv` | the same data at finer grain |
| `results/results_table.md` / `.tex` | the summary table, ready to paste (LaTeX needs `booktabs`) |
| `raw/*_probe.npy` | raw captures (git-ignored) |
| `run_info.json` | the settings used (gain, captures, locations, sample rate) |

Re-analyze an earlier run without the dongle (regenerates everything above):
`python Probe_Processing/distance_sweep.py --analyze Probe_Processing/sweeps/<folder>`

## How BER is measured

The inductive probe senses edges (dV/dt), not bus levels: every rising CAN edge is a spike in the
demodulated envelope and every falling edge a dip. `ber_analysis.py` detects those, reads each frame's
bits (majority vote per 2 us bit) on a grid anchored to its own start-of-frame edge, and compares them
with the frame the firmware actually transmits (ID + payload `CA FE 00...` + CRC-15 + stuff bits).

The three ToF nodes (IDs 0x10/0x11/0x12) send the same payload, so **the ID does not count as an error**:
only the bits every node shares (start-of-frame, control field, 8-byte payload: 82-83 bits) are scored. The ID
and the CRC (computed from the ID) are masked out. The CSVs also keep a `ber_incl_id_crc` column for
comparison. Note the frames differ in length (0x10 is one stuff bit longer), so scoring against one fixed
node's frame is wrong; each frame is matched to whichever node layout fits its shared bits best.

The generated frame is validated against `Oscilloscope_Processing/osc_data.mat` (111/111 bits match for ID 0x10).
"Chance" BER (decoding noise) is about 0.47, so that is the ceiling on a meaningless result.

## Layout

- `distance_sweep.py` - the script you run (capture + guided prompts + analysis)
- `ber_analysis.py` - decoding, ground truth and scoring
- `paper_outputs.py` - builds the figures and tables above from a scored sweep
- `sweeps/` - one folder per run
- `old/` - earlier scripts, results and the first sweep (re-analyzed); nothing here is needed to run a sweep
