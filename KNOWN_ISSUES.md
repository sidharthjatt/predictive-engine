# Known issues

Open defects, limits and deliberate decisions that a reader of this repository's code
and figures has to know. Each entry states what is true now and, where there is one,
what to do about it.

## Reading the results

### Noise tests cannot be rerun

The noise harness is not in the repository. A noise or seed-band test on the current
data and tax ledger needs new code, and its result is a new trial, not a refresh of an
earlier one. `experiments/DRAWDOWN_STOP_BAND.csv` is still read by `portfolio.py`, but
nothing in the repository can recompute it.

### Pit cells are not covered by nt_verify

The Nautilus port has no membership rule and no index exit, so a pit run skips the
Nautilus steps (`run.PIT_NOT_RUN`) and `checks.NOT_COVERED` lists every pit cell. Pit
figures are engine figures only.

### microcap250's with-survivorship prices come from a different source

The microcap250 files in `data/raw/Final_With_Survivorship_Data/` differ from their
copies in `Final_Without_Survivorship_Data/` (Kite against upstox, prices a few paise
apart). The other universes' shared files are byte-identical. A microcap250 pit
result against static therefore mixes a data change with the membership change.

### VIJAYA has no with-survivorship price file

VIJAYA exists only in the without-survivorship folders. The nifty500 and smallcap250
membership files list VIJAYABANK, which has no price file either, so pit runs count
VIJAYABANK as a member with no prices. Which company VIJAYABANK means has not been
checked.

### Charges use today's rate table for every fill; tax is dated

`costs.compute_leg_charges` takes no date and `SPEC_LOCK` fixes current rates, so STT,
stamp duty, exchange and SEBI fees and GST are charged at today's rates on every fill
back to 2019. Capital-gains tax follows the sale date (`costs.regime_of`). The error in
charges is of unknown size and sign, because the historical rate tables are not in the
repository. Making charges dated changes every published cost figure.

### The Nautilus port applies neither the participation cap nor impact

`PredictiveEngineStrategy` in `nautilus_port.py` sizes orders with no participation
cap and fills at open x (1 +/- `SLIPPAGE`). A run with `--profile tradeable`, `--cap`
or `--impact` still writes port reports under its `@tradeable`, `@pcap...` or
`@impact...` folder, but they describe the uncapped, flat-slippage strategy.
`checks.py nt_verify` checks research-profile cells only, so every capped or impact
figure is unverified by the port.

### Fixed capital is checked by engine_tests fixed_capital only

The port and `checks.py nt_attribution` have no fixed-capital rule; a port report under
an `@fixed` folder describes the compounded strategy. `checks.py engine_tests
fixed_capital` is the only check of the mode. Choices built into it: held names are not
trimmed, so a winner can lift invested value above the book (`MaxInvested_base%`); the
basket and index reset to min(base, equity) at the close of each grid day; the engine
refuses the mode with `--dd` and with v5 and v6.

## Tax and costs

### Costs are reported and reconciled in every run

Every run writes `COSTS_<tag>.csv`, `COST_LOTS_<tag>.csv`, `COST_TAX_YEARS_<tag>.csv` and
`COST_SUMMARY_<tag>.txt`. The run fails unless cash, per-fill charges, yearly tax
(replayed through `costs.Ledger`) and the buy & hold (`backtest_runs.held_lots`)
reconcile to the paisa, and the printed tax total matches (`reports.check_tax_total`).
`checks.py code_checks cost_reconcile` and `checks.py engine_tests tax_total` run these
checks.

### Tax rules, and what is left out

The ledger in `costs.py` follows the Income-tax Act for listed equity: long-term only
after more than twelve calendar months; a net short-term loss is set off against
long-term gains in the year; losses carry forward 8 years (long-term losses against
long-term gains only), before the LTCG exemption; 4% cess. `checks.py engine_tests
tax_rules` checks each rule on a hand-worked case.

Left out: surcharge, the basic exemption limit, advance-tax instalments. Carry-forward
assumes every return was filed on time, and the portfolio gets the whole per-person
LTCG exemption.

