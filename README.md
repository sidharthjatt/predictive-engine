# Cross-Sectional Equity Research & Portfolio Construction

A backtest of a stock-ranking strategy on Indian equities (NSE). Every 20 trading
days a LightGBM model ranks a universe, the strategy holds the top 8 names, and
orders fill at the next open with Zerodha delivery charges, slippage and,
optionally, capital-gains tax. A NautilusTrader port of the execution path checks
the engine's bookkeeping. These are backtests, not live or paper trading.

## What it does

- **Universes:** `nifty50`, `nifty100`, `nifty200`, `nifty500`, `midcap50`,
  `midcap100`, `midcap150`, `smallcap250`, `microcap250`, and the market-cap
  buckets `mcap1500to5000`, `mcap5001to10000`, `mcapover10000`.
- **Model:** a LightGBM regressor, ten seeds averaged, retrained monthly on an
  expanding window. The target is the 20-session forward return, ranked per date.
  The 17 features (`FEATS_V2` in `market_data.py`) cover momentum, reversal,
  volatility, liquidity and trend quality, each z-scored across the names of its
  date.
- **Portfolio:** buy the top 8; sell a held name when it leaves the top 16.

  | arm | sizing | exposure |
  |---|---|---|
  | v1 | inverse volatility | 100% invested |
  | v2 | inverse volatility | scaled by breadth (share of names with positive 20-day momentum) |
  | v3 | proportional to volatility | 100% invested |
  | v4 | proportional to volatility | scaled by breadth |

  v5 and v6 (v1 and v3 with a 20% drawdown stop) are rejected arms and run only
  when named.
- **Execution:** decide at the close, fill at the next open at open x (1 +/- 0.15%),
  rounded to the paisa. Quantity = book value x exposure x 0.98 x weight / (close x
  1.0015). A buy cash cannot cover is cut to what fits, or refused if that is under
  half. A name trades only on a session with a price row. Idle cash earns nothing.

## Install

You need Python 3.12 and the price data, which is not in git (available on request).
Copy its three folders, `Final_Without_Survivorship_Data`,
`Final_With_Survivorship_Data` and `Survivorship_Bias`, into `data/raw/`; the two
`check_data` commands below confirm every file. Create the venv on an internal
disk; macOS `._` files on exFAT or FAT drives break installed packages.

```bash
python3.12 -m venv venv
./venv/bin/python -m pip install -r requirements.txt -c installed_versions.txt
./venv/bin/python checks.py check_data          # static price files
./venv/bin/python checks.py check_data --pit    # point-in-time price and membership files
```

## Run

```bash
./venv/bin/python run.py --universe midcap50 --arm v2              # one cell
./venv/bin/python run.py --universe nifty50 --arm all --tax on     # four arms, taxed
./venv/bin/python run.py --universe all --arm all                  # everything
./venv/bin/python run.py --list                                    # print the plan only
./venv/bin/python run.py --report readme_tax_tables                # rewrite the tables below
./venv/bin/python checks.py                                        # every check (about 75 min)
./venv/bin/python checks.py --slow                                 # also the checks that refit the model
./venv/bin/python checks.py nt_verify --universe=nifty100 --arm=v2 # one check
./venv/bin/python dashboard.py export && ./venv/bin/python dashboard.py build
```

The first run of a universe builds its score panel (minutes to over an hour) and
caches it in `cache/`. Outputs go to `results_<universe>/metrics/` and to
`runs/<timestamp>_<selection>/` with `run.log`, `RUN.txt` and a cost summary. Run
one `run.py` at a time per folder. Each run rebuilds `dashboard/dashboard.html`;
`dashboard/PUBLISHED_RUNS.txt` lists the runs behind the tables below.

Those run folders are not in git, so a fresh clone does not have them. In a clone,
`dashboard.py export` prints one "Published list FAIL" line per listed folder and
"Check f FAIL" lines, the page shows only your own runs (as ad hoc), and every run
ends with a warning that the README tax-on tables differ, because the report has
no published runs to rebuild them from. None of these means your run failed.

`run.py --report NAME` runs one report from existing runs: `readme_tax_tables`,
`year_by_year`, `capital_ladder`, `cell_reports`, `impact_sweep`. `checks.py TOOL`
runs one check (the list is at the top of `checks.py`); `nautilus_port.py TOOL`
runs a port tool.

## Options

