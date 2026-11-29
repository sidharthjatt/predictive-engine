"""
run.py -- the entry point: choose universes and arms, and every step runs for them.

    python run.py --universe midcap150 --arm v3
    python run.py --universe all --arm all
    python run.py --universe nifty100 --arm v1 --rebal 5
    python run.py --list                 # resolve and print, run nothing
    python run.py --dry-run              # same, with output paths
    python run.py --report NAME [ARGS]   # one hand-run report, no run folder

`python run.py --help` lists the other options (tax, profile, survivorship,
drawdown limit, capital, impact, cap, fixed capital, start, buy shortfall).
Arm steps (backtest_runs.run_arm) take one Universe and one Arm; pipeline steps
(backtest_runs.PIPELINE_ORDER) take a Universe or none. A new universe is one row
in settings.py. Output: results*/metrics/ per universe, runs/ per run.
"""
# ---------------------------------------------------------------------------
# Determinism pin, set before any numeric library is imported.
# OpenMP/BLAS runtimes read their thread count when they initialise at import, so
# this must run before pandas or lightgbm are imported.
# ---------------------------------------------------------------------------
import os as _os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
           "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    _os.environ[_v] = "1"
_os.environ["PYTHONHASHSEED"] = "0"

import argparse
import re
import sys
from pathlib import Path

import python_floor  # before any third-party import
python_floor.require("run.py")