### How tax is settled at the window's end and on a 31 March trading day

The last, partial financial year is settled on the final session with the full
exemption (`costs.Ledger.due_on`, `assessed_basis = "backtest end"`). On a trading 31
March the year is assessed after that day's fills; otherwise before. The headline buy &
hold never sells and pays no tax. The "sold on the last day" figure (`end_sale=True`)
sells at the open, and that sale is not participation-capped under `--profile
tradeable`. `checks.py tax_acceptance_check` checks these against hand-worked numbers.

### When in the day the annual tax is deducted

`portfolio.py` (touch point 6) deducts each year's tax before the day's fills, so it
reduces the cash the morning's orders are sized from. A year assessed on 31 March while
that day is still in the year, and the final settlement, are deducted after the fills.
This ordering is a decision, not a quoted rule. A taxed run therefore trades
differently from an untaxed one.

### The LTCG exemption follows the financial year; the rate follows the sale date

`LTCG_EXEMPTION_FY_CUT` gives the Rs 1,25,000 exemption from FY2024-25, while
`costs.regime_of` sets the rate by sale date against 2024-07-23. A lot sold in May 2024
is taxed at 10% and draws the new exemption. This follows the reference document's
formula and worked example and is not an off-by-one-year bug.

### Buy quantities come from the decision close; two rules read the fill session

The engine, `checks.py nt_attribution` and the port size every buy at the decision
close: book value less the tax due before the next fills, x exposure x 0.98 x weight,
divided by close x (1 + slippage). The fill session's open sets the fill price, the cash
test and the trim. Two rules read the fill session on purpose: the pit index exit
(touch point 7) sells a name that has left the membership at that session's open, and
drawdown-limit top-ups (`nautilus_port._dd_buy_legs` and its engine counterpart) are
scaled by min(1, cash x 0.98 / need) priced at that open.

### Fill prices are rounded to the paisa, not placed on NSE's tick

Every fill is `costs.fill_price`: round(open x (1 +/- rate), 2). The supplier's prices
are adjusted for later splits and bonuses and carry no unadjusted values, so NSE's
dated tick and price band cannot be applied. Whole-share quantities are therefore
floor(value / adjusted price): before a later split of factor k, up to k times as many
shares fit as could have been bought that day. Volume is adjusted by the same factor,
so the cap, impact and port depth are not affected by it.

## Verification and gates

### v5 and v6 are not gated

Both arms are rejected and outside `--arm all`. None of their nt_verify cells is gated,
and the engine's v5/v6 outputs have not been rebuilt on the current price data and tax
ledger. Every v5/v6 figure in the README predates them.

### validate_engine and validate_sizing answer T3 with different engines

`checks.py validate_engine` decides T3 (inverse-vol against equal-rupee) on
`portfolio.backtest_exposure`, the published engine. `checks.py validate_sizing` uses
`checks.backtest`, which has a slot cap and no exposure mode. The two have disagreed in
sign. Quote a T3 result only with its engine named.

### The port is certified at cadence 20 only

nt_verify's gate runs at cadence 20. `checks.py nt_verify --universe=<u> --rebal=<n>`
reports the port against the vectorised engine at another cadence and always exits 0;
no tolerance has been argued for, so it is not gated.

### Nautilus reports are not byte-reproducible

`event_id`, `position_id` and `init_id` in the Nautilus report CSVs are random UUIDs. To
compare two runs, drop those columns and sort the rows. nautilus_trader is pinned at
1.229.0 in `requirements.txt`; older versions stamp fills at 15:30 instead of 09:16.

### The port skips a rebalance when no symbol has momentum

`PredictiveEngineStrategy.rebalance` returns early when no symbol has 20-day momentum.
Under mode "none" (v1, v3) the engine never reads momentum and would trade. With
`WARMUP_DAYS = 200` this does not arise in the current window. If nt_verify fails on a v1
or v3 cell at the first rebalance after a data gap, look here first.

