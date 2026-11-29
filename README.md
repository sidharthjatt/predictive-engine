# predictive-engine

A backtest of a cross-sectional equity ranking strategy on Indian stocks (NSE).
Every 20 trading days a LightGBM model ranks a universe, the strategy holds the
top 8 names, and orders fill at the next open with Zerodha delivery charges,
slippage and, optionally, Indian capital-gains tax. A port of the execution path
to NautilusTrader checks the engine's bookkeeping. These are backtests, not live
or paper trading.

## What it does

- **Universes:** `nifty50`, `nifty100`, `nifty200`, `nifty500`, `midcap50`,
  `midcap100`, `midcap150`, `smallcap250`, `microcap250`, and three market-cap
  buckets, `mcap1500to5000`, `mcap5001to10000`, `mcapover10000`.
- **Model:** LightGBM regressor (`n_estimators=400`, `learning_rate=0.03`,
  `max_depth=6`, `num_leaves=48`, `subsample=0.8`, `colsample_bytree=0.8`,
  `min_child_samples=100`), ten seeds averaged, retrained monthly on an expanding
  window. The target is the 20-session forward return, ranked per date.
- **Features:** 17, defined as `FEATS_V2` in `market_data.py`: momentum
  (`mom_20`, `mom_120`, `mom_12_1`), reversal (`rev_5`, `rev_1`), volatility and
  risk (`vol_20`, `vol_ratio`, `idio_vol_60`, `beta_60`, `downside_vol_60`),
  liquidity (`amihud_20`, `turnover_z`, `vol_price_div`), trend quality
  (`trend_consistency_20`, `path_smooth_60`, `dist_high_252`) and `rsi_14`. Each
  is z-scored across the names of its date (in pit runs, the index members on
  that date).
- **Portfolio:** the top 8 names are bought; a held name is sold when it falls
  out of the top 16. Four arms:

  | arm | sizing | exposure |
  |---|---|---|
  | v1 | inverse volatility | 100% invested |
  | v2 | inverse volatility | scaled by breadth (share of names with positive 20-day momentum) |
  | v3 | proportional to volatility | 100% invested |
  | v4 | proportional to volatility | scaled by breadth |

  v5 and v6 (v1 and v3 with a 20% drawdown stop) run only when named; they were
  tested and rejected.
- **Execution:** decisions at the close, fills at the next open. A buy's quantity
  is set from the decision close: book value x exposure x 0.98 x weight, divided
  by the close x (1 + slippage). The fill price is the open x (1 +/- 0.15%
  slippage), rounded to the paisa. A buy that cash cannot fully cover is trimmed
  to what fits if that is at least half the wanted quantity, else refused. A name
  trades only on a session with a price row. Idle cash earns nothing.

## Install