ROOT = Path(__file__).resolve().parent
python_floor.require_drive("run.py", ROOT)  # also before any third-party import
for _p in (str(ROOT), str(ROOT / "results"), str(ROOT / "nautilus")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import settings                                        # noqa: E402
from settings import REGISTRY             # noqa: E402
from portfolio import ARMS, ALL_ARMS, SHIPPING as SHIPPING_ARMS            # noqa: E402

# ---------------------------------------------------------------------------
# Save and restore module globals
# ---------------------------------------------------------------------------
# Every step runs in one process, so a module global one step reassigns
# (portfolio.TOP_N, market_data.set_mode(...), nautilus_port.set_depth_mode(...))
# would be seen by every later step. `with pinned(): step()` restores the watched
# globals afterwards. State that is not a module global (matplotlib figures,
# pandas options) is not covered.
from contextlib import contextmanager                 # noqa: E402

# Module name -> the globals a caller is known to reassign. Names absent from the
# module are skipped.
WATCHED = {
    "portfolio":      ("TOP_N", "BUFFER", "REBAL", "VOL_WIN", "SLIPPAGE",
                       "START_CAPITAL", "CASH_YIELD"),
    "checks":         ("ENGINE_CORE_TOP_N", "ENGINE_CORE_BUFFER", "ENGINE_CORE_REBAL",
                       "NT_ATTRIBUTION_TOP_N", "NT_ATTRIBUTION_BUFFER",
                       "NT_ATTRIBUTION_REBAL"),
    "market_data":    ("MEMBERSHIP", "SURVIVORSHIP_MODE", "EXIT_POLICY"),
    "nautilus_port":  ("SIZING", "TOP_N", "BUFFER", "REBAL", "DEPTH_MODE", "_VOLUME"),
}


def snapshot():
    """Current values of every watched global in modules already imported.

    Modules are not imported here: nautilus_port would pull in nautilus_trader.
    """
    state = {}
    for name, attrs in WATCHED.items():
        mod = sys.modules.get(name)
        if mod is None:
            continue
        for a in attrs:
            if hasattr(mod, a):
                state[(name, a)] = getattr(mod, a)
    return state


def restore(state):
    """Put every snapshotted value back. Returns (module, name, new, old) per change."""
    changed = []
    for (name, a), old in state.items():
        mod = sys.modules.get(name)
        if mod is None:
            continue
        new = getattr(mod, a, None)
        if new is not old and new != old:
            setattr(mod, a, old)
            changed.append((name, a, new, old))
    return changed


@contextmanager
def pinned(report=None, on_uncovered=None):
    """Run a block, then put every watched global back the way it was.

    Only modules imported before the block opens are covered; watched modules
    first imported inside it are passed to `on_uncovered`. `report` receives the
    list of globals restored.
    """
    before = snapshot()
    loaded_at_entry = {n for n in WATCHED if n in sys.modules}
    try:
        yield
    finally:
        changed = restore(before)
        appeared = {n for n in WATCHED if n in sys.modules} - loaded_at_entry
        if changed and report is not None:
            report(changed)
        if appeared and on_uncovered is not None:
            on_uncovered(sorted(appeared))


# ---------------------------------------------------------------------------
# The invocation contract
# ---------------------------------------------------------------------------
#     def main()      whole-run step, invoked once.
#     def main(u)     per-universe step, invoked once per universe
#                     (backtest_runs.PIPELINE_ORDER's third field).
# Arity is read with ast, without importing the step, so --list does not load
# nautilus_trader.
ALL_UNIVERSES = tuple(REGISTRY)


def _declared_arity(scr, resolver):
    """How many arguments step `scr`'s function declares, read from the source.

    `resolver` is backtest_runs.step_source, returning (file, function name).
    Returns None when the file has no module-level function of that name.
    """
    import ast
    src, fn = resolver(scr)
    src = Path(src)
    tree = ast.parse(src.read_text(), filename=str(src))
    for node in tree.body:                      # module level only: a nested def
        if isinstance(node, (ast.FunctionDef,   # of that name does not count
                             ast.AsyncFunctionDef)) and node.name == fn:
            a = node.args
            return len(a.posonlyargs) + len(a.args) + len(a.kwonlyargs)
    return None


def _resolve_arity(pipeline, resolver):
    """Check every row's declared universe against its step's signature.

    Raises SystemExit at plan time naming every mismatched step. Nothing falls back
    to a default, which would silently run less than was asked.
    """
    bad = []
    for row in pipeline:
        label, scr, tag = row[0], row[1], (row[2] if len(row) > 2 else None)
        n = _declared_arity(scr, resolver)
        if n is None:
            bad.append(f"    {label:<9} {scr:<28} names no module-level function in its file "
                       f"(backtest_runs.STEP_HOME)")
        elif n not in (0, 1):
            # A programming error: no selection makes a two-argument step runnable.
            bad.append(f"    {label:<9} {scr:<28} main() takes {n} arguments; "
                       f"the contract is main() or main(u)")
        elif tag is not None and n == 0:
            bad.append(f"    {label:<9} {scr:<28} PIPELINE_ORDER names universe "
                       f"'{tag}' but main() takes none")
        elif tag is None and n == 1:
            bad.append(f"    {label:<9} {scr:<28} main() takes a universe but "
                       f"PIPELINE_ORDER names none")
        elif tag is not None and tag not in REGISTRY:
            # A step registered to an unknown universe would never be selected,
            # and the run would still report success.
            bad.append(f"    {label:<9} {scr:<28} names universe '{tag}', which the "
                       f"registry does not define (known: {', '.join(sorted(REGISTRY))})")
    if bad:
        raise SystemExit(
            "INVOCATION CONTRACT VIOLATED -- refusing to start.\n"
            + "\n".join(bad)
            + "\n  A step declares whether it takes a universe by its signature;\n"
              "  backtest_runs.PIPELINE_ORDER declares which universe it is invoked for.\n"
              "  The two must agree. Nothing defaults.")


def show(p):
    """A path relative to the repository when it is inside it, else as given.

    A universe may keep its metrics outside the checkout.
    """
    p = Path(p)
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def resolve_universes(name):
    """The selected Universe rows for --universe.

    Accepts "all", a single tag, or a comma-separated list ("midcap150,nifty100");
    whitespace around a tag is ignored. The result is in REGISTRY order and a
    repeated tag counts once, so the same selection always produces the same
    artefact names. Under --survivorship pit, "all" means every universe with
    point-in-time sources.
    """
    if name in ("all", None):
        # Universes pit leaves out are printed by main() and kept in PIT_LEFT_OUT.
        from settings import survivorship_axis as _sva
        from settings import has_pit
        if not _sva.is_default():
            return [u for u in REGISTRY.values() if has_pit(u)]
        return list(REGISTRY.values())
    want = [t.strip() for t in str(name).split(",") if t.strip()]
    if not want:
        raise SystemExit("--universe was empty; give a tag, a comma-separated list, "
                         f"or 'all'. known: {', '.join(REGISTRY)}")
    # Names every unknown tag and exits with status 2.
    from settings import check_tags
    check_tags(want)
    sel = set(want)
    return [u for t, u in REGISTRY.items() if t in sel]


def resolve_arms(name):
    """The selected Arm objects for --arm.

    Accepts "all", a single name, or a comma-separated list ("v1,v3"). The result
    is in ALL_ARMS order and a repeated name counts once. "all" is the core four;
    the stop arms v5 and v6 (portfolio.STOP_ARMS) are selected by name only.
    """
    if name in ("all", None):
        return list(ARMS.values())
    want = [t.strip() for t in str(name).split(",") if t.strip()]
    if not want:
        raise SystemExit("--arm was empty; give an arm name, a comma-separated "
                         f"list, or 'all'. known: {', '.join(ALL_ARMS)}")
    unknown = [t for t in want if t not in ALL_ARMS]
    if unknown:
        raise SystemExit(f"unknown arm(s) {', '.join(repr(t) for t in unknown)}; "
                         f"known: {', '.join(ALL_ARMS)}")
    sel = set(want)
    return [a for n, a in ALL_ARMS.items() if n in sel]


def pipeline_steps(unis):
    """The backtest_runs.py steps this selection invokes, in order, with their universe.

    Order is backtest_runs.PIPELINE_ORDER's and is never re-sorted, so a consumer
    never precedes its producer. Returns (steps, backtest_runs namespace, dropped);
    each step is (label, script, tag or None), where tag is the universe main(u)
    is given. Whole-run steps are always included.
    """
    import backtest_runs
    # Rebuilt on every call: the inputs depend on the axes and registry rows main()
    # has set.
    backtest_runs.REQUIRED_INPUTS = backtest_runs._required_inputs()
    mod = vars(backtest_runs)

    # Refuse before anything is planned.
    _resolve_arity(mod["PIPELINE_ORDER"], mod["step_source"])

    want = {u.tag for u in unis}
    out, dropped = [], []
    for row in mod["PIPELINE_ORDER"]:
        label, scr, tag = row[0], row[1], (row[2] if len(row) > 2 else None)
        if tag is None:
            out.append((label, scr, None))                 # whole-run
        elif tag not in REGISTRY:
            # Unreachable while _resolve_arity refuses this; kept as a guard.
            dropped.append((label, scr, (tag,)))
        elif tag in want:
            out.append((label, scr, tag))
    return out, mod, dropped


def arm_steps(unis, arms, rebal=None):
    """Every (universe, arm) pair, and an empty skipped list (callers unpack two)."""
    runs, skipped = [], []
    for u in unis:
        for a in arms:
            runs.append((u, a))
    return runs, skipped


# ---------------------------------------------------------------------------
# Pre-flight: refuse to start rather than fail partway through
# ---------------------------------------------------------------------------
def preflight(args, plan):
    """Refuse to start unless every axis of the selection names something that exists
    and the shared results/metrics holds no universe-tagged artefact.

    An unknown name would select an empty set and report success over a smaller
    pipeline. Raises SystemExit naming every offender.
    """
    import portfolio as _arms
    from settings import cadence as _cad
    import costs
    import settings

    bad = []

    unknown_u = [u.tag for u in plan["universes"] if u.tag not in REGISTRY]
    if unknown_u:
        bad.append(f"universe(s) {sorted(unknown_u)} -- registry defines "
                   f"{sorted(REGISTRY)}")

    unknown_a = [a.name for a in plan["arms"] if a.name not in ALL_ARMS]
    if unknown_a:
        bad.append(f"arm(s) {sorted(unknown_a)} -- registry defines {sorted(ALL_ARMS)}")
    # A sealed stop arm is refused here, before any step runs.
    import portfolio as _ar
    for a in plan["arms"]:
        if a.name in _ar.STOP_ARMS:
            try:
                a.kwargs
            except _ar.StopSealed as e:
                bad.append(f"arm {a.name}: {e}")

    if args.rebal is not None:
        try:
            r = int(args.rebal)
            if r < 1:
                raise ValueError
        except (TypeError, ValueError):
            bad.append(f"cadence {args.rebal!r} -- must be a positive integer "
                       f"number of trading sessions (default {settings.DEFAULT_REBAL})")

    if args.profile is not None and args.profile not in settings.profile_axis.PROFILES:
        bad.append(f"profile {args.profile!r} -- settings.profile_axis defines "
                   f"{sorted(settings.profile_axis.PROFILES)}")

    stray = _universe_artefacts_in_shared_metrics()
    if stray:
        bad.append("universe-tagged artefact(s) in results/metrics, which is the "
                   "SHARED directory and no universe's output home: "
                   + ", ".join(sorted(stray)[:8])
                   + (f" (+{len(stray) - 8} more)" if len(stray) > 8 else ""))

    if bad:
        raise SystemExit("REFUSING TO START -- the run names something that does "
                         "not exist:\n" + "\n".join(f"  {b}" for b in bad)
                         + "\n  Nothing has run. See settings.py.")


# Names of per-universe artefacts. They belong in results_<universe>/metrics/,
# never in the shared results/metrics/.
_UNIVERSE_ARTEFACT = re.compile(
    r"^(FINAL_|v2FINAL_|v34_|DAILY_LOG_|daily_trades_|daily_summary_|cash_series_)"
    r"|_(" + "|".join(sorted(REGISTRY)) + r")\.(csv|json|txt|png)$")


def _universe_artefacts_in_shared_metrics():
    """Filenames in results/metrics that belong to a universe; should be empty."""
    import settings
    d = Path(settings.METRICS_DIR)
    if not d.is_dir():
        return []
    return [f.name for f in settings.list_dir(d)
            if f.is_file() and _UNIVERSE_ARTEFACT.search(f.name)]


# The universes "--universe all --survivorship pit" leaves out, as (tag, reason);
# filled by main() and written to RUN.txt.
PIT_LEFT_OUT = []

# The Nautilus steps a pit run leaves out; see build_plan.
PIT_NOT_RUN = ("nt_export_scores", "nt_execute")


def build_plan(args):
    unis = resolve_universes(args.universe)
    arms = resolve_arms(args.arm)
    plan = {"universes": unis, "arms": arms, "pipeline": [], "arm_runs": [],
            "skipped": [], "dropped": []}
    if args.steps in ("pipeline", "all"):
        _pipe_unis = list(unis)
        plan["pipeline"], plan["_run_all"], plan["dropped"] = pipeline_steps(_pipe_unis)
        # Pit runs skip the Nautilus port: it has no membership rule and no index
        # exit, and pit cells are outside nt_verify. The plan names the skipped steps.
        from settings import survivorship_axis as _sva
        if not _sva.is_default():
            plan["pit_not_run"] = [e for e in plan["pipeline"] if e[1] in PIT_NOT_RUN]
            plan["pipeline"] = [e for e in plan["pipeline"] if e[1] not in PIT_NOT_RUN]
    if args.steps in ("arms", "all"):
        plan["arm_runs"], plan["skipped"] = arm_steps(unis, arms, args.rebal)
    return plan


def print_plan(plan, args, show_paths=False):
    unis, arms = plan["universes"], plan["arms"]
    print("=" * 96)
    print(f" RESOLVED PLAN   --universe {args.universe}   --arm {args.arm}   "
          f"--steps {args.steps}" + (f"   --rebal {args.rebal}" if args.rebal else ""))
    print("=" * 96)
    print(f"  universes ({len(unis)}): " + ", ".join(u.tag for u in unis))
    print(f"  arms      ({len(arms)}): " + ", ".join(f"{a.name}[{a.mode}/{a.sizing}]" for a in arms))
    if args.rebal:
        print(f"  rebalance cadence: {args.rebal} (default 20)")
    else:
        print(f"  rebalance cadence: 20 (default, unchanged)")
    import portfolio as _bsf
    import settings
    print(f"  buy_shortfall: {settings.shortfall_axis.selected()}"
          + (" (default)" if settings.shortfall_axis.is_default() else f" (default {settings.shortfall_axis.DEFAULT})")
          + " -- a buy cash cannot fully pay for is "
          + (f"cut to the largest whole quantity that fits, if at least "
             f"{_bsf.MIN_FILL_PCT}% of it" if settings.shortfall_axis.selected() == "trim"
             else "refused whole"))

    from settings import survivorship_axis as _sva
    if not _sva.is_default():
        print(f"  survivorship: {_sva.selected()} (point-in-time membership, "
              f"with-survivorship prices; static is the default)")
    for u in unis:
        if getattr(u, "bias_note", None):
            print(f"  BIAS ({u.tag}): {u.bias_note}")
    from settings import capital_axis as _capa
    if not _capa.is_default():
        print(f"  starting capital: Rs {_capa.selected():,} (default Rs {_capa.DEFAULT:,})")
    from settings import impact_axis as _impa
    if not _impa.is_default():
        print(f"  market impact: k {_impa.selected():g} x sqrt(order / prior-20-session "
              f"median volume), on buys and sells (default 0, off)")
    from settings import pcap_axis as _pca
    if not _pca.is_default():
        print(f"  participation cap: {_pca.selected():g} of prior-20-session median volume "
              f"(the profile's own is {_pca._profile_cap():g})")
    from settings import start_axis as _sta
    if not _sta.is_default():
        print(f"  backtest start: {_sta.selected().date()} (default "
              f"{_sta.DEFAULT.date()}); scoring from {_sta.score_floor().date()}")
    from settings import fixed_axis as _fxa
    if not _fxa.is_default():
        print(f"  fixed capital: positions sized from min(base, equity), base Rs "
              f"{_capa.selected():,}; profit above the base is not reinvested (default "
              f"off, compounded)")
    from settings import dd_axis as _dda
    if not _dda.is_default():
        print(f"  {_dda.label()} -- EXPLORATORY, not validated; off is the default")
        print(f"  {_dd_port_note(args)}")
    if plan["pipeline"]:
        print(f"\n  PIPELINE STEPS ({len(plan['pipeline'])}), in backtest_runs.PIPELINE_ORDER order:")
        for label, scr, tag in plan["pipeline"]:
            # The call the step function will receive.
            print(f"    {label:<9} {scr:<28} "
                  f"[{scr + '(' + tag + ')' if tag else scr + '()'}]")
    elif args.steps in ("pipeline", "all"):
        print("\n  PIPELINE STEPS: none selected")

    if plan["arm_runs"]:
        print(f"\n  ARM RUNS ({len(plan['arm_runs'])}):")
        for u, a in plan["arm_runs"]:
            line = f"    {u.tag:<6} {a.name:<4} mode={a.mode:<8} sizing={a.sizing:<7}"
            if show_paths:
                line += f"  -> {show(settings.run_dir(u, a, args.rebal))}/"
            print(line)
    elif args.steps in ("arms", "all"):
        print("\n  ARM RUNS: none selected")

    if plan.get("cadence_dropped"):
        print(f"\n  NOT RUN -- frozen universes cannot take a non-default cadence "
              f"(--rebal {args.rebal}); their engines pin {settings.DEFAULT_REBAL}:")
        for u in plan["cadence_dropped"]:
            print(f"    {u.tag:<6} whole pipeline skipped: running it at "
                  f"{settings.DEFAULT_REBAL} would answer a different question from "
                  f"the one asked, and its published numbers must not move")

    if plan.get("dropped"):
        print(f"\n  NOT RUN ({len(plan['dropped'])}) -- every universe this step serves "
              f"has been removed from the registry:")
        for label, scr, serves in plan["dropped"]:
            print(f"    {label:<9} {scr:<28} names [{','.join(serves)}], which the registry does not define")

    if plan.get("pit_not_run"):
        print(f"\n  NOT RUN IN PIT MODE ({len(plan['pit_not_run'])}) -- the Nautilus port has "
              f"no membership rule; pit cells are outside nt_verify:")
        for label, scr, _t in plan["pit_not_run"]:
            print(f"    {label:<9} {scr}")

    if plan["skipped"]:
        print(f"\n  SKIPPED ({len(plan['skipped'])}) -- combinations a frozen universe cannot supply:")
        for u, a, why in plan["skipped"]:
            print(f"    {u.tag:<6} {a.name:<4} skipped: {why}")

    if show_paths:
        print("\n  OUTPUT LOCATIONS")
        for u, a in plan["arm_runs"]:
            d = show(settings.run_dir(u, a, args.rebal))
            print(f"    {u.tag}/{a.name:<4} {d}/comparison.csv  subperiods.csv  equity.csv  "
                  f"params.json  chart.png")
        # The log is per invocation, not per arm.
        print(f"    log        {show(run_folder(plan, args))}/run.log  "
              f"(written on success; runs/<same name>_FAILED.log on failure)")
        seen = set()
        for u in unis:
            m = show(settings.metrics(u))
            if m not in seen:
                seen.add(m)
                print(f"    {u.tag:<6} existing artefacts stay in {m}/  (unchanged)")
    print("=" * 96)


def _cadence_arg(s):
    """--rebal value: a whole number of trading sessions, at least 1.

    Checked at parse time so --list and --dry-run refuse it too.
    """
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{s!r} is not a whole number of trading sessions "
            f"(default {settings.DEFAULT_REBAL})")
    if n < 1:
        raise argparse.ArgumentTypeError(
            f"{n} -- the cadence must be at least 1 trading session "
            f"(default {settings.DEFAULT_REBAL})")
    return n