| option | default | meaning |
|---|---|---|
| `--universe TAG[,TAG]` or `all` | all | universes to run |
| `--arm NAME[,NAME]` or `all` | all (v1-v4) | arms; v5 and v6 only by name |
| `--rebal N` | 20 | rebalance every N trading days |
| `--tax on\|off` | off | capital-gains tax in the loop |
| `--profile research\|tradeable` | research | tradeable adds the participation cap |
| `--survivorship static\|pit` | static | pit uses point-in-time index membership |
| `--capital RUPEES` | 1000000 | starting capital; other values need `--profile tradeable` and `--impact` |
| `--impact K` | 0 | square-root market impact (tradeable only) |
| `--cap F` | profile's own | participation cap, fraction of 20-session median volume (tradeable only) |
| `--fixed-capital` | off | do not reinvest profit |
| `--buy-shortfall trim\|refuse` | trim | what a buy does when cash is short |
| `--start YYYY-MM-DD` | 2019-01-01 | backtest start |
| `--dd L`, `--dd-m m`, `--dd-floor F` | off | drawdown limit on exposure; not validated |
| `--steps all\|pipeline\|arms` | all | which steps to run |
| `--list`, `--dry-run` | | print the plan without running |
| `--fresh` | | clear caches and rebuild |

A non-default setting adds a suffix to every output name and to the run folder
(`_tax`, `_tradeable`, `_pit`, ...).

## Look-ahead safeguards

- A row trains the model only if its label ends at least 2 sessions before the
  scored month (`model.training_set`).
- Features use rows up to the decision date; in pit runs the cross-section is the
  members on that date. No price is repaired with later data.
- Decide at the close of t, fill at the open of t+1; no trade on a session without
  a price row.
- `checks.py` proves it: `leakage_check1_causality` (features ignore future rows),
  `leakage_check2_trading_purge` (the purge gap holds every month),
  `check_b_exec_timing` (every port fill is the next open) and `lookahead_proof`
  (cutting or randomising all data after a date changes no decision before it).

## Costs and tax

Charges follow Zerodha's delivery-equity schedule (`costs.py`): brokerage, STT,
exchange and SEBI fees, stamp duty, GST and the DP charge, plus 0.15% slippage.
With `--tax on`, capital-gains tax is assessed per financial year (rates by sale
date, exemption by financial year, 4% cess, loss set-off and 8-year carry-forward)
and deducted from cash. Every run reconciles cash, charges, slippage and tax to the
paisa.

## The Nautilus port

`nautilus_port.py` runs the execution path on NautilusTrader from the engine's
exported scores, with the same sizing and next-open timing. To check it against
the engine for one cell:

```bash
./venv/bin/python checks.py nt_verify --universe=nifty100 --arm=v2
```

It passes only if the port and the engine hold the same names and share counts on
every rebalance date. `checks.py` runs this for 39 of the 48 default cells (static,
research, tax off, cadence 20); the other 9 are listed with reasons in
`NT_VERIFY_UNGATED` in `checks.py`.

## Results

Window 2019-01-01 to 2026-05-29, Rs 10 lakh starting capital.

<!-- tax-on tables: written by run.py --report readme_tax_tables; do not edit by hand -->

### Results as of 2026-11-28, commit f623a5c

Tax on means the 4% cess, a short-term loss set off against long-term gains within a year, loss carry-forward for 8 years, and long-term treatment after more than twelve calendar months. Cadence 20, one run per cell (n=1). The investable buy & hold is whole shares of every name bought at the first open and held, taxed; gap is the tax-on headline CAGR minus it. microcap250's pit window starts 2021-10-29.

**static, research profile**