### Cross-platform identity is proven on one universe

pandas grouped and rolling variance and its default CSV float parser give different
bits on macOS and Linux, so the pipeline uses numpy replacements and
`market_data.read_table`. `checks.py code_checks platform_identity` fails on any direct
`pd.read_csv` or pandas rolling or grouped variance. Byte identity across platforms has
been shown on midcap50 only.

### platform_identity needs a git checkout or a tracked-file manifest

The check lists tracked `.py` files with `git ls-files`. Outside a checkout it falls
back to `TRACKED_FILES_SHA256.txt`; with neither it exits 3, a named skip. No manifest is
in the tree, so a copy without `.git` skips this check.

### Documented commands are checked by hand

No gate runs the commands in the README. `checks.py` imports every module, so a missing
package fails by name. Use the venv interpreter for everything: child steps inherit
`sys.executable`, and a system `python3` without lightgbm fails. Only `checks.py
check_data` runs on the standard library alone.

### Stage new files before running the checks, and quote that run

Several checks list files with `git ls-files`, so an untracked `.py` file is invisible
to them and a run before `git add` can pass on a tree the commit does not contain. Run
`python checks.py` after `git add` and before `git commit`, and quote that run. No hook
enforces this.

### A check has to test the code that shipped

Changes have been declared safe on evidence about something else. These guards exist
for that reason: `checks.py gate_compare` compares only files the cell under test wrote
and fails on any it cannot account for; `portfolio.backtest_exposure` refuses a
participation cap passed without `vol20`; research-only callers use
`costs.research_only`, which refuses a non-research profile. No check confirms that
every registered universe appears in every per-universe table. When a commit says a
path was not exercised or was verified, run that path yourself.

## Data and calendar

### No forward-looking repair, label or cross-section

- Prices: `adj_close` as delivered, with `market_data.canonical_price`'s close fallback;
  no cleaning that reads later sessions.
- Labels: a row trains a month only if its `label_end` is on or before the purge limit
  (`model.training_set`); `y_rank` is ranked per month over those labels.
- Pit cross-sections (z-scores, the equal-weight market, v2/v4 breadth) use only the
  members on the date. Before the first effective date a row is kept only if its
  symbol is in the first list (`market_data.member_mask`, `portfolio.breadth_momentum`).
- `market_data.group_mean_std` sums each date with `math.fsum`, so a date's z-scores do
  not depend on later cross-sections.

The membership files themselves carry look-ahead (`market_data.LOOKAHEAD_NOTE`), and
static mode uses today's members throughout. `checks.py leakage_check2_trading_purge`
and `checks.py lookahead_proof` test the rules above.

### Four price drops are not adjusted for a corporate action

AGI (2019-08-19, -66%), THOMASCOOK (2019-12-05, -53%), SUVEN (2020-01-21, -93%) and
TATACHEM (2020-03-04, -53%) fall in one session with no adjustment. Each looks like a
demerger, which is not confirmed. They stay in the universes because they could be
traded, and each lowers its universe's equal-weight basket on that day.

### The three market-cap buckets are static only

`mcap1500to5000`, `mcap5001to10000` and `mcapover10000` have no membership files and no
with-survivorship prices, so `settings.pit_variant` raises `PitNotAvailable` and
`run.py --survivorship pit` refuses or leaves them out. Their likely survivorship and
look-ahead bias cannot be measured; each row's `bias_note` says so in the outputs. The
benchmark is the broad NIFTY 500. The eight mcap1500to5000 and mcap5001to10000 cells are
in `checks.NT_VERIFY_UNGATED` until nt_attribution and the port apply the engine's row
rule.

### The NSE trading calendar is frozen, with no generator

`data/nse_trading_calendar.csv` filters every panel (`market_data._load_calendar`,
`_check_calendar`) and ends on 2026-06-08. Nothing in the repository extends it, and no
source of new sessions has been chosen. Do not hand-edit it: a wrong tail changes every
backtest window.

### No price file has a row for 2020-01-07