def _dd_limit_arg(s):
    """--dd value: the drawdown limit in percent, above 0 and at most 50."""
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a number (percent, e.g. 20)")
    if not (0 < x <= 50):
        raise argparse.ArgumentTypeError(f"{x:g} -- the limit must be above 0 and at most 50 percent")
    return x


def _dd_m_arg(s):
    """--dd-m value: the cushion multiplier, above 0."""
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a number")
    if not x > 0:
        raise argparse.ArgumentTypeError(f"{x:g} -- the multiplier must be above 0")
    return x


def _dd_floor_arg(s):
    """--dd-floor value: the exposure floor in percent, above 0 and at most 100."""
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a number (percent, e.g. 25)")
    if not (0 < x <= 100):
        raise argparse.ArgumentTypeError(f"{x:g} -- the floor must be above 0 and at most 100 percent")
    return x


def _start_arg(s):
    """--start value: a date, YYYY-MM-DD, before the backtest end."""
    import pandas as _pd
    import model
    import settings
    try:
        t = _pd.Timestamp(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a date (YYYY-MM-DD)")
    if t >= settings.BT_END_DATE:
        raise argparse.ArgumentTypeError(f"{t.date()} -- the start must be before the "
                                         f"backtest end, {settings.BT_END_DATE.date()}")
    return t


def _capital_arg(s):
    """--capital value: whole rupees, at least Rs 1,00,000."""
    from settings import capital_axis as _ca
    try:
        x = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a whole number of rupees")
    if x < _ca.MINIMUM:
        raise argparse.ArgumentTypeError(f"{x:,} -- the starting capital must be at least "
                                         f"Rs {_ca.MINIMUM:,}")
    return x


def _impact_arg(s):
    """--impact value: k, zero or positive. 0 is the default and runs no impact model."""
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a number")
    if not x >= 0 or x != x or x == float("inf"):
        raise argparse.ArgumentTypeError(f"{s!r} -- k must be zero or positive")
    return x


def _pcap_arg(s):
    """--cap value: the participation cap, a positive fraction of median volume."""
    try:
        x = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not a number")
    if not x > 0 or x == float("inf"):
        raise argparse.ArgumentTypeError(f"{s!r} -- the cap must be above 0")
    return x


def _dd_setup(ap, args):
    """Validate the drawdown-limit flags together and record the selection.

    Called before the plan is built, so --list and --dry-run show the dd paths and
    refuse what a real run would refuse."""
    from settings import dd_axis as _dda
    if args.dd is None:
        if args.dd_m is not None or args.dd_floor is not None:
            ap.error("--dd-m and --dd-floor need --dd")
        _dda.set_selection(None)
        return
    stop = [a.name for a in resolve_arms(args.arm) if a.stop is not None]
    if stop:
        ap.error(f"--dd cannot run on the stop arm(s) {', '.join(stop)}: they carry their "
                 f"own drawdown stop, and the two rules would act on one book. Choose "
                 f"from {', '.join(ARMS)}.")
    sel = _dda.make(args.dd, args.dd_m, args.dd_floor)
    w = _dda.peak_warning(sel)
    if w:
        print(w)
    _dda.set_selection(sel)


def _dd_port_note(args):
    """The sentence saying a dd cell is outside port verification, or None."""
    from settings import dd_axis as _dda
    from settings import survivorship_axis as _sva
    if _dda.is_default():
        return None
    why = []
    if args.tax == "on":
        why.append("tax on (the port has no tax ledger)")
    if args.profile == "tradeable":
        why.append("profile tradeable (the port has no participation cap)")
    if not _sva.is_default():
        why.append("survivorship pit (the port has no membership rule)")
    if not why:
        return ("drawdown limit: static, research, tax off -- nt_verify --dd can check "
                "these cells against the port")
    return ("DRAWDOWN LIMIT OUTSIDE PORT VERIFICATION: " + "; ".join(why)
            + ". No nt_verify result covers these cells.")


# Hand-run reports, reached through `run.py --report NAME [ARGS]`. Each reads its
# own arguments from sys.argv; ARGS are passed through.
REPORTS = ("readme_tax_tables", "year_by_year", "capital_ladder", "cell_reports",
           "impact_sweep")


def run_report(argv):
    """Run one hand-run report from REPORTS; no pipeline step and no run folder."""
    if not argv or argv[0] not in REPORTS:
        print(f"usage: run.py --report {{{','.join(REPORTS)}}} [ARGS]")
        return 2
    import reports
    name, rest = argv[0], list(argv[1:])
    sys.argv = [f"run.py --report {name}"] + rest
    if name == "cell_reports":
        return reports.cell_reports(rest)
    return getattr(reports, name)()


def main(argv=None):
    _argv = sys.argv[1:] if argv is None else list(argv)
    if _argv[:1] == ["--report"]:
        return run_report(_argv[1:])
    ap = argparse.ArgumentParser(description="Run the pipeline for one universe/arm combination.")
    ap.add_argument("--universe", default="all",
                    help="universe tag, a comma-separated subset (e.g. "
                         "midcap150,nifty100), or "
                         "'all' (default). known: " + ", ".join(REGISTRY))
    ap.add_argument("--arm", default="all",
                    help="arm name, a comma-separated subset (e.g. v1,v3), or "
                         "'all' (default, the core four). known: " + ", ".join(ALL_ARMS))
    ap.add_argument("--steps", default="all", choices=("all", "pipeline", "arms"),
                    help="which kinds of step to run (default all)")
    ap.add_argument("--rebal", type=_cadence_arg, default=None,
                    help="rebalance cadence in trading days; omit for the default 20")
    # Default "off" rather than None so `--tax off` appears in --help and the plan.
    ap.add_argument("--tax", default="off", choices=("on", "off"),
                    help="charge Indian capital-gains tax in-loop (default off). "
                         "tax=on writes four _tax artefacts per universe and "
                         "moves no unsuffixed file.")
    ap.add_argument("--profile", default=None, choices=("research", "tradeable"),
                    help="execution-realism profile; research (default) reproduces "
                         "the published history exactly, tradeable applies the "
                         "participation cap. See costs.py.")
    # Static backfills today's members. pit swaps each selected universe for its
    # point-in-time variant (settings.pit_variant) before the plan is built, because
    # the input table and every path are derived from REGISTRY.
    ap.add_argument("--survivorship", default="static", choices=("static", "pit"),
                    help="universe construction (default static). pit uses the "
                         "supplier's membership files and with-survivorship prices; "
                         "every artefact gets the _pit suffix. See settings.survivorship_axis.")
    ap.add_argument("--dd", type=_dd_limit_arg, default=None, metavar="L",
                    help="drawdown limit in percent (above 0, at most 50); off by default. "
                         "Exposure = max(F, min(1, m*(W-(1-L)*M)/W)). Exploratory, not "
                         "validated. See settings.dd_axis.")
    ap.add_argument("--dd-m", type=_dd_m_arg, default=None, metavar="m",
                    help="cushion multiplier for --dd (above 0; default 1/L, fully "
                         "invested at a peak)")
    ap.add_argument("--dd-floor", type=_dd_floor_arg, default=None, metavar="F",
                    help="exposure floor for --dd in percent (above 0, at most 100; default 25)")
    ap.add_argument("--capital", type=_capital_arg, default=None, metavar="RUPEES",
                    help="starting capital in whole rupees, at least 100000 (default "
                         "1000000). See settings.capital_axis.")
    # --impact and --cap need --profile tradeable; under research they are refused.
    ap.add_argument("--impact", type=_impact_arg, default=None, metavar="K",
                    help="square-root market impact coefficient k, on buys and sells "
                         "(default 0, off; tradeable profile only). See settings.impact_axis.")
    ap.add_argument("--cap", type=_pcap_arg, default=None, metavar="FRACTION",
                    help="participation cap as a fraction of prior-20-session median "
                         "volume (default: the profile's own, 1.0 under tradeable; "
                         "tradeable profile only). See settings.pcap_axis.")
    ap.add_argument("--fixed-capital", action="store_true",
                    help="size every rebalance from min(--capital, equity) and never "
                         "reinvest profit above it (default off, compounded). Refused "
                         "with --dd and the stop arms. See settings.fixed_axis.")
    ap.add_argument("--start", type=_start_arg, default=None, metavar="YYYY-MM-DD",
                    help="backtest start (default 2019-01-01). Scoring starts three "
                         "years earlier. A pit run starts at the later of this and the "
                         "first membership row. See settings.start_axis.")
    ap.add_argument("--buy-shortfall", choices=("trim", "refuse"), default=None,
                    help="a buy cash cannot fully pay for: trim it to the largest whole "
                         "quantity that fits, if at least half the wanted quantity, "
                         "or refuse it (default from "
                         "settings.BUY_SHORTFALL, trim). See portfolio.trim.")
    ap.add_argument("--list", action="store_true", help="resolve and print the plan, run nothing")
    ap.add_argument("--dry-run", action="store_true",
                    help="like --list, and show every output location")
    ap.add_argument("--fresh", action="store_true", help="clear caches first (full rebuild)")
    ap.add_argument("--report", metavar="NAME",
                    help=f"run one hand-run report and nothing else: {', '.join(REPORTS)}; "
                         f"must be the first argument, followed by that report's own arguments")
    args = ap.parse_args(argv)
    if args.report is not None:
        ap.error("--report must be the first argument: run.py --report NAME [ARGS]")
    _dd_setup(ap, args)
    from settings import fixed_axis as _fxa
    if args.fixed_capital:
        _why = _fxa.refusal(dd=args.dd is not None,
                            stop_arms=[a.name for a in resolve_arms(args.arm)
                                       if a.stop is not None])
        if _why:
            ap.error(_why)
    _fxa.set_selection(bool(args.fixed_capital))
    import portfolio as _bsf
    import settings
    settings.shortfall_axis.set_selection(args.buy_shortfall)

    # Every axis is recorded before the plan is built, so --list and --dry-run
    # compose paths from the same selection a real run writes under.
    from settings import cadence as _cad
    import costs
    import settings
    from settings import tax as _tax
    _cad.set_selection(args.rebal)
    settings.profile_axis.set_selection(args.profile)
    _tax.set_selection(args.tax == "on")
    from settings import capital_axis as _capa
    _capa.set_selection(args.capital)
    from settings import impact_axis as _impa
    from settings import pcap_axis as _pca
    _impa.set_selection(args.impact)
    _pca.set_selection(args.cap)
    for _axis in (_impa, _pca):
        try:
            _axis.check_profile()
        except ValueError as e:
            ap.error(str(e))
    # A non-default capital needs a cost model that sees size: under research every
    # capital gives the same return, and under tradeable the run must state the
    # impact coefficient, 0 included.
    _why = _capa.refusal(settings.profile_axis.selected(), args.impact is not None)
    if _why:
        ap.error(_why)

    # Before use_pit: a pit row takes its start from the static row's window.
    from settings import start_axis as _sta
    _sta.set_selection(args.start)

    from settings import survivorship_axis as _sva
    _sva.set_selection(args.survivorship)
    if not _sva.is_default():
        from settings import use_pit, has_pit, pit_refusal
        if args.universe in ("all", None):
            PIT_LEFT_OUT[:] = [(u.tag, pit_refusal(u)) for u in REGISTRY.values()
                               if not has_pit(u)]
            for _t, _why in PIT_LEFT_OUT:
                print(f"  LEFT OUT of --survivorship pit: {_why}")
        else:
            _bad = [u for u in resolve_universes(args.universe) if not has_pit(u)]
            if _bad:
                ap.error(" ".join(pit_refusal(u) for u in _bad))
        use_pit([u.tag for u in resolve_universes(args.universe)])

    plan = build_plan(args)

    if args.list or args.dry_run:
        print_plan(plan, args, show_paths=args.dry_run)
        return 0

    require_price_data(plan)
    return execute(plan, args)


def require_price_data(plan):
    """Raise SystemExit before any step if a selected universe has no price files.

    The price data is not in git. Checked before execute() writes a run folder or
    a cache."""
    missing = [u for u in plan["universes"]
               if not settings.list_dir(u.raw_data_dir or u.data_dir, "*.csv")]
    if missing:
        raise SystemExit(
            "REFUSING TO START -- no price data for "
            + ", ".join(u.tag for u in missing) + ".\n"
            + "".join(f"  {u.tag}: no price files in {u.raw_data_dir or u.data_dir}\n"
                      for u in missing)
            + f"  The price data is not in git. Copy the data folder into {ROOT / 'data'}\n"
              "  from a machine that has it, then run again. Nothing has run.")


def run_folder(plan, args):
    """runs/<timestamp>_<selection>_r<cadence><axes>/ for this invocation; not created.

    The axes come from settings.path_tail, as for the arm directories, with "_" for
    "@" ("_tradeable", "_tax", "_pit", "_dd20" in AXES order, "" at each default).
    run_folder_name already spells the cadence, so the tail is taken at the default
    cadence.
    """
    uni = [u.tag for u in plan["universes"]]
    arm = [a.name for a in plan["arms"]]
    reb = args.rebal if args.rebal is not None else settings.DEFAULT_REBAL
    return ROOT / "runs" / (settings.run_folder_name(uni, arm, reb)
                            + settings.path_tail(None).replace("@", "_"))


def collect_run_folder(plan, args, t_start, dest, thin=None):
    """Copy every artefact this invocation produced into its run folder, and write RUN.txt.

    "Produced" means modified at or after t_start, taken before the first step.
    Copies rather than hard links, because steps rewrite the canonical artefacts in
    place. Called only on success.
    """
    import shutil
    uni = [u.tag for u in plan["universes"]]
    arm = [a.name for a in plan["arms"]]
    reb = args.rebal if args.rebal is not None else settings.DEFAULT_REBAL
    copied, failed = 0, []
    for d in settings.artefact_dirs():
        base = ROOT / d
        if not base.is_dir():
            continue
        for f in settings.list_dir(base, recursive=True):
            if not f.is_file() or f.stat().st_mtime < t_start:
                continue
            # Skip run folders: runs/ is an artefact dir and holds earlier runs.
            if dest in f.parents or any(pp.name.startswith("20") and pp.parent.name == "runs"
                                        for pp in f.parents):
                continue
            # Nor the logs directly in runs/: this run's own .<name>.log.inprogress,
            # which becomes run.log, and any other run's _FAILED.log.
            if d == "runs" and f.parent == base:
                continue
            tgt = dest / d / f.relative_to(base)
            tgt.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(f, tgt)
                copied += 1
            except OSError as e:
                failed.append(f"{f.relative_to(ROOT)}: {e}")
    from settings import tax as _tax
    import time as _time
    # Holdings whose price file ends before the window (reports.run_lines), for
    # run.log and RUN.txt. Usually none.
    import reports as tradability
    stuck = tradability.run_lines(plan["universes"], plan["arms"])
    for line in stuck:
        print(line)
    # Whether the universe can absorb these orders (costs.capacity_lines), for
    # run.log and RUN.txt, read from this run's own artefacts.
    cap_lines = _capacity_lines(plan, t_start)
    for line in cap_lines:
        print(f"  {line}")
    dest.mkdir(parents=True, exist_ok=True)
    # started/finished are epoch seconds; checks.py --since reads them through
    # read_run_record().
    (dest / "RUN.txt").write_text(
        f"started   : {t_start:.3f}\n"
        f"finished  : {_time.time():.3f}\n"
        f"universes : {', '.join(uni)}\n"
        f"arms      : {', '.join(arm)}\n"
        f"cadence   : {reb}\n"
        f"profile   : {settings.profile_axis.selected()}\n"
        f"tax       : {'on' if _tax.selected() else 'off'}\n"
        + _survivorship_section(plan) + _bias_section(plan) + _dd_section() + _capital_section()
        + _impact_pcap_section() + _fixed_section() + _start_section()
        + _buy_shortfall_section()
        + "".join(l + "\n" for l in stuck)
        + "".join(l + "\n" for l in cap_lines) +
        f"steps     : {len(plan['pipeline'])} pipeline, {len(plan['arm_runs'])} arm runs\n"
        f"artefacts : {copied} copied from their canonical locations\n"
        f"log       : run.log\n"
        + _thin_section(thin) +
        f"\nEvery file here is an independent COPY. Later runs do not change it.\n")
    print(f"\n  run folder -> {show(dest)}/   ({copied} artefacts copied, run.log)")
    if failed:
        print(f"  {len(failed)} could not be copied (the run itself succeeded):")
        for m in failed[:5]:
            print(f"    {m}")


def _capacity_lines(plan, t_start):
    """costs.capacity_lines for every arm run, from its COSTS_ and daily_skipped_ files.

    An arm whose COSTS file this run did not write gets a "not measured" line. A
    failure to measure is reported as a line, not raised: the results are complete."""
    import costs
    import backtest_runs as _as
    from market_data import read_table
    out, cache = [], {}
    for u, a in plan["arm_runs"]:
        name = f"{u.tag} {a.name}"
        try:
            tag = _as.artefact_tag(u, a)
            cf = Path(u.metrics_dir) / f"COSTS_{tag}.csv"
            if not cf.exists() or cf.stat().st_mtime < t_start:
                out.append(f"capacity  : {name}: not measured (this run wrote no {cf.name})")
                continue
            sf = Path(u.metrics_dir) / f"daily_skipped_{tag}.csv"
            sk = read_table(sf, parse_dates=["date"]) if sf.exists() else None
            m = costs.capacity_measure(read_table(cf, parse_dates=["date"]), sk, u.raw_data_dir, cache)
            out += costs.capacity_lines(name, m)
        except Exception as e:
            out.append(f"capacity  : {name}: not measured ({type(e).__name__}: {e})")
    return out


def _bias_section(plan):
    """RUN.txt's bias lines: one per selected universe with a Universe.bias_note."""
    return "".join(f"bias      : {u.tag} -- {u.bias_note}\n"
                   for u in plan["universes"] if getattr(u, "bias_note", None))


def _survivorship_section(plan):
    """RUN.txt's survivorship lines: none in a static run; in a pit run the mode,
    the universes left out and each universe's pit record."""
    from settings import survivorship_axis as _sva
    if _sva.is_default():
        return ""
    out = [f"survivorship : {_sva.selected()}"]
    out += [f"left out  : {t} -- {why}" for t, why in PIT_LEFT_OUT]
    for u in plan["universes"]:
        out.append(f"--- {u.tag} point-in-time record ---")
        out += plan["pit_records"][u.tag]["lines"]
    return "\n".join(out) + "\n"


def _dd_section():
    """RUN.txt's drawdown-limit line, none when off. read_run_record parses it."""
    from settings import dd_axis as _dda
    if _dda.is_default():
        return ""
    s = _dda.selected()
    return (f"dd        : limit_pct={s.limit * 100:g} m={s.m:.10g} "
            f"floor_pct={s.floor * 100:g}\n")


def _capital_section():
    """RUN.txt's capital line, none at the default."""
    from settings import capital_axis as _capa
    return "" if _capa.is_default() else f"capital   : {_capa.selected()}\n"


def _impact_pcap_section():
    """RUN.txt's impact and cap lines, none at the defaults."""
    from settings import impact_axis as _impa
    from settings import pcap_axis as _pca
    return (("" if _impa.is_default() else f"impact    : {_impa.selected():g}\n")
            + ("" if _pca.is_default() else f"pcap      : {_pca.selected():g}\n"))


def _fixed_section():
    """RUN.txt's fixed-capital line, none when off."""
    from settings import fixed_axis as _fxa
    return "" if _fxa.is_default() else "fixed     : on\n"


def _start_section():
    """RUN.txt's backtest-start line, none at the default."""
    from settings import start_axis as _sta
    return "" if _sta.is_default() else f"start     : {_sta.selected().date()}\n"


def _buy_shortfall_section():
    """RUN.txt's buy-shortfall line, written for every run. A RUN.txt without it
    is read as a run that refused every short buy."""
    import portfolio as _bsf
    import settings
    return f"buy_shortfall : {settings.shortfall_axis.selected()}\n"


def _thin_section(thin):
    """RUN.txt's report of calendar sessions the data lacks; "" when not computed."""
    if thin is None:
        return ""
    lines = ["", "calendar sessions in the window where fewer than half of the names "
                 "spanning them have a row (reported only):"]
    for t, rows in thin.items():
        lines += [f"  {t:<12} {d.date()}  {n} of {m} names ({n / m:.1%})"
                  for d, n, m in rows] or [f"  {t:<12} none"]
    return "\n".join(lines) + "\n"


class _Tee:
    """Write to the terminal and to the run's log file at once."""

    def __init__(self, stream, fh):
        self._s, self._f = stream, fh

    def write(self, x):
        self._s.write(x)
        self._f.write(x)
        return len(x)

    def flush(self):
        self._s.flush()
        self._f.flush()

    def __getattr__(self, name):
        return getattr(self._s, name)


def read_run_record(folder):
    """What a run folder's RUN.txt says the run selected, or None if it has none.

    Returns a dict: folder, universes and arms (lists), cadence, profile, tax, the
    axis values, pipeline_steps and arm_runs (counts), started and finished (epoch
    seconds). Without started/finished lines, started comes from the folder name's
    timestamp and finished from run.log's mtime.
    """
    import datetime
    folder = Path(folder)
    txt = folder / "RUN.txt"
    if not txt.is_file():
        return None
    kv = {}
    for line in txt.read_text().splitlines():
        if " : " in line:
            k, v = line.split(" : ", 1)
            kv[k.strip()] = v.strip()
    m = re.match(r"(\d+) pipeline, (\d+) arm runs", kv.get("steps", ""))
    if not m or "universes" not in kv:
        return None
    try:
        started = float(kv["started"])
    except (KeyError, ValueError):
        started = datetime.datetime.strptime(
            folder.name.split("_", 1)[0], "%Y%m%dT%H%M%S").timestamp()
    try:
        finished = float(kv["finished"])
    except (KeyError, ValueError):
        log = folder / "run.log"
        finished = (log if log.is_file() else txt).stat().st_mtime
    split = lambda v: [x.strip() for x in v.split(",") if x.strip()]
    return {"folder": folder, "universes": split(kv["universes"]),
            "arms": split(kv.get("arms", "")), "cadence": kv.get("cadence"),
            "profile": kv.get("profile"), "tax": kv.get("tax"),
            # Missing means static.
            "survivorship": kv.get("survivorship", "static"),
            "dd": _parse_dd(kv.get("dd")),
            "capital": int(kv["capital"]) if kv.get("capital") else None,
            "impact": float(kv["impact"]) if kv.get("impact") else None,
            "pcap": float(kv["pcap"]) if kv.get("pcap") else None,
            "fixed": kv.get("fixed") == "on",
            "start": kv.get("start"),
            # Missing means a run that refused short buys and wrote unsuffixed
            # names, so None (the naming default) finds its files.
            "buy_shortfall": kv.get("buy_shortfall"),
            "pipeline_steps": int(m.group(1)), "arm_runs": int(m.group(2)),
            "started": started, "finished": finished}


def _parse_dd(v):
    """RUN.txt's dd line back to a dd_axis.DDLimit, or None."""
    if not v:
        return None
    kv = dict(x.split("=", 1) for x in v.split())
    from settings import dd_axis as _dda
    return _dda.make(float(kv["limit_pct"]), float(kv["m"]), float(kv["floor_pct"]))


def runs_finished_since(since):
    """read_run_record() for every run folder under runs/ that finished at or
    after `since`, oldest first. Failed runs write no run folder."""
    base = ROOT / "runs"
    out = []
    for d in settings.list_dir(base, "20*_r*"):
        rec = read_run_record(d) if d.is_dir() else None
        if rec is not None and rec["finished"] >= since:
            out.append(rec)
    return sorted(out, key=lambda r: (r["started"], r["folder"].name))


RUN_LOCK = ROOT / "runs" / ".run.lock"


def take_run_lock(dest):
    """Take the run lock, or raise SystemExit if another run is active in this folder.

    collect_run_folder copies every artefact modified after the run started and
    cannot tell which run wrote it, and two runs of one cell write the same
    canonical files, so only one run may be active at a time. The lock is an
    flock on runs/.run.lock, released by the OS when the process exits. The file
    holds the active run's details for the message; a leftover file blocks nothing.
    Returns the open file handle, which must stay open.
    """
    import fcntl
    import time as _time
    fh = open(RUN_LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.seek(0)
        who = fh.read().strip() or "(the active run wrote no details)"
        fh.close()
        raise SystemExit(
            "REFUSING TO START -- another run is active in this folder:\n"
            + "".join(f"  {line}\n" for line in who.splitlines())
            + "  Two runs at once would copy each other's files into their run "
              "folders.\n  Wait for it to finish, or run from a separate clone. "
              "Nothing has run.")
    fh.seek(0)
    fh.truncate()
    fh.write(f"run folder : runs/{dest.name}\n"
             f"pid        : {_os.getpid()}\n"
             f"started    : {_time.strftime('%Y-%m-%d %H:%M:%S')}\n"
             f"command    : {' '.join(sys.argv)}\n")
    fh.flush()
    return fh


def execute(plan, args):
    """Run the plan so that a failure cannot be mistaken for a result. Returns 0 or 1.

      1. Every arm-run directory the run will write is emptied at the start and
         holds RUN_IN_PROGRESS.txt until its outputs are written. On failure it
         holds FAILED.txt naming the step, and no chart.
      2. The run folder and its run.log are written only on success. A failed
         run's log is kept as runs/<name>_FAILED.log.
      3. A failure returns 1 and prints one line naming the step, its script and
         its universe, after the traceback.
    """
    import sys as _sys
    import traceback
    state = {"step": "before the first step", "pending": [], "t_start": None}
    dest = run_folder(plan, args)
    (ROOT / "runs").mkdir(exist_ok=True)
    # Held until the process exits; kept in a local so the handle stays open.
    lock = take_run_lock(dest)  # noqa: F841
    log_tmp = ROOT / "runs" / f".{dest.name}.log.inprogress"
    fh = open(log_tmp, "w")
    out, err = _sys.stdout, _sys.stderr
    _sys.stdout, _sys.stderr = _Tee(out, fh), _Tee(err, fh)
    try:
        try:
            _execute(plan, args, state)
        except (Exception, SystemExit) as e:
            if isinstance(e, SystemExit) and e.code in (0, None):
                raise
            traceback.print_exc()
            msg = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            for d in state["pending"]:
                (d / "RUN_IN_PROGRESS.txt").unlink(missing_ok=True)
                # naming: axis-free -- d is settings.run_dir(u, arm, rebal), which carries every axis
                (d / "FAILED.txt").write_text(
                    f"This run FAILED at {state['step']}.\n{msg}\n"
                    f"No output of this run is in this directory.\n"
                    f"Log: runs/{dest.name}_FAILED.log\n")
            print("\n" + "X" * 90)
            print(f" RUN FAILED at {state['step']}")
            print(f"   {msg}")
            print(f"   No run folder was written. Log: runs/{dest.name}_FAILED.log")
            print("X" * 90, flush=True)
            fh.close()
            log_tmp.rename(ROOT / "runs" / f"{dest.name}_FAILED.log")
            return 1
        collect_run_folder(plan, args, state["t_start"], dest, state.get("thin"))
    finally:
        _sys.stdout, _sys.stderr = out, err
        if not fh.closed:
            fh.close()
    log_tmp.rename(dest / "run.log")
    # Only on success. Neither call raises or changes the exit code.
    refresh_dashboard(dest / "run.log")
    readme_table_check()
    return 0


DASHBOARD_TIMEOUT_S = 120
DASHBOARD_ERROR_LINES = 40


def _last_line(text):
    lines = [x for x in (text or "").strip().splitlines() if x.strip()]
    return lines[-1].strip() if lines else "no output"


def _append_to_log(log_path, lines):
    """Append lines to a finished run's run.log. Prints a warning if it cannot."""
    if log_path is None:
        return
    try:
        with open(log_path, "a") as fh:
            fh.write("".join(x + "\n" for x in lines))
    except OSError as e:
        print(f"  WARNING: could not append the dashboard result to {log_path}: {e}",
              flush=True)


def refresh_dashboard(log_path=None):
    """Re-export dashboard/dashboard_data.json and rebuild dashboard/dashboard.html.

    Runs `dashboard.py export` then `dashboard.py build` as subprocesses, within
    DASHBOARD_TIMEOUT_S together, writing temporary files that replace the live
    ones only when both succeed; otherwise the previous dashboard stays. The page
    is replaced before the data file. Export warnings about
    dashboard/PUBLISHED_RUNS.txt are passed on. The result is appended to log_path:
    one line on success, or the reason and the last DASHBOARD_ERROR_LINES lines of
    the failing step's output.
    """
    import subprocess
    import time as _time
    d = ROOT / "dashboard"
    tmp_json, tmp_html = d / ".dashboard_data.json.tmp", d / ".dashboard.html.tmp"
    t0 = _time.time()
    detail = []
    try:
        for cmd in ([sys.executable, str(ROOT / "dashboard.py"), "export", "--out", str(tmp_json)],
                    [sys.executable, str(ROOT / "dashboard.py"), "build",
                     "--data", str(tmp_json), "--out", str(tmp_html)]):
            left = DASHBOARD_TIMEOUT_S - (_time.time() - t0)
            if left <= 0:
                raise subprocess.TimeoutExpired(cmd, DASHBOARD_TIMEOUT_S)
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=left)
            if p.returncode != 0:
                detail = (p.stderr or p.stdout or "").rstrip().splitlines()[-DASHBOARD_ERROR_LINES:]
                raise RuntimeError(f"dashboard.py {cmd[2]} exited {p.returncode}: "
                                   f"{_last_line(p.stderr or p.stdout)}")
            if cmd[2] == "export":
                export_out = p.stdout
        _os.replace(tmp_html, d / "dashboard.html")
        _os.replace(tmp_json, d / "dashboard_data.json")
        # The export's read-only staleness check of dashboard/PUBLISHED_RUNS.txt.
        stale = [x for x in export_out.splitlines()
                 if x.startswith("WARNING: PUBLISHED_RUNS.txt needs updating")]
    except subprocess.TimeoutExpired:
        why = f"timed out after {DASHBOARD_TIMEOUT_S} s"
    except Exception as e:
        why = f"{type(e).__name__}: {_last_line(str(e))}"
    else:
        why = None
    finally:
        for f in (tmp_json, tmp_html):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
    if why is not None:
        line = f"WARNING: dashboard not refreshed: {why}; the previous dashboard is unchanged."
        print(f"  {line}" + (f" Details in {log_path}." if log_path else ""), flush=True)
        _append_to_log(log_path, ["", line] + [f"    {x}" for x in detail])
        return
    line = f"dashboard refreshed in {_time.time() - t0:.1f} s -> dashboard/dashboard.html"
    print(f"  {line}", flush=True)
    _append_to_log(log_path, ["", line] + stale)
    for x in stale:
        print(f"  {x}", flush=True)


def readme_table_check():
    """Compare README.md's tax-on tables with `run.py --report readme_tax_tables --print`.

    Prints one warning line naming the tables that differ, nothing when they
    agree. Writes no file."""
    import subprocess
    begin = "<!-- tax-on tables: written by run.py --report readme_tax_tables; do not edit by hand -->"
    end = "<!-- end of tax-on tables -->"

    def tables(block):
        """{table heading: its lines}; the lines before the first table under "preamble"."""
        out, name = {"preamble": []}, "preamble"
        for line in block.splitlines():
            if re.match(r"^\*\*(static|pit), (research|tradeable) profile\*\*$", line):
                name = line.strip("*")
                out[name] = []
            else:
                out[name].append(line.rstrip())
        return out

    try:
        p = subprocess.run([sys.executable, str(ROOT / "run.py"), "--report", "readme_tax_tables",
                            "--print"],
                           cwd=ROOT, capture_output=True, text=True, timeout=DASHBOARD_TIMEOUT_S,
                           env={**_os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        if p.returncode != 0:
            raise RuntimeError(f"exited {p.returncode}: {_last_line(p.stderr or p.stdout)}")
        s = (ROOT / "README.md").read_text()
        if begin not in s or end not in s:
            raise RuntimeError("README.md has no tax-on table markers")
        have = tables(s[s.index(begin):s.index(end) + len(end)])
        want = tables(p.stdout.strip("\n"))
    except Exception as e:
        print(f"  WARNING: README tax-on table check not run: {type(e).__name__}: "
              f"{_last_line(str(e))}", flush=True)
        return
    bad = [n for n in dict.fromkeys(list(want) + list(have)) if want.get(n) != have.get(n)]
    if bad:
        print(f"  WARNING: README tax-on tables differ from run.py --report readme_tax_tables --print: "
              f"{'; '.join(bad)}", flush=True)


def _pit_setup(plan):
    """Pit runs only: check the pit inputs against data/RAW_DATA_SHA256_PIT.txt,
    load every selected universe's membership, and print its record.

    The record (verdict, residual survivorship, look-ahead note) also goes into
    RUN.txt (_survivorship_section) and every params JSON (backtest_runs), so no
    pit figure travels without it.
    """
    from settings import survivorship_axis as _sva
    if _sva.is_default():
        return
    import checks
    rc = checks.check_pit([u.tag for u in plan["universes"]])
    if rc != 0:
        raise SystemExit("pit inputs do not match data/RAW_DATA_SHA256_PIT.txt; "
                         "see the lines above")
    import market_data
    import market_data
    plan["pit_records"] = {}
    print("\n" + "!" * 90)
    print(" SURVIVORSHIP pit -- point-in-time membership, with-survivorship prices")
    for u in plan["universes"]:
        m = market_data.load(u.membership_file, index_name=u.tag, price_dir=u.raw_data_dir,
                     allow_invalid=True)
        # Current members are the file's last row.
        rec = market_data.pit_record(m, u.raw_data_dir, m.lists[-1],
                             u.date_range[0], u.date_range[1])
        rec["window_start"] = str(u.date_range[0].date())
        market_data.PIT_MEMBERSHIPS[u.tag] = m
        market_data.PIT_RECORDS[u.tag] = rec
        lines = [f"window start        : {rec['window_start']}"] + market_data.pit_record_lines(rec)
        plan["pit_records"][u.tag] = {"record": rec, "lines": lines}
        print(f" --- {u.tag} ---")
        for line in lines:
            print("   " + line)
    print("!" * 90, flush=True)


def _execute(plan, args, state):
    """Run the plan in one process; `state` records the current step for execute()."""
    import importlib
    import time

    mod = plan.get("_run_all")
    if mod is None:
        _, mod, _ = pipeline_steps(plan["universes"])

    preflight(args, plan)

    import settings
    # Record the selection, not just what is registered: multi-universe outputs
    # must show only the selected universes. Set once, before any step runs.
    settings.universe_axis.set_selection([u.tag for u in plan["universes"]])
    # run_v34 is reached through a pipeline step selected by universe, so it reads
    # the arm selection rather than taking it as an argument.
    import portfolio as _arms
    _arms.set_selection([a.name for a in plan["arms"]])
    # Cadence, profile, tax and the other axes were recorded in main().
    from settings import cadence as _cad  # noqa: F401
    import costs
    import settings
    from settings import tax as _tax  # noqa: F401
    # In a pit run, load each universe's membership and print its record first.
    _pit_setup(plan)
    # Announce a drawdown limit and the cells the port cannot check.
    from settings import dd_axis as _dda
    if not _dda.is_default():
        print("\n" + "!" * 90)
        print(f" DRAWDOWN LIMIT: {_dda.label()} -- EXPLORATORY: no result with this axis "
              f"on has been validated")
        print(f" {_dd_port_note(args)}")
        print("!" * 90, flush=True)
    # A run under a non-default profile exits 0 like a checked run, so its gate
    # status (costs.gate_status) is printed at the start and again at the end, and
    # written into v34_params{SFX}.json.
    _gs = costs.gate_status()
    if _gs:
        print("\n" + "!" * 90)
        print(f" PROFILE '{settings.profile_axis.selected()}' -- {_gs}")
        print("!" * 90, flush=True)

    # Steps run in process and some resolve paths relative to the working
    # directory, so work from ROOT whatever directory the shell is in.
    _os.chdir(ROOT)


    # --fresh deletes the selected universes' panels and nothing else. Without it,
    # build_scores decides from each panel's content key whether it is current.
    if args.fresh:
        import model
        import settings
        for u in plan["universes"]:
            gone = [f for c in (u.score_cache, u.raw_cache)
                    for f in (c, model.cache_source_file(c)) if f.exists()]
            for f in gone:
                f.unlink()
            print(f"--fresh: {u.tag}: deleted {len(gone)} panel file(s) under "
                  f"{show(u.score_cache.parent)}/; they are rebuilt below")

    # Empty and mark every arm-run directory this run will write (see execute()).
    for u, a in plan["arm_runs"]:
        d = settings.run_dir(u, a, args.rebal)
        d.mkdir(parents=True, exist_ok=True)
        for f in settings.list_dir(d):
            if f.is_file():
                f.unlink()
        # naming: axis-free -- d is settings.run_dir(u, arm, rebal), which carries every axis
        (d / "RUN_IN_PROGRESS.txt").write_text(
            "A run writing this directory started and has not finished.\n")
        state["pending"].append(d)

    # State once per run which universe construction produced the numbers below.
    import market_data
    print(f"SURVIVORSHIP: {market_data.describe_state()}\n")
    # The bias label of every selected universe that has one, in the log and RUN.txt.
    for u in plan["universes"]:
        if getattr(u, "bias_note", None):
            print(f"BIAS ({u.tag}): {u.bias_note}\n")

    # Calendar sessions the data lacks, reported only: sessions in the window where
    # fewer than half of the names spanning them have a row. Also written to RUN.txt.
    import market_data
    state["thin"] = {u.tag: market_data.thin_sessions(u.prepare_data_dir())
                     for u in plan["universes"]}
    print(f"CALENDAR COVERAGE: sessions in the window where fewer than "
          f"{market_data.THIN_SESSION_SHARE:.0%} of the names spanning them have a row")
    for t, rows in state["thin"].items():
        for d, n, m in rows:
            print(f"    {t:<12} {d.date()}  {n} of {m} names ({n / m:.1%})")
        if not rows:
            print(f"    {t:<12} none")
    print()

    t_start = time.time()
    state["t_start"] = t_start
    for label, scr, tag in plan["pipeline"]:
        state["step"] = f"{label} {scr}" + (f" [{tag}]" if tag else "")
        # Inputs are checked against this row's universe, not the whole selection,
        # so a per-universe step never demands another universe's files.
        mod["check_inputs"](label, scr, tag)
        print("\n" + "=" * 90); print(f">>> {label}  {scr}"); print("=" * 90, flush=True)
        t0 = time.time()
        # Steps run in process; pinned() restores any watched global a step reassigns.
        with pinned(
                report=lambda ch: print(f"    [restored leaked globals: "
                                        f"{', '.join(f'{m}.{a}' for m, a, _, _ in ch)}]"),
                on_uncovered=lambda ms: print(f"    [note: {', '.join(ms)} imported "
                                              f"inside the step; not covered by the guard]")):
            # The single dispatch site: one branch on arity.
            _step = mod["step_function"](scr)
            # Pit runs: this universe's membership; None otherwise and for whole-run
            # steps (make_daily_log sets it per universe itself).
            import market_data
            market_data.MEMBERSHIP = market_data.membership_for(REGISTRY[tag]) if tag else None
            _step(REGISTRY[tag]) if tag else _step()
        print(f"    [{label} done in {(time.time()-t0)/60:.1f} min]")

    # Any (universe, arm) pair arm_steps() could not run is reported in the run log,
    # not only by --list. arm_steps() currently skips none.
    if plan["skipped"]:
        print("\n" + "=" * 90)
        print(f"NOT RUN ({len(plan['skipped'])}) -- combinations a frozen universe "
              f"cannot supply:")
        for u, a, why in plan["skipped"]:
            print(f"    {u.tag:<6} {a.name:<4} {why}")
        print("=" * 90, flush=True)

    for u, a in plan["arm_runs"]:
        print("\n" + "=" * 90)
        print(f">>> ARM {u.tag} / {a.name}   mode={a.mode} sizing={a.sizing}"
              + (f" rebal={args.rebal}" if args.rebal else ""))
        print("=" * 90, flush=True)
        t0 = time.time()
        import backtest_runs as v34_common
        state["step"] = f"ARM {u.tag}/{a.name}"
        with pinned():
            import market_data
            market_data.MEMBERSHIP = market_data.membership_for(u)
            comp, out = v34_common.run_arm(u, a, rebal=args.rebal)
        (out / "RUN_IN_PROGRESS.txt").unlink(missing_ok=True)
        state["pending"] = [d for d in state["pending"] if d != out]
        print(comp.to_string(index=False))
        print(f"    -> {show(out)}/   [{(time.time()-t0)/60:.1f} min]")


    print("\n" + "=" * 90)
    print(f"DONE in {(time.time()-t_start)/60:.1f} min   "
          f"({len(plan['pipeline'])} pipeline steps, {len(plan['arm_runs'])} arm runs)")
    print("=" * 90)
    # The gate status again at the end, where a reader stops.
    _gs2 = costs.gate_status()
    if _gs2:
        print("!" * 90)
        print(f" PROFILE '{settings.profile_axis.selected()}' -- {_gs2}")
        # What the cap did, counted from the artefacts this run wrote; only known
        # at the end.
        for _line in costs.cap_report(
                [(u.tag, a.name) for u, a in plan["arm_runs"]]):
            print(_line)
        print("!" * 90, flush=True)
    # The cost summary of every arm, last, so the log ends with charges, slippage
    # and tax. Written and reconciled by the audit step; printed only if this run
    # wrote it.
    import backtest_runs as _as
    for u, a in plan["arm_runs"]:
        f = Path(u.metrics_dir) / f"COST_SUMMARY_{_as.artefact_tag(u, a)}.txt"
        if f.exists() and f.stat().st_mtime >= t_start:
            print()
            print(f.read_text(), end="", flush=True)
        else:
            print(f"\n  no cost summary for {u.tag}/{a.name}: its audit step did not run in this "
                  f"invocation", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