Python 3.12 (3.12.13 reproduces the results) and the price data, which is not in
git: ask the repository owner for a copy and put it under `data/raw/` (see "Price
data"). Create the venv on an internal disk: macOS `._` files on exFAT or FAT
drives break installed packages.

```bash
python3.12 -m venv venv
./venv/bin/python -m pip install -r requirements.txt -c installed_versions.txt
./venv/bin/python checks.py check_data          # static price files against data/RAW_DATA_SHA256.txt
./venv/bin/python checks.py check_data --pit    # pit price and membership files
```

## Run

```bash
./venv/bin/python run.py --universe midcap50 --arm v2              # one cell
./venv/bin/python run.py --universe nifty50 --arm all --tax on     # four arms, taxed
./venv/bin/python run.py --universe all --arm all                  # everything
./venv/bin/python run.py --list                                    # print the plan only
./venv/bin/python run.py --report readme_tax_tables                # rewrite the tables below
./venv/bin/python checks.py                                        # every check
./venv/bin/python checks.py --slow                                 # also the checks that refit the model
./venv/bin/python checks.py nt_verify --universe=nifty100 --arm=v2 # one check
./venv/bin/python dashboard.py export && ./venv/bin/python dashboard.py build
```

The first run of a universe builds its score panel (minutes to over an hour,
depending on its size); later runs reuse it from `cache/`. A run writes its
outputs to `results_<universe>/metrics/` and a copy to `runs/<timestamp>_<selection>/`
with `run.log`, `RUN.txt` and a cost summary. Only one `run.py` may run at a time
in a folder; use separate clones to run in parallel. Each run rebuilds the
dashboard (`dashboard/dashboard.html`); `dashboard/PUBLISHED_RUNS.txt` names the
run folders behind the tables below, and every other finished run is shown as ad
hoc.

- `run.py --report NAME` runs one report and nothing else: `readme_tax_tables`,
  `year_by_year`, `capital_ladder`, `cell_reports`, `impact_sweep`. Reports read
  existing runs and write to `diagnostics/` (not tracked).
- `checks.py` runs every fast gate and check, each in its own process (about 47
  minutes); `checks.py TOOL [ARGS]` runs one. The tools are listed at the top of
  `checks.py`.
- `nautilus_port.py TOOL` runs a port tool by hand: `nt_data`, `nt_run`,
  `nt_execute`, `nt_export_scores`, `nt_daily_compare`, `nt_holdings_compare`,
  `depth_compare`.

## Options

| option | default | meaning |
|---|---|---|
| `--universe TAG[,TAG]` or `all` | all | universes to run |
| `--arm NAME[,NAME]` or `all` | all (v1-v4) | arms; v5 and v6 only by name |
| `--rebal N` | 20 | rebalance cadence in trading days |
| `--tax on\|off` | off | capital-gains tax in the loop |
| `--profile research\|tradeable` | research | tradeable adds the participation cap |
| `--survivorship static\|pit` | static | pit uses point-in-time index membership and with-survivorship prices |
| `--capital RUPEES` | 1000000 | starting capital; other values need `--profile tradeable` and `--impact` |
| `--impact K` | 0 | square-root market impact (tradeable only) |
| `--cap F` | profile's own | participation cap as a fraction of 20-session median volume (tradeable only) |
| `--fixed-capital` | off | size from min(capital, equity); profit is not reinvested |
| `--buy-shortfall trim\|refuse` | trim | what a buy does when cash is short |
| `--start YYYY-MM-DD` | 2019-01-01 | backtest start; scoring starts three years earlier |
| `--dd L`, `--dd-m m`, `--dd-floor F` | off | drawdown limit on exposure; exploratory, not validated |
| `--steps all\|pipeline\|arms` | all | which steps to run |
| `--list`, `--dry-run` | | print the plan (and output paths) without running |
| `--fresh` | | clear caches and rebuild |

A setting other than its default adds a suffix to every output name (`_tax`,
`_tradeable`, `_pit`, `_cap<rupees>`, ...) and to the run folder name.

## Look-ahead safeguards

- **Training labels:** a row trains the model only if its label ends at least 2
  sessions before the scored month (`model.training_set`: a label-end purge plus
  a 2-session embargo on the panel's own calendar).
- **Features:** computed from rows up to the decision date; in pit runs the
  cross-section (z-score peers, market return, breadth) is the members on that
  date only. No price is repaired with later data.
- **Execution:** decide at the close of t, size from that close, fill at the open
  of t+1. A name with no row on a session does not trade on it.
- **Checks:** `checks.py` runs `leakage_check1_causality` (corrupting every row
  after t leaves every feature at t bit-identical), `leakage_check2_trading_purge`
  (the purge gap holds in every trained month), `check_b_exec_timing` (every port
  fill is the next open) and `lookahead_proof` on nifty50 static: removing or
  adding noise to every input after a cut date leaves every decision, fill and
  holding up to that date unchanged. Run it on another cell with
  `checks.py lookahead_proof --universe U --mode static|pit --arms v1,v2,v3,v4 --cut YYYY-MM-DD`.

## Costs and tax

Charges follow Zerodha's delivery-equity schedule (`costs.py`): brokerage, STT,
exchange and SEBI fees, stamp duty, GST and the DP charge on sells, plus 0.15%
slippage. With `--tax on`, short- and long-term capital-gains tax is assessed per
financial year by sale date (the 2024-07-23 rate change applies by sale date, the
LTCG exemption by financial year), with the 4% cess, set-off, and 8-year loss
carry-forward, and deducted from cash in the loop; a year still open at the end of
the window is settled on its last session. Every run reconciles cash, charges,
slippage and tax to the paisa and prints the totals at the end of its log.

## The Nautilus port

`nautilus_port.py` runs the execution path on NautilusTrader with the engine's
scores as input (`nt_export_scores` writes them to parquet; no model runs in the
port). It uses the same sizing, exposure and next-open timing and fills each order
in full at one synthetic opening quote. `checks.py nt_verify --universe=U --arm=A`
runs the port and the engine for one cell and compares them on every rebalance
date: the same names and identical share counts. `checks.py` gates 39 of the 48
default cells this way (static, research, tax off, cadence 20); the 9 it does not
gate are listed with the reason in `NT_VERIFY_UNGATED` in `checks.py`.

## Price data

Static runs read `data/raw/Final_Without_Survivorship_Data/`, one folder per
universe with one CSV per NSE symbol and one for the index. Pit runs also read
`data/raw/Final_With_Survivorship_Data/` and `data/raw/Survivorship_Bias/` (the
membership files). About 3 GB in all; the panels under `cache/` grow to about
6 GB. `checks.py check_data` verifies every file against the tracked SHA-256
manifests.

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
## What was tested

- Exposure timing (breadth fraction, square-root, median and percentile rules,
  conditional cuts, breadth delta, panic exit, index trend gate, dispersion tilt):
  rejected, each fixed against its rule before the run.
- Holding the top 8 of the top 12 instead of the top 12: accepted, and not
  contradicted when re-tested against 12 on two universes.
- Dynamic concentration, EWMA volatility, multi-signal and IC-weighted signal
  combinations, intraday high/low features, a sign-stability feature filter:
  rejected.
- Training schemes: expanding window with uniform weights was already best.
- Tradeability filter, redeploying unfilled cash, a 20% position trim: rejected.
- Rebalance cadence 5 to 60 days: no cadence beat 20 beyond seed noise.
- Shuffled scores against the real model: the real model beat all 100 shuffles.
- Portfolio drawdown exits (three versions) and a 20% drawdown stop on v1 and v3
  (v5, v6): rejected.

## Known limits

- **Survivorship bias in static runs.** A static universe is today's members
  backfilled over the window. Pit runs use the supplier's membership files, which
  fail validation (some later joiners appear in early lists) and are used by the
  owner's decision; some dropped members have no price file. The three
  market-cap buckets have no membership files and run static only.
- **One run per cell.** Model seeds alone move a cell's CAGR: over five 10-seed
  ensembles, nifty50 pit v3 tax off has a standard deviation of 0.41 points.
  Differences of a point or two between cells are not meaningful on their own. No
  significance test has been run on the edge over buy & hold.
- **Capacity.** At Rs 10 lakh, cells in nifty500, smallcap250, microcap250 and the
  market-cap buckets place fills that are a large share of a name's traded value;
  each run's log prints a `CAPACITY WARNING` for those cells. The tradeable
  profile is not gated by any check.
- **Charges** use one rate table for every fill since 2019; dated changes to
  exchange, SEBI and stamp-duty rates are not applied.
- **The Nautilus port** has no tax ledger and applies neither the participation
  cap nor market impact, so it checks tax-off research cells only, at cadence 20.
  It fills every order in full at one synthetic quote: it checks bookkeeping and
  timing, not execution. Pit cells, v5/v6 and most `--dd` cells are not covered.
- **Prices are adjusted** for later splits and bonuses, so share counts and fill
  prices are on the adjusted basis and are not placed on NSE's historical tick.
- **The trading calendar** (`data/nse_trading_calendar.csv`) ends on 2026-06-08
  and no tool in the repository extends it.
- **The capital ladder** report reads runs at several capitals that have not been
  made from the current code, so the dashboard's ladder view is empty.
- **Not tested on Windows.** See `KNOWN_ISSUES.md` for the full list.