2020-01-07 was an NSE session and the calendar keeps it, but no supplier file has a row
for it, so the panel skips it and every later rebalance falls one session later than
the calendar would put it. `market_data.thin_sessions` lists such sessions in RUN.txt;
it reports and changes nothing.

### The calendar density guard compares against the per-year median

`market_data._check_calendar` refuses to drop a calendar holiday that carries as many
symbols as the median day of its own year. This is weaker than a long-run median, which
falsely flagged universes whose names mostly listed late.

### The vendor's `_gap_filled` and `_dq_score` columns are not read

No code reads either column. Synthetic rows fall almost entirely on non-trading days and
are dropped by the calendar; that is the only protection. A different calendar or
extract would feed their made-up volume into `market_data.median_volume`, the cap's
denominator. Rows are not filtered on `_dq_score` because its scale is undocumented.

### The buy & hold baskets do not apply the row rule

The strategy trades a name only on sessions with a row. Both buy & holds in
`backtest_runs.py` (the reference `px.pct_change().mean(axis=1)` and the held-lots
basket) use the forward-filled panel, so a gap enters them as zero returns followed by
one catch-up return.

## Code and maintenance

### `Universe.year_range` is set by no universe

`settings.Universe` cuts by `year_range` when set and by `date_range` otherwise. Every
universe passes `year_range=None`, so the year branch is unreachable; it would also run
past `BT_END_DATE`. Remove the field and branch.

### --arm does not narrow v2FINAL_*

`backtest_runs.py` always backtests v1 and v2 and rewrites `v2FINAL_comparison.csv`,
`v2FINAL_yearly.csv`, `v2FINAL_equity.csv`, `v2FINAL_params.json` and
`chart_v2FINAL.png`, whatever `--arm` selects, because `run_v34` and the reports need
them. The numbers do not change. The `buyhold` column there is the daily-rebalanced
reference basket. Everything else (`v34_*`, logs, audit trails) follows the selection.

### Combined charts are not byte-reproducible

`reports.py` saves with `bbox_inches="tight"`, which has produced different image sizes
on identical inputs. Do not use a `chart_COMBINED_*.png` as a byte-comparison fixture.

### make_chart prints no independent check of the index return

`reports.make_chart` prints the measured index return only. A check computed from the
same price slice would agree by construction; the only useful check is the index
provider's published return for the window, which the repository does not have.

### Line-number citations go stale

A `file.py:NNN` citation silently points at a different line after any insertion
above it. Cite code by function or symbol name, and grep for `<file>.py:` before
inserting lines into a file.

### A file that nothing imports or runs is not necessarily dead

A file is dead only if it is not in `backtest_runs.PIPELINE_ORDER` or
`checks.DELEGATES`, no `.py` imports it, its name, stem or a matching glob appears in no
tracked text file, and nothing it writes, including by redirection to stdout, is cited
anywhere.

### Searching for a file's basename does not show whether it is referenced

Files are cited by stem and by glob as well as by name, so `grep -F <basename>` misses
real references. Search for the stem and for matching globs across every tracked file
before calling a file unreferenced.

### Two merged pull request refs on GitHub hold rewritten history

`refs/pull/1/head` and `refs/pull/2/head` point at commits from before a history
rewrite and still contain the removed wording. A push cannot delete them; only GitHub
support can. This is accepted. `main` and the tags are clean.

### Retired scripts are not in the repository

The one-off studies, the noise harness and the standalone check scripts were deleted
and exist only in git history. Their work is either a `checks.py` or
`nautilus_port.py` tool or no longer done; in particular nothing checks registry
coverage of the per-universe tables.

## Out of scope

### Live orders are outside this repository

The code never decides on the window's last day (`portfolio.backtest_exposure`), counts
rebalance days from 2019-01-01, starts from a simulated Rs 10,00,000 book with no input
for real holdings, cash or tax lots, and writes no "trade next" file. Live use would
need a data and calendar append path, a "decide on D" mode, seeding from real holdings,
an order writer with the participation cap, pre-trade checks and a broker link.
