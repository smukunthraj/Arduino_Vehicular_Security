# Probe processing

Measures how well an inductive pickup + upconverter + RTL-SDR reads CAN traffic: BER versus probe distance,
bit rate and probe placement. How the analysis works, and what to write in the paper: see
[METHODOLOGY_NOTES.md](METHODOLOGY_NOTES.md).

## 1. Flash the boards

Use `firmware/CanTx/CanTx.ino` on three Uno R4 Minima boards. Change only the settings block at the top:

| Board | `NODE_ID` | `BIT_RATE` |
|---|---|---|
| A | `0x10` | `CanBitRate::BR_500k` to start |
| B | `0x11` | same |
| C | `0x12` | same |

- Leave `TX_PERIOD_MS` at 7.
- The boards don't need a computer attached, only power.
- **LED:** a slow blink means the board is sending. Fast flicker means frames are failing (usually no other
  node on the bus, or a bit-rate mismatch). Solid means CAN failed to start.
- The 4th Minima, the display node or the WiFi board aren't needed. Unplug them from the bus, or flash them
  with the same bit rate.
- The capture script tells you when to reflash all three boards for a new bit rate (1000k, then 250k, then
  125k).

**Where the probe goes along the bus:** all three transmitting boards must be on the same side of the
probe, for example on the CAN-H wire between the last board and a terminating resistor. A board on the
other side shows up upside down, and `--check-sdr` reports "PLACEMENT PROBLEM" with the board's ID.

## 2. Run the session

```bash
source .venv/bin/activate
.venv/bin/python Probe_Processing/run_experiment.py --check-sdr          # 2 s test: no dropped samples, frames seen
.venv/bin/python Probe_Processing/run_experiment.py                      # the guided session
```

- **What it asks for:** before each condition it says where to put the probe (distance, which wire) and when
  to reflash. Press Enter and it records 5 captures of 4 s, printing frames, BER and SNR for each.
- **At the prompt:** `s` skips a condition, `r` redoes the previous one, `q` quits.
- **Continue later:** `--session Probe_Processing/sessions/<folder>`. Captures already on disk are skipped.
- **Redo one capture:** `--session <folder> --redo 500k_CAN-H_5mm_t3`.
- **Oscilloscope (4 times, at 5 mm for each bit rate):** on the MSO24, probe CAN-H or CAN-L, trigger on the
  first edge and save the waveform as `.mat` (or `.csv`). Copy it to the path the script prints, any time
  before analysis.
- **List all steps:** `--plan`.

The session is 16 conditions and 80 captures, which takes roughly 1-1.5 hours including probe moves,
3 reflash rounds and the 4 scope saves.

## 3. Analyze

```bash
.venv/bin/python Probe_Processing/run_experiment.py --analyze Probe_Processing/sessions/<folder>
```

Writes into the session folder:

| Path | What it is |
|---|---|
| `results/results.csv` | every metric, one row per capture and one per condition (`row_type`) |
| `results/results_table.md`, `.tex` | condition table, ready to paste (LaTeX needs `booktabs`) |
| `results/scope_validation.csv` | generated reference frame vs oscilloscope, per bit rate |
| `figures/fig_*.pdf` | paper figures, 3.5 in wide (`.png` copies for a quick look) |
| `raw/*_probe.npy`, `raw/*.json` | IQ captures (git-ignored) and their sidecars (settings read back from the dongle) |

## Tests

```bash
.venv/bin/python Probe_Processing/tests/test_ber_analysis.py
```

## Layout

- `run_experiment.py`: the script you run (capture and analysis)
- `ber_analysis.py`: demodulation, decoding, reference frames, scoring
- `figures.py`: figures and tables
- `tests/`: unit tests and a synthetic end-to-end test (the synthetic signal exists only there)
- `sessions/`: one folder per measurement session
- `sweeps/2026-10-16_1111/`: the October 2026 distance sweep (old firmware, old scripts)
- `old/`: earlier scripts and results, including the October sweep scripts (`distance_sweep.py`,
  `paper_outputs.py`); nothing there is needed now
