# Known issues

Open defects, limits and decisions. Each entry states the limit, its effect, and
what to do about it.

## Reading the results

### The drawdown stop band cannot be regenerated

`portfolio.py` reads `experiments/DRAWDOWN_STOP_BAND.csv`, but no code in the
repository produces it. Treat the file as fixed input; a new noise test needs its own
harness and counts as a new trial.

### Pit cells are not covered by nt_verify

The port has no membership rule, so pit runs skip the Nautilus steps. Pit figures are
engine figures only and have no independent bookkeeping check.

### microcap250's with-survivorship prices come from a different source

Its with-survivorship files differ from the static copies by a few paise, so
microcap250 pit against static mixes a price-source change with the membership
change. Do not read the whole difference as survivorship bias.

### VIJAYA has no with-survivorship price file

The nifty500 and smallcap250 membership files list VIJAYABANK, which has no price
file, so pit runs count it as a member that can never be bought.

### Charges use today's rate table for every fill; tax is dated

STT, stamp duty, exchange and SEBI fees and GST are charged at current rates back to
2019 (`SPEC_LOCK`); the error's size and sign are unknown. Tax follows the sale date.

### The Nautilus port applies neither the participation cap nor impact

Port reports under `@tradeable`, `@pcap...` or `@impact...` describe the uncapped,
flat-slippage strategy. Capped and impact figures are not verified by the port.

### Fixed capital is checked by engine_tests fixed_capital only

The port and `nt_attribution` have no fixed-capital rule. Held names are not trimmed,
and the mode is refused with `--dd` and with v5 and v6.

## Tax and costs

### Costs are reported and reconciled in every run

Every run writes `COSTS_`, `COST_LOTS_`, `COST_TAX_YEARS_` and `COST_SUMMARY_` files
and fails unless cash, charges, tax and buy & hold reconcile to the paisa.

### Tax rules, and what is left out

Long-term after more than twelve calendar months, set-off, 8-year carry-forward and
4% cess are modelled (`engine_tests tax_rules`). Surcharge, the basic exemption and
advance tax are not; the portfolio gets the whole per-person exemption.

### How tax is settled at the window's end and on a 31 March trading day

The last partial year is settled on the final session with the full exemption. The
headline buy & hold never sells; the "sold on the last day" sale is not capped.

### When in the day the annual tax is deducted

Before the day's fills, so it reduces the cash the morning's orders use (a 31 March
assessment and the final settlement come after the fills). A realised gain that falls
into an already-assessed financial year is not taxed; the run prints a warning with
the count when that happens.

### The LTCG exemption follows the financial year; the rate follows the sale date

A lot sold in May 2024 is taxed at the old 10% rate and gets the new Rs 1,25,000
exemption. This is intended.

### Buy quantities come from the decision close; two rules read the fill session

Buys are sized at the decision close. The pit index exit and drawdown-limit top-ups
use the fill session's open on purpose.

### Fill prices are rounded to the paisa, not placed on NSE's tick

Prices are split-adjusted, so NSE's historical tick and price band cannot be applied,
and before a split more shares fit than could have been bought that day.

## Verification and gates

### v5 and v6 are not gated

Both are rejected arms and none of their cells is checked. Rerun a v5 or v6 cell on
the current data and tax ledger before quoting it.

### validate_engine and validate_sizing run the sub-period test on different engines

Both checks include T3, a sub-period split: inverse-volatility sizing must beat
equal-rupee sizing on Sharpe in 2019-2022 and in 2023-2026, each half tested on its
own. `validate_engine` runs it on `portfolio.backtest_exposure`, the engine the runs
use; `validate_sizing` runs it on the simpler `backtest` in `checks.py`. The two can
disagree in sign on the same universe, so quote a T3 result with its check named.

### The port is certified at cadence 20 only

`nt_verify --rebal=N` reports the gap at another cadence and always exits 0.

### Nautilus reports are not byte-reproducible

`event_id`, `position_id` and `init_id` are random. Drop them and sort rows to compare
runs. nautilus_trader is pinned at 1.229.0.

### The port skips a rebalance when no symbol has momentum

The engine would still trade v1 and v3 then. It does not happen in the current window;
check here if nt_verify fails on v1 or v3 after a data gap.

### Cross-platform identity is proven on one universe

macOS and Linux give the same bits through the numpy replacements and `read_table`,
but this is shown on midcap50 only.

### platform_identity needs a git checkout or a tracked-file manifest

Without `.git` or `TRACKED_FILES_SHA256.txt` (not in the tree) the check is skipped.

### Documented commands are checked by hand

No gate runs the README commands. Use the venv interpreter for everything.

### Stage new files before running the checks, and quote that run

Several checks list files with `git ls-files`, so run `checks.py` after `git add` and
before `git commit`.

### No check confirms that every universe appears in every per-universe table

A universe missing from a report table goes unnoticed by the gates. After changing a
report, check its tables by hand and run the changed path yourself before calling it
verified.

## Data and calendar

### No forward-looking repair, label or cross-section

Prices are used as delivered, labels respect the purge limit, and pit cross-sections
use only members on the date (`leakage_check2_trading_purge`, `lookahead_proof`). The
membership files themselves carry look-ahead (`market_data.LOOKAHEAD_NOTE`).

### Four price drops are not adjusted for a corporate action

AGI (2019-08-19), THOMASCOOK (2019-12-05), SUVEN (2020-01-21) and TATACHEM
(2020-03-04) fall 53-93% in one session, probably demergers, unadjusted.

### The three market-cap buckets are static only

They have no membership files, so their survivorship bias cannot be measured. Their
nt_verify cells are ungated.

### The NSE trading calendar is frozen, with no generator

`data/nse_trading_calendar.csv` ends on 2026-06-08 and nothing extends it. Do not
hand-edit it.

### No price file has a row for 2020-01-07

It was a session, but no file has it, so later rebalances fall one session late.
`RUN.txt` lists such sessions.

### The calendar density guard compares against the per-year median

A date the calendar removes must carry fewer symbols than a normal day of its own
year. A median over the whole history would flag universes whose names mostly listed
late, such as smallcap250. The per-year rule is the weaker test: over seven universes
it passes 23 dates that the whole-history rule flags, each at 0.53-0.60 of its year's
median.

### The vendor's `_gap_filled` and `_dq_score` columns are not read

Synthetic rows are dropped only because they fall on non-trading days.

### The buy & hold baskets do not apply the row rule

They use forward-filled prices, so a gap shows as zero returns and then one catch-up
return.

## Code and maintenance

### `Universe.year_range` is set by no universe

The year branch is unreachable; remove the field and the branch.

### --arm does not narrow v2FINAL_*

v1 and v2 are always run and the `v2FINAL_*` files rewritten, with the same numbers.

### Combined charts are not byte-reproducible

`bbox_inches="tight"` can change the image size. Do not byte-compare them.

### make_chart prints no independent check of the index return

The only real check would be the index provider's published return, which the
repository does not have.

### Line-number citations go stale

Cite code by function or symbol name, not `file.py:NNN`.

### A file that nothing imports or runs is not necessarily dead

It may be cited by stem or glob in another file, or its output may be.

### Searching for a file's basename does not show whether it is referenced

Search for the stem and matching globs too.

### Two pull request refs on GitHub hold commits that are on no branch

`refs/pull/1/head` and `refs/pull/2/head` point at commits outside the branch
history. Only GitHub support can delete them.

## Out of scope

### Live orders are outside this repository

There is no live mode: no decision on the last day, no seeding from real holdings and
no order writer or broker link.