| universe | arm | tax off: CAGR% | MaxDD% | tax on, headline: CAGR% | MaxDD% | Sharpe | tax on, sold on the last day: CAGR% | investable buy & hold, taxed: CAGR% | gap |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| midcap150 | v1 | 38.21 | -46.03 | 31.63 | -46.03 | 1.29 | 31.72 | 23.55 | +8.08 |
| midcap150 | v2 | 31.97 | -21.64 | 27.17 | -21.64 | 1.70 | 27.24 | 23.55 | +3.62 |
| midcap150 | v3 | 46.28 | -47.77 | 39.71 | -47.77 | 1.37 | 39.71 | 23.55 | +16.16 |
| midcap150 | v4 | 37.10 | -24.73 | 31.89 | -24.73 | 1.71 | 31.88 | 23.55 | +8.34 |
| nifty100 | v1 | 30.64 | -32.19 | 25.73 | -32.19 | 1.24 | 25.80 | 23.38 | +2.35 |
| nifty100 | v2 | 20.54 | -14.77 | 17.23 | -14.77 | 1.35 | 17.32 | 23.38 | -6.15 |
| nifty100 | v3 | 31.90 | -36.94 | 27.81 | -36.94 | 1.13 | 27.84 | 23.38 | +4.43 |
| nifty100 | v4 | 24.71 | -16.06 | 21.00 | -16.37 | 1.35 | 21.07 | 23.38 | -2.38 |
| nifty50 | v1 | 21.27 | -33.82 | 17.50 | -33.82 | 0.94 | 17.82 | 19.62 | -2.12 |
| nifty50 | v2 | 13.18 | -18.38 | 11.22 | -18.38 | 0.97 | 11.40 | 19.62 | -8.40 |
| nifty50 | v3 | 22.89 | -38.66 | 19.79 | -38.66 | 0.94 | 20.08 | 19.62 | +0.17 |
| nifty50 | v4 | 15.34 | -19.77 | 13.20 | -20.67 | 0.97 | 13.34 | 19.62 | -6.42 |
| midcap50 | v1 | 30.77 | -35.64 | 25.40 | -35.64 | 1.24 | 25.58 | 25.97 | -0.57 |
| midcap50 | v2 | 24.66 | -24.89 | 21.17 | -24.90 | 1.41 | 21.27 | 25.97 | -4.80 |
| midcap50 | v3 | 29.23 | -43.72 | 25.33 | -43.72 | 1.13 | 25.48 | 25.97 | -0.64 |
| midcap50 | v4 | 23.56 | -29.87 | 20.26 | -29.87 | 1.27 | 20.35 | 25.97 | -5.71 |
| midcap100 | v1 | 33.58 | -39.46 | 28.76 | -39.46 | 1.24 | 28.71 | 24.48 | +4.28 |
| midcap100 | v2 | 26.39 | -25.89 | 22.35 | -25.89 | 1.46 | 22.35 | 24.48 | -2.13 |
| midcap100 | v3 | 37.68 | -46.80 | 32.00 | -46.79 | 1.16 | 31.88 | 24.48 | +7.52 |
| midcap100 | v4 | 27.82 | -42.26 | 23.76 | -42.26 | 1.22 | 23.69 | 24.48 | -0.72 |
| nifty200 | v1 | 35.24 | -38.34 | 29.35 | -38.35 | 1.23 | 29.53 | 23.69 | +5.66 |
| nifty200 | v2 | 25.78 | -27.24 | 21.74 | -27.26 | 1.45 | 21.85 | 23.69 | -1.95 |
| nifty200 | v3 | 37.27 | -44.71 | 31.38 | -45.16 | 1.15 | 31.36 | 23.69 | +7.69 |
| nifty200 | v4 | 26.66 | -25.49 | 22.51 | -25.47 | 1.30 | 22.52 | 23.69 | -1.18 |
| smallcap250 | v1 | 49.42 | -41.31 | 42.32 | -41.30 | 1.65 | 42.21 | 26.60 | +15.72 |
| smallcap250 | v2 | 26.12 | -27.96 | 22.11 | -27.99 | 1.49 | 22.12 | 26.60 | -4.49 |
| smallcap250 | v3 | 42.57 | -45.06 | 36.48 | -45.01 | 1.33 | 36.27 | 26.60 | +9.88 |
| smallcap250 | v4 | 25.45 | -36.49 | 21.62 | -36.65 | 1.29 | 21.56 | 26.60 | -4.98 |
| nifty500 | v1 | 46.13 | -45.29 | 39.37 | -44.99 | 1.49 | 39.56 | 24.43 | +14.94 |
| nifty500 | v2 | 30.92 | -27.12 | 26.25 | -27.11 | 1.68 | 26.37 | 24.43 | +1.82 |
| nifty500 | v3 | 44.67 | -56.54 | 38.46 | -56.69 | 1.32 | 38.25 | 24.43 | +14.03 |
| nifty500 | v4 | 32.41 | -37.23 | 27.65 | -37.23 | 1.56 | 27.59 | 24.43 | +3.22 |
| microcap250 | v1 | 60.75 | -37.63 | 52.63 | -37.64 | 1.90 | 52.35 | 33.37 | +19.26 |
| microcap250 | v2 | 33.96 | -30.29 | 28.66 | -30.29 | 1.82 | 28.48 | 33.37 | -4.71 |
| microcap250 | v3 | 77.77 | -44.96 | 66.13 | -44.96 | 2.00 | 65.90 | 33.37 | +32.76 |
| microcap250 | v4 | 42.94 | -36.02 | 36.21 | -36.02 | 1.86 | 36.00 | 33.37 | +2.84 |
| mcap1500to5000 | v1 | 41.06 | -43.77 | 34.75 | -43.77 | 1.42 | 34.54 | 31.34 | +3.41 |
| mcap1500to5000 | v2 | 23.92 | -16.03 | 20.20 | -19.07 | 1.54 | 19.76 | 31.34 | -11.14 |
| mcap1500to5000 | v3 | 55.71 | -41.04 | 47.86 | -41.04 | 1.70 | 46.97 | 31.34 | +16.52 |
| mcap1500to5000 | v4 | 29.10 | -18.20 | 24.64 | -20.75 | 1.65 | 24.23 | 31.34 | -6.70 |
| mcap5001to10000 | v1 | 62.41 | -33.65 | 53.40 | -33.61 | 1.96 | 54.22 | 33.52 | +19.88 |
| mcap5001to10000 | v2 | 34.11 | -26.15 | 28.51 | -26.14 | 1.85 | 29.03 | 33.52 | -5.01 |
| mcap5001to10000 | v3 | 56.83 | -40.11 | 48.80 | -40.11 | 1.66 | 49.60 | 33.52 | +15.28 |
| mcap5001to10000 | v4 | 34.97 | -31.71 | 29.53 | -33.17 | 1.66 | 29.94 | 33.52 | -3.99 |
| mcapover10000 | v1 | 45.04 | -33.29 | 38.26 | -33.28 | 1.55 | 38.06 | 24.04 | +14.22 |
| mcapover10000 | v2 | 28.13 | -16.34 | 23.82 | -16.34 | 1.66 | 23.62 | 24.04 | -0.22 |
| mcapover10000 | v3 | 48.65 | -36.95 | 42.06 | -36.95 | 1.46 | 41.56 | 24.04 | +18.02 |
| mcapover10000 | v4 | 30.06 | -18.36 | 25.58 | -19.13 | 1.57 | 25.25 | 24.04 | +1.54 |

