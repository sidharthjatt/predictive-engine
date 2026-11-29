# Known issues

Open defects, limits and deliberate decisions, as they stand now.

## Reading the results

### Noise tests cannot be rerun

The noise harness is gone. `experiments/DRAWDOWN_STOP_BAND.csv` is still read by
`portfolio.py`, but nothing can recompute it; a new noise test is a new trial.

### Pit cells are not covered by nt_verify

The port has no membership rule, so pit runs skip the Nautilus steps. Pit figures are
engine figures only.

### microcap250's with-survivorship prices come from a different source

Its with-survivorship files differ from the static copies by a few paise (another
data source), so microcap250 pit against static mixes a data change with the
membership change.

### VIJAYA has no with-survivorship price file

The nifty500 and smallcap250 membership files list VIJAYABANK, which has no price
file, so pit runs count it as a member with no prices.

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
assessment and the final settlement come after the fills). This is a choice.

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

Both are rejected and none of their cells is checked. Their figures predate the
current data and tax ledger.

### validate_engine and validate_sizing answer T3 with different engines

They use different engines and have disagreed in sign. Quote a T3 result with its
engine named.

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
but this has been shown on midcap50 only.

### platform_identity needs a git checkout or a tracked-file manifest

Without `.git` or `TRACKED_FILES_SHA256.txt` (not in the tree) the check is skipped.

### Documented commands are checked by hand

No gate runs the README commands. Use the venv interpreter for everything.

### Stage new files before running the checks, and quote that run

Several checks list files with `git ls-files`, so run `checks.py` after `git add` and
before `git commit`.

### A check has to test the code that shipped

When a change is said to be verified, run the path yourself. No check confirms that
every universe appears in every per-universe table.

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

A long-run median falsely flagged universes whose names mostly listed late.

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

### Two merged pull request refs on GitHub hold rewritten history

`refs/pull/1/head` and `refs/pull/2/head` keep pre-rewrite commits; only GitHub
support can delete them.

### Retired scripts are not in the repository

Old studies and standalone checks exist only in git history.

## Out of scope

### Live orders are outside this repository

There is no live mode: no decision on the last day, no seeding from real holdings and
no order writer or broker link.