**static, tradeable profile**

| universe | arm | tax off: CAGR% | MaxDD% | tax on, headline: CAGR% | MaxDD% | Sharpe | tax on, sold on the last day: CAGR% | investable buy & hold, taxed: CAGR% | gap |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| midcap150 | v1 | 38.21 | -46.03 | 31.63 | -46.03 | 1.29 | 31.72 | 23.55 | +8.08 |
| midcap150 | v2 | 31.97 | -21.64 | 27.17 | -21.64 | 1.70 | 27.24 | 23.55 | +3.62 |
| midcap150 | v3 | 46.28 | -47.77 | 39.71 | -47.77 | 1.37 | 39.71 | 23.55 | +16.16 |
| midcap150 | v4 | 37.10 | -24.73 | 31.89 | -24.73 | 1.71 | 31.88 | 23.55 | +8.34 |
| nifty100 | v1 | 30.63 | -32.21 | 25.72 | -32.21 | 1.24 | 25.78 | 23.38 | +2.34 |
| nifty100 | v2 | 20.54 | -14.77 | 17.23 | -14.77 | 1.35 | 17.32 | 23.38 | -6.15 |
| nifty100 | v3 | 31.90 | -36.94 | 27.81 | -36.94 | 1.13 | 27.84 | 23.38 | +4.43 |
| nifty100 | v4 | 24.71 | -16.06 | 21.00 | -16.37 | 1.35 | 21.07 | 23.38 | -2.38 |
| nifty50 | v1 | 21.27 | -33.82 | 17.50 | -33.82 | 0.94 | 17.82 | 19.62 | -2.12 |
| nifty50 | v2 | 13.18 | -18.38 | 11.22 | -18.38 | 0.97 | 11.40 | 19.62 | -8.40 |
| nifty50 | v3 | 22.89 | -38.66 | 19.79 | -38.66 | 0.94 | 20.08 | 19.62 | +0.17 |
| nifty50 | v4 | 15.34 | -19.77 | 13.20 | -20.67 | 0.97 | 13.34 | 19.62 | -6.42 |
| midcap50 | v1 | 30.77 | -35.64 | 25.40 | -35.64 | 1.24 | 25.58 | 25.97 | -0.57 |
| midcap50 | v2 | 24.66 | -24.89 | 21.17 | -24.90 | 1.41 | 21.27 | 25.97 | -4.80 |
| midcap50 | v3 | 29.23 | -43.72 | 25.33 | -43.72 | 1.13 | 25.48 | 25.97 | -0.64 |
| midcap50 | v4 | 23.56 | -29.87 | 20.26 | -29.87 | 1.27 | 20.35 | 25.97 | -5.71 |
| midcap100 | v1 | 33.64 | -39.45 | 28.77 | -39.45 | 1.24 | 28.72 | 24.48 | +4.29 |
| midcap100 | v2 | 26.39 | -25.89 | 22.35 | -25.89 | 1.46 | 22.35 | 24.48 | -2.13 |
| midcap100 | v3 | 37.69 | -46.78 | 31.99 | -46.79 | 1.15 | 31.87 | 24.48 | +7.51 |
| midcap100 | v4 | 27.82 | -42.26 | 23.76 | -42.26 | 1.22 | 23.69 | 24.48 | -0.72 |
| nifty200 | v1 | 35.24 | -38.34 | 29.35 | -38.35 | 1.23 | 29.53 | 23.69 | +5.66 |
| nifty200 | v2 | 25.78 | -27.24 | 21.74 | -27.26 | 1.45 | 21.85 | 23.69 | -1.95 |
| nifty200 | v3 | 37.27 | -44.71 | 31.38 | -45.16 | 1.15 | 31.36 | 23.69 | +7.69 |
| nifty200 | v4 | 26.66 | -25.49 | 22.51 | -25.47 | 1.30 | 22.52 | 23.69 | -1.18 |
| smallcap250 | v1 | 49.44 | -41.24 | 42.29 | -41.32 | 1.65 | 42.19 | 26.60 | +15.69 |
| smallcap250 | v2 | 26.12 | -27.96 | 22.11 | -27.99 | 1.49 | 22.12 | 26.60 | -4.49 |
| smallcap250 | v3 | 42.47 | -45.05 | 36.33 | -45.16 | 1.33 | 36.12 | 26.60 | +9.73 |
| smallcap250 | v4 | 25.45 | -36.49 | 21.62 | -36.65 | 1.29 | 21.56 | 26.60 | -4.98 |
| nifty500 | v1 | 45.87 | -46.04 | 39.15 | -45.71 | 1.49 | 39.34 | 24.43 | +14.72 |
| nifty500 | v2 | 30.92 | -27.12 | 26.25 | -27.11 | 1.68 | 26.37 | 24.43 | +1.82 |
| nifty500 | v3 | 44.62 | -56.54 | 38.42 | -56.69 | 1.32 | 38.20 | 24.43 | +13.99 |
| nifty500 | v4 | 32.41 | -37.23 | 27.65 | -37.23 | 1.56 | 27.59 | 24.43 | +3.22 |
| microcap250 | v1 | 57.11 | -37.62 | 49.64 | -39.17 | 1.84 | 49.37 | 33.37 | +16.27 |
| microcap250 | v2 | 33.94 | -30.34 | 28.83 | -30.34 | 1.82 | 28.65 | 33.37 | -4.54 |
| microcap250 | v3 | 70.25 | -42.84 | 62.38 | -42.84 | 1.94 | 62.15 | 33.37 | +29.01 |
| microcap250 | v4 | 42.98 | -36.19 | 36.25 | -36.19 | 1.86 | 36.04 | 33.37 | +2.88 |
| mcap1500to5000 | v1 | 31.36 | -41.17 | 26.78 | -41.17 | 1.18 | 26.16 | 31.34 | -4.56 |
| mcap1500to5000 | v2 | 18.29 | -17.51 | 15.86 | -17.66 | 1.33 | 15.38 | 31.34 | -15.48 |
| mcap1500to5000 | v3 | 37.48 | -33.85 | 32.83 | -34.01 | 1.33 | 32.08 | 31.34 | +1.49 |
| mcap1500to5000 | v4 | 20.96 | -19.09 | 18.29 | -19.58 | 1.42 | 17.80 | 31.34 | -13.05 |
| mcap5001to10000 | v1 | 53.27 | -38.86 | 45.95 | -38.85 | 1.77 | 46.73 | 33.52 | +12.43 |
| mcap5001to10000 | v2 | 30.25 | -24.47 | 25.56 | -24.46 | 1.74 | 26.07 | 33.52 | -7.96 |
| mcap5001to10000 | v3 | 51.72 | -40.06 | 44.55 | -40.06 | 1.58 | 45.33 | 33.52 | +11.03 |
| mcap5001to10000 | v4 | 32.58 | -28.35 | 27.42 | -33.83 | 1.61 | 27.82 | 33.52 | -6.10 |
| mcapover10000 | v1 | 46.04 | -33.26 | 38.76 | -33.19 | 1.57 | 38.55 | 24.04 | +14.72 |
| mcapover10000 | v2 | 28.12 | -16.34 | 23.80 | -16.34 | 1.66 | 23.61 | 24.04 | -0.24 |
| mcapover10000 | v3 | 48.65 | -37.07 | 42.03 | -37.12 | 1.46 | 41.53 | 24.04 | +17.99 |
| mcapover10000 | v4 | 29.97 | -18.67 | 25.53 | -19.13 | 1.57 | 25.20 | 24.04 | +1.49 |

**pit, research profile**

| universe | arm | tax off: CAGR% | MaxDD% | tax on, headline: CAGR% | MaxDD% | Sharpe | tax on, sold on the last day: CAGR% | investable buy & hold, taxed: CAGR% | gap |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| midcap150 | v1 | 37.58 | -41.97 | 31.68 | -40.84 | 1.30 | 31.94 | 20.50 | +11.18 |
| midcap150 | v2 | 26.70 | -20.50 | 22.63 | -20.53 | 1.51 | 22.80 | 20.50 | +2.13 |
| midcap150 | v3 | 43.51 | -44.18 | 37.74 | -43.01 | 1.35 | 38.01 | 20.50 | +17.24 |
| midcap150 | v4 | 31.15 | -21.45 | 26.74 | -21.47 | 1.52 | 26.92 | 20.50 | +6.24 |
| nifty100 | v1 | 22.62 | -31.52 | 18.52 | -31.55 | 0.99 | 18.77 | 18.97 | -0.45 |
| nifty100 | v2 | 15.92 | -16.22 | 13.36 | -16.22 | 1.14 | 13.55 | 18.97 | -5.61 |
| nifty100 | v3 | 22.41 | -35.30 | 18.83 | -35.29 | 0.91 | 19.08 | 18.97 | -0.14 |
| nifty100 | v4 | 15.65 | -24.77 | 13.23 | -24.77 | 0.99 | 13.40 | 18.97 | -5.74 |
| nifty50 | v1 | 17.79 | -32.14 | 14.86 | -32.18 | 0.83 | 15.10 | 17.24 | -2.38 |
| nifty50 | v2 | 13.51 | -17.24 | 11.58 | -17.31 | 0.94 | 11.76 | 17.24 | -5.66 |
| nifty50 | v3 | 20.77 | -30.33 | 17.97 | -30.45 | 0.88 | 18.16 | 17.24 | +0.73 |
| nifty50 | v4 | 15.94 | -16.99 | 13.64 | -17.02 | 0.99 | 13.78 | 17.24 | -3.60 |
| midcap50 | v1 | 24.03 | -31.92 | 19.65 | -31.92 | 1.00 | 20.12 | 18.72 | +0.93 |
| midcap50 | v2 | 17.68 | -14.66 | 14.82 | -15.04 | 1.14 | 15.10 | 18.72 | -3.90 |
| midcap50 | v3 | 31.25 | -28.72 | 26.23 | -28.72 | 1.15 | 26.76 | 18.72 | +7.51 |
| midcap50 | v4 | 20.60 | -13.54 | 17.33 | -15.58 | 1.19 | 17.66 | 18.72 | -1.39 |
| midcap100 | v1 | 28.05 | -41.34 | 23.80 | -41.34 | 1.02 | 23.98 | 18.78 | +5.02 |
| midcap100 | v2 | 18.16 | -21.98 | 15.23 | -21.98 | 1.08 | 15.34 | 18.78 | -3.55 |
| midcap100 | v3 | 34.11 | -41.85 | 29.22 | -41.85 | 1.11 | 29.34 | 18.78 | +10.44 |
| midcap100 | v4 | 21.58 | -22.41 | 18.38 | -22.38 | 1.13 | 18.47 | 18.78 | -0.40 |
| nifty200 | v1 | 41.74 | -40.12 | 34.45 | -40.13 | 1.37 | 34.80 | 18.57 | +15.88 |
| nifty200 | v2 | 24.66 | -29.93 | 20.64 | -29.92 | 1.38 | 20.83 | 18.57 | +2.07 |
| nifty200 | v3 | 43.04 | -47.75 | 36.83 | -47.49 | 1.32 | 37.02 | 18.57 | +18.26 |
| nifty200 | v4 | 25.48 | -32.77 | 21.48 | -32.73 | 1.24 | 21.62 | 18.57 | +2.91 |
| smallcap250 | v1 | 38.31 | -43.84 | 33.40 | -43.84 | 1.32 | 33.18 | 23.42 | +9.98 |
| smallcap250 | v2 | 22.63 | -25.30 | 19.54 | -25.30 | 1.33 | 19.38 | 23.42 | -3.88 |
| smallcap250 | v3 | 50.73 | -46.82 | 45.07 | -46.82 | 1.50 | 44.88 | 23.42 | +21.65 |
| smallcap250 | v4 | 29.75 | -25.81 | 25.94 | -25.81 | 1.51 | 25.78 | 23.42 | +2.52 |
| nifty500 | v1 | 59.22 | -42.09 | 50.89 | -42.09 | 1.75 | 51.31 | 21.54 | +29.35 |
| nifty500 | v2 | 36.92 | -26.62 | 31.61 | -26.62 | 1.84 | 31.92 | 21.54 | +10.07 |
| nifty500 | v3 | 62.19 | -56.22 | 53.97 | -56.21 | 1.64 | 54.07 | 21.54 | +32.43 |
| nifty500 | v4 | 40.17 | -28.66 | 34.53 | -28.66 | 1.82 | 34.58 | 21.54 | +12.99 |
| microcap250 | v1 | 27.07 | -47.95 | 23.36 | -50.97 | 0.96 | 22.88 | 29.65 | -6.29 |
| microcap250 | v2 | 16.42 | -27.86 | 14.06 | -30.78 | 0.96 | 14.10 | 29.65 | -15.59 |
| microcap250 | v3 | 34.54 | -50.30 | 29.34 | -52.82 | 1.08 | 28.98 | 29.65 | -0.31 |
| microcap250 | v4 | 22.56 | -29.15 | 19.50 | -33.59 | 1.13 | 19.32 | 29.65 | -10.15 |
| mcap1500to5000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |
| mcap5001to10000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |
| mcapover10000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |

**pit, tradeable profile**

| universe | arm | tax off: CAGR% | MaxDD% | tax on, headline: CAGR% | MaxDD% | Sharpe | tax on, sold on the last day: CAGR% | investable buy & hold, taxed: CAGR% | gap |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| midcap150 | v1 | 37.58 | -41.97 | 31.68 | -40.84 | 1.30 | 31.94 | 20.50 | +11.18 |
| midcap150 | v2 | 26.70 | -20.50 | 22.63 | -20.53 | 1.51 | 22.80 | 20.50 | +2.13 |
| midcap150 | v3 | 43.51 | -44.18 | 37.74 | -43.01 | 1.35 | 38.01 | 20.50 | +17.24 |
| midcap150 | v4 | 31.15 | -21.45 | 26.74 | -21.47 | 1.52 | 26.92 | 20.50 | +6.24 |
| nifty100 | v1 | 22.62 | -31.52 | 18.52 | -31.55 | 0.99 | 18.77 | 18.97 | -0.45 |
| nifty100 | v2 | 15.92 | -16.22 | 13.36 | -16.22 | 1.14 | 13.55 | 18.97 | -5.61 |
| nifty100 | v3 | 22.41 | -35.30 | 18.83 | -35.29 | 0.91 | 19.08 | 18.97 | -0.14 |
| nifty100 | v4 | 15.65 | -24.77 | 13.23 | -24.77 | 0.99 | 13.40 | 18.97 | -5.74 |
| nifty50 | v1 | 17.79 | -32.14 | 14.86 | -32.18 | 0.83 | 15.10 | 17.24 | -2.38 |
| nifty50 | v2 | 13.51 | -17.24 | 11.58 | -17.31 | 0.94 | 11.76 | 17.24 | -5.66 |
| nifty50 | v3 | 20.77 | -30.33 | 17.97 | -30.45 | 0.88 | 18.16 | 17.24 | +0.73 |
| nifty50 | v4 | 15.94 | -16.99 | 13.64 | -17.02 | 0.99 | 13.78 | 17.24 | -3.60 |
| midcap50 | v1 | 24.03 | -31.92 | 19.65 | -31.92 | 1.00 | 20.12 | 18.72 | +0.93 |
| midcap50 | v2 | 17.68 | -14.66 | 14.82 | -15.04 | 1.14 | 15.10 | 18.72 | -3.90 |
| midcap50 | v3 | 31.25 | -28.72 | 26.23 | -28.72 | 1.15 | 26.76 | 18.72 | +7.51 |
| midcap50 | v4 | 20.60 | -13.54 | 17.33 | -15.58 | 1.19 | 17.66 | 18.72 | -1.39 |
| midcap100 | v1 | 28.05 | -41.34 | 23.80 | -41.34 | 1.02 | 23.98 | 18.78 | +5.02 |
| midcap100 | v2 | 18.16 | -21.98 | 15.23 | -21.98 | 1.08 | 15.34 | 18.78 | -3.55 |
| midcap100 | v3 | 34.11 | -41.85 | 29.22 | -41.85 | 1.11 | 29.34 | 18.78 | +10.44 |
| midcap100 | v4 | 21.58 | -22.41 | 18.38 | -22.38 | 1.13 | 18.47 | 18.78 | -0.40 |
| nifty200 | v1 | 41.74 | -40.12 | 34.45 | -40.13 | 1.37 | 34.80 | 18.57 | +15.88 |
| nifty200 | v2 | 24.66 | -29.93 | 20.64 | -29.92 | 1.38 | 20.83 | 18.57 | +2.07 |
| nifty200 | v3 | 43.04 | -47.75 | 36.83 | -47.49 | 1.32 | 37.02 | 18.57 | +18.26 |
| nifty200 | v4 | 25.48 | -32.77 | 21.48 | -32.73 | 1.24 | 21.62 | 18.57 | +2.91 |
| smallcap250 | v1 | 38.49 | -43.83 | 33.35 | -43.83 | 1.32 | 33.13 | 23.42 | +9.93 |
| smallcap250 | v2 | 22.63 | -25.29 | 19.54 | -25.29 | 1.33 | 19.39 | 23.42 | -3.88 |
| smallcap250 | v3 | 50.62 | -46.79 | 46.34 | -46.79 | 1.54 | 46.15 | 23.42 | +22.92 |
| smallcap250 | v4 | 29.75 | -25.81 | 25.94 | -25.81 | 1.51 | 25.78 | 23.42 | +2.52 |
| nifty500 | v1 | 57.32 | -44.83 | 50.30 | -44.83 | 1.73 | 50.72 | 21.54 | +28.76 |
| nifty500 | v2 | 36.92 | -26.62 | 31.61 | -26.62 | 1.84 | 31.92 | 21.54 | +10.07 |
| nifty500 | v3 | 61.72 | -56.22 | 54.14 | -56.21 | 1.65 | 54.23 | 21.54 | +32.60 |
| nifty500 | v4 | 40.17 | -28.66 | 34.53 | -28.66 | 1.82 | 34.58 | 21.54 | +12.99 |
| microcap250 | v1 | 27.83 | -47.96 | 23.19 | -50.96 | 0.95 | 22.70 | 29.65 | -6.46 |
| microcap250 | v2 | 16.42 | -27.86 | 14.06 | -30.78 | 0.96 | 14.10 | 29.65 | -15.59 |
| microcap250 | v3 | 35.08 | -50.34 | 30.39 | -52.80 | 1.11 | 30.03 | 29.65 | +0.74 |
| microcap250 | v4 | 22.56 | -29.15 | 19.50 | -33.59 | 1.13 | 19.32 | 29.65 | -10.15 |
| mcap1500to5000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |
| mcap5001to10000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |
| mcapover10000 | v1-v4 | not available: no membership file for this supplier bucket | | | | | | | |

<!-- end of tax-on tables -->

## Variants tested

- Exposure timing rules (breadth variants, panic exit, index trend gate,
  dispersion tilt): rejected.
- Holding the top 8 instead of 12: accepted.
- Dynamic concentration, EWMA volatility, combined signals, intraday features, a
  feature-stability filter, other training schemes: rejected or no better.
- Tradeability filter, redeploying unfilled cash, a 20% position trim: rejected.
- Rebalance cadence 5 to 60 days: none beat 20 beyond seed noise.
- Shuffled scores: the real model beats all 100 shuffles.
- Drawdown exits and the 20% drawdown stop (v5, v6): rejected.

## Known limits

- **Survivorship bias:** static universes are today's members backfilled. Pit runs
  use membership files that fail validation; the market-cap buckets have none.
- **One run per cell:** seeds alone move a cell's CAGR by about 0.4 points (one
  standard deviation). There is no significance test.
- **Capacity:** at Rs 10 lakh, cells in the larger and smaller-cap universes trade a
  large share of a name's volume; the run log prints a `CAPACITY WARNING`.
- **Charges** use one rate table for the whole window.
- **The Nautilus port** has no tax, cap or impact, and fills every order at one
  quote, so it checks bookkeeping and timing, not execution.
- **Prices** are split-adjusted, so share counts are on the adjusted basis.
- **The trading calendar** ends on 2026-06-08.
- **The capital ladder** view is empty; no runs feed it.
- Not tested on Windows. See `KNOWN_ISSUES.md` for the full list.
