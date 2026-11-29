"""
model.py -- the purged training set, the LightGBM fit per seed, monthly
walk-forward scoring, the score build step and every cache key.

Sections, in order:
  1. training set with purge and embargo, the fit, score_monthly
  2. the score build step (SEEDS, run): raw panel and score panel per universe
  3. score-cache keys and staleness (panel_code_key, pit_membership_key,
     cache_staleness, require_cache, data_fingerprint)
  4. fit-cache and source-data keys (seed_cache_key, source_key)

The panel itself is built in market_data.py.
"""
import hashlib
import os
import sys
import time
import warnings
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from joblib import Parallel, delayed

import settings
from settings import PROJECT_ROOT, list_dir
from market_data import (FEATS_V2, SCORE_INPUT_COLS, build_panel, read_table,
                         write_panel)


# ======================================================================================
# Purged training set, model fit and monthly scoring.
# ======================================================================================

# Label horizon in trading sessions: fwd_ret is the close this many of the
# symbol's own rows ahead.
HORIZON = 20


PARALLEL_SEEDS = True   # False fits the seeds one after another (same output, slower)


def _fit_seed(sd, Xtr, ytr, Xte, n_jobs=1):
    """Train one seed and predict. Top-level so joblib/loky can pickle it."""
    import warnings as _w
    # numpy arrays avoid per-process DataFrame copies, so sklearn warns about
    # missing feature names. Column order is fixed by FEATS_V2; the warning is cosmetic.
    _w.filterwarnings("ignore", message=".*does not have valid feature names.*")
    m = lgb.LGBMRegressor(n_estimators=400, learning_rate=0.03, max_depth=6,
                          num_leaves=48, subsample=0.8, colsample_bytree=0.8,
                          min_child_samples=100, random_state=sd, verbose=-1,
                          n_jobs=n_jobs)
    m.fit(Xtr, ytr)
    return m.predict(Xte)


# Embargo for the trading-row purge, in trading rows. See training_set.
PURGE_EMBARGO = 2


def score_floor():
    from settings import start_axis
    return start_axis.score_floor()


def training_set(p, cal, i_first, horizon=HORIZON, embargo=PURGE_EMBARGO):
    """Training rows and targets for the period whose first session is cal[i_first].

    Returns (index of training rows in `p`, their y_rank as an array), or None
    when i_first is too early for any row to qualify. `p` is a panel from
    build_panel (date, scorable, fwd_ret, label_end); `cal` is the sorted array of
    its dates. A row qualifies when, in trading sessions on the panel's calendar:

        date      <= cal[i_first - horizon - embargo]    the cut
        label_end <= cal[i_first - embargo]              the purge limit
        scorable, and fwd_ret present

    The label is the close `horizon` of the symbol's own rows ahead, so for a
    symbol with missing sessions it ends more than `horizon` sessions after the
    row; the label_end test keeps such labels out of the scored month. y_rank is
    the percentile rank of fwd_ret among the qualifying rows of the same date, so
    no target is shaped by a label that had not ended by the limit. The second
    embargo session clears the close at i_first - 1, the base price of the
    period's first return (the strategy signals at a close and fills at the next
    open).
    """
    j = i_first - horizon - embargo
    if j < 0:
        return None
    cut = pd.Timestamp(cal[j])
    limit = pd.Timestamp(cal[i_first - embargo])
    ok = ((p["date"] <= cut) & p["scorable"] & p["fwd_ret"].notna()
          & (p["label_end"] <= limit))
    y = p.loc[ok].groupby("date")["fwd_ret"].rank(pct=True)
    return y.index, y.to_numpy()


def score_monthly(raw, seeds, purge_mode="trading", through=None):
    """Monthly expanding-window scoring with a purged training set (training_set).

    purge_mode must be "trading"; anything else raises ValueError rather than
    scoring another way. `through`, a date or None: score only the months whose
    first session is on or before it. None scores every month, as every pipeline
    run does; checks.py lookahead_proof passes a cut date. A month's model and
    scores do not depend on later months.
    """
    if purge_mode != "trading":
        raise ValueError(f"purge_mode must be 'trading', got {purge_mode!r}; the "
                         f"trading-day purge is the only rule")
    p = raw.sort_values(["date", "symbol"]).reset_index(drop=True).copy()
    p["score"] = np.nan
    p["ym"] = p["date"].dt.to_period("M")
    _cal = np.array(sorted(p["date"].unique()))
    _pos = {d: i for i, d in enumerate(_cal)}
    # One progress line per month, so a long run can be told from a hung one. The
    # month is the sequential unit; its seeds are fitted in parallel.
    import time as _time
    _sel = p["date"] >= score_floor()
    if through is not None:
        _firsts = p.groupby("ym")["date"].transform("min")
        _sel &= _firsts <= pd.Timestamp(through)
    _months = sorted(p.loc[_sel, "ym"].unique())
    _t0 = _time.time()
    for _k, ym in enumerate(_months, start=1):
        _first = p.loc[p.ym == ym, "date"].min()
        _ts = training_set(p, _cal, _pos[np.datetime64(_first)])
        if _ts is None:
            continue
        _tri, ytr = _ts
        # Only scorable rows are predicted. Price-only rows have NaN features and
        # keep score = NaN, so sc.loc[dt].dropna() leaves them out of the ranking
        # while their price still counts for valuation, momentum and buy&hold.
        te = (p["ym"] == ym) & p["scorable"]
        if len(ytr) < 5000 or te.sum() == 0:
            continue
        Xtr = p.loc[_tri, FEATS_V2].to_numpy()
        Xte = p.loc[te, FEATS_V2].to_numpy()
        if PARALLEL_SEEDS and len(seeds) > 1:
            # One process per seed, each single-threaded: about 4x faster than
            # ten sequential fits with n_jobs=10, with identical scores. LightGBM
            # has little to parallelise inside a tree at 17 features and 48 leaves.
            pr = Parallel(n_jobs=min(len(seeds), os.cpu_count() or 1),
                          backend="loky")(delayed(_fit_seed)(sd, Xtr, ytr, Xte)
                                          for sd in seeds)
        else:
            pr = [_fit_seed(sd, Xtr, ytr, Xte, n_jobs=-1) for sd in seeds]
        p.loc[te, "score"] = np.mean(pr, axis=0)
        _el = (_time.time() - _t0) / 60
        print(f"      month {_k}/{len(_months)} {ym}: {len(seeds)} seeds fitted, "
              f"{_el:.1f} min elapsed, ~{_el / _k * (len(_months) - _k):.1f} min left",
              flush=True)
    return p.drop(columns=["ym"])


# ======================================================================================
# The score build step.
# ======================================================================================
# run(u) builds the raw panel and the monthly score panel for a universe.
# purge_mode comes from the universe and must be "trading". The ten seeds are one
# constant: the same ensemble everywhere keeps universes comparable.
# ======================================================================================


warnings.filterwarnings("ignore")





# The production ensemble, shared by every universe.
SEEDS = [7, 42, 99, 1, 2, 3, 11, 22, 33, 101]


def run(u):
    """Build the raw panel and the monthly score panel for one universe.

    Skips the build when both panels are current (cache_staleness): their
    sidecars carry the current code key and the current source key of the
    constituent farm (every CSV name and the sha256 of its bytes). Otherwise it
    prints the reason, which names the CSVs that changed, and rebuilds both.
    --fresh deletes the selected universes' panels first, so this builds.
    """
    stale = [(what, cache_staleness(path, u))
             for what, path in (("score panel", u.score_cache),
                                ("raw panel", u.raw_cache))]
    stale = [(w, why) for w, why in stale if why is not None]
    if not stale:
        print(f"    score panel current, skipping build ({u.score_cache})", flush=True)
        return
    for what, why in stale:
        print(f"    REBUILDING {u.tag}: {what} {why}", flush=True)

    data_dir = u.prepare_data_dir()
    want = u.symbols()
    # The key is taken before the build, from the files build_panel is about to
    # read, and written beside both panels after it.
    key = source_key_for(u)
    u.score_cache.parent.mkdir(parents=True, exist_ok=True)

    if want is None:
        print("[1/2] Building raw panel...", flush=True)
    else:
        print(f"[1/2] Building raw panel for {len(want)} {u.label} stocks...", flush=True)
    t0 = time.time()
    raw = build_panel(HORIZON, data_dir=data_dir)

    if u.index_name is not None:
        # The index must not be a tradable name, or it would be averaged into its
        # own constituent basket. build_panel globs data_dir, a constituents
        # directory with no index file; the assert checks it.
        got = set(raw["symbol"].unique())
        assert u.index_name not in got, "the index entered the panel as a tradable symbol"
        missing = set(want) - got
        print(f"    symbols in panel: {len(got)} of {len(want)}"
              + (f" | dropped for insufficient history: {sorted(missing)}" if missing else ""))
    else:
        got = set(raw["symbol"].unique())

    raw = raw[SCORE_INPUT_COLS]
    write_panel(raw, u.raw_cache)
    write_cache_source(u.raw_cache, u, key)
    print(f"    done {(time.time()-t0)/60:.1f} min, {len(raw):,} rows", flush=True)

    print("[2/2] Monthly scoring, 10-seed ensemble (slow)...", flush=True)
    t0 = time.time()
    scored = score_monthly(raw, SEEDS, purge_mode=u.purge_mode)
    write_panel(scored[["date", "symbol", "open", "close", "score", "year"]],
                       u.score_cache)
    write_cache_source(u.score_cache, u, key)
    print(f"    done {(time.time()-t0)/60:.1f} min", flush=True)
    if want is None:
        print(f"DONE -- {u.score_cache} ready")
    else:
        print(f"DONE -- {u.score_cache} ready ({len(got)} stocks)")


# ======================================================================================
# Score-cache keys and staleness.
# ======================================================================================

# ---------------------------------------------------------------------------
# Cache resolution, in one place, so a stale or missing cache fails loudly.
# ---------------------------------------------------------------------------
# A panel's sidecar records the code key and source_key() over the constituent
# farm (every name and the sha256 of its bytes). The directory is recorded but not
# compared, so a copied tree reuses its cache. On a miss the builder rebuilds; a
# reader raises CacheSourceError with the reason and the rebuild command. There is
# no flag to accept a stale panel.
SOURCE_SIDECAR_SUFFIX = ".source"


class CacheSourceError(RuntimeError):
    """A cache could not be shown to have been built on the current source."""


def cache_source_file(cache_path):
    """The sidecar recording the source key `cache_path` was built from."""
    p = Path(cache_path)
    return p.with_name(p.name + SOURCE_SIDECAR_SUFFIX)


def source_key_for(u):
    """model.source_key over u's constituent farm, built if needed."""
    if u.raw_data_dir is None:
        raise CacheSourceError(
            f"{u.tag}: a universe with no raw_data_dir has no panel to key.")
    return source_key(list_dir(u.prepare_data_dir(), "*.csv"))


def _code_tokens(src, keep_docstrings=False):
    """The token stream of Python source, without comments, blank lines and docstrings.

    A statement that is only a string is dropped unless keep_docstrings is set.
    Everything else (names, operators, literals, error strings, indentation) is
    kept, token by token. pit_membership_key calls it with keep_docstrings=True so
    the existing pit keys stay valid.
    """
    import io
    import textwrap
    import tokenize
    out, line = [], []
    for t in tokenize.generate_tokens(io.StringIO(textwrap.dedent(src)).readline):
        if t.type in (tokenize.COMMENT, tokenize.NL):
            continue
        line.append(t)
        if t.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
            body = [x for x in line if x.type not in (tokenize.INDENT, tokenize.DEDENT,
                                                       tokenize.NEWLINE, tokenize.ENDMARKER)]
            if (not keep_docstrings and body
                    and all(x.type == tokenize.STRING for x in body)):
                line = [x for x in line if x.type in (tokenize.INDENT, tokenize.DEDENT,
                                                       tokenize.ENDMARKER)]
            out += line
            line = []
    out += line
    return "\x00".join(f"{t.type}:{t.string}" for t in out)


def _data_lines(path):
    """A data file's bytes with its `#` comment lines removed.

    market_data._load_calendar reads the calendar with comment="#", so a header
    comment is invisible to the code and must be invisible to the key.
    """
    return b"".join(l for l in Path(path).read_bytes().splitlines(keepends=True)
                    if not l.lstrip().startswith(b"#"))


def panel_code_key():
    """sha256 over everything besides the source CSVs that determines a panel.

    Hashes the code only of the functions that build and score the panel, the
    feature functions and the variance helpers: token streams without comments,
    blank lines and docstrings (_code_tokens), so names, operators, literals and
    error strings count. Also hashes the trading calendar without its `#` header
    lines (_data_lines) and these constants: SEEDS, HORIZON, PURGE_EMBARGO, the
    scoring floor (start_axis.score_floor), FEATS_V2, EXTREME_RET_HI,
    EXTREME_RET_LO and the LightGBM version. Nothing else, so an edit to the
    backtest code does not force a rebuild.
    """
    import hashlib
    import inspect
    import lightgbm
    import market_data as md
    h = hashlib.sha256()
    for fn in (md.canonical_price, md._load_calendar, md._check_calendar,
               md.build_panel, _fit_seed, training_set, score_monthly,
               md.add_stock_features, md.add_market_relative_features,
               md.cross_sectional_normalize):
        h.update(_code_tokens(inspect.getsource(fn)).encode())
    # The variance helpers, in file order.
    for fn in (md._rolling_var_1d, md.rolling_var, md.rolling_std, md.group_mean_std):
        h.update(_code_tokens(inspect.getsource(fn)).encode())
    h.update(_data_lines(md.TRADING_CALENDAR))
    h.update(repr((list(SEEDS), HORIZON, PURGE_EMBARGO, str(score_floor().date()),
                   list(md.FEATS_V2), md.EXTREME_RET_HI, md.EXTREME_RET_LO,
                   lightgbm.__version__)).encode())
    return "sha256:" + h.hexdigest()


# A draw is a rebuild of u's panel from a perturbed copy of u's farm, so it is
# fully determined by the code that builds panels (panel_code_key) and the
# unperturbed farm's bytes (source_key_for), plus the draw's own sigma and seed,
# which the record already carries. Every draw file and runs-CSV row stores both; a
# harness reuses a record only when both equal the current values, and reports and
# re-runs any record that does not.
RUN_KEY_FIELDS = ("panel_code", "source_digest")


def write_cache_source(cache_path, u, key):
    """Record `key` beside a cache. Called by whoever writes the cache.

    The caller takes the key before the build, so the sidecar describes the
    files that were read, not whatever is on disk after.
    """
    import json
    rel = root_relative(u.raw_data_dir)
    rec = {"universe": u.tag, "raw_data_dir": rel, "digest": key["digest"],
           "code": panel_code_key(),
           "n_files": key["n_files"], "files": key["files"]}
    if getattr(u, "is_pit", False):
        rec["membership"] = pit_membership_key(u)
    # naming: axis-free -- the sidecar's name is its cache's name plus a fixed
    # suffix, so it carries whatever axes that cache carries and adds none of
    # its own; there is no arm, cadence, profile or tax choice expressed here.
    cache_source_file(cache_path).write_text(json.dumps(rec, indent=1) + "\n")


def pit_membership_key(u):
    """What else a pit panel depends on: the membership file's bytes, RENAMES, and
    the code of market_data.apply_to_panel and member_mask, hashed by _code_tokens
    with keep_docstrings=True so the existing pit keys stay valid. Static panels
    carry no such field."""
    import hashlib
    import inspect
    import market_data as md
    h = hashlib.sha256(Path(u.membership_file).read_bytes())
    h.update(_code_tokens(inspect.getsource(md.apply_to_panel), keep_docstrings=True).encode())
    h.update(_code_tokens(inspect.getsource(md.member_mask), keep_docstrings=True).encode())
    h.update(repr(sorted(md.RENAMES.items())).encode())
    return "sha256:" + h.hexdigest()


def _cache_owner(path):
    """The registered universe whose cache `path` is, or None.

    REGISTRY is imported lazily: this module imports settings at import time,
    and settings builds REGISTRY at the end of its own import.
    """
    from settings import REGISTRY
    p = Path(path).resolve()
    for u in REGISTRY.values():
        for cand in (u.score_cache, u.raw_cache):
            if Path(cand).resolve() == p:
                return u
    return None


def cache_staleness(cache_path, u):
    """None if `cache_path` was built from u's current source, else the reason."""
    import json
    cache_path = Path(cache_path)
    if not cache_path.exists():
        return f"no panel at {cache_path}"
    side = cache_source_file(cache_path)
    if not side.exists():
        return f"no source sidecar ({side.name}), so what it was built from is unknown"
    try:
        rec = json.loads(side.read_text())
    except ValueError:
        return (f"{side.name} is not JSON (it holds a directory path "
                f"only), which cannot show whether a CSV was added or removed")
    code = panel_code_key()
    if rec.get("code") != code:
        return ("the code that builds panels changed since this one was built "
                "(model.panel_code_key)" if rec.get("code") else
                "it records no code key (model.panel_code_key)")
    if getattr(u, "is_pit", False) and rec.get("membership") != pit_membership_key(u):
        return ("the membership file or the code that applies it changed since this "
                "pit panel was built (model.pit_membership_key)")
    cur = source_key_for(u)
    if rec.get("digest") == cur["digest"]:
        return None
    diff = key_difference(rec.get("files", {}), cur["files"])
    return (f"source changed since the panel was built ({rec.get('n_files')} -> "
            f"{cur['n_files']} files): {diff or 'digest differs'}")


def _verified(cache_path, what):
    """Return `cache_path` only if it was built from its universe's current source."""
    u = _cache_owner(cache_path)
    if u is None:
        raise CacheSourceError(
            f"{what}: {cache_path}\n"
            f"  This path is not the score or raw cache of any registered\n"
            f"  universe, so which source it was built from cannot be\n"
            f"  established. A panel of unknown provenance is not usable as\n"
            f"  evidence. Add the row that owns it, or delete the file.")
    why = cache_staleness(cache_path, u)
    if why is not None:
        raise CacheSourceError(
            f"{what}: {cache_path}\n"
            f"  STALE PANEL -- refusing to return it: {why}.\n"
            f"  Every number computed from it would describe other data. Rebuild:\n"
            f"      ./venv/bin/python run.py --universe {u.tag} --steps pipeline")
    return cache_path


# ---------------------------------------------------------------------------
# The price data a published artefact came from.
# ---------------------------------------------------------------------------
# Published artefacts record a sha256 over every byte of the constituent farm
# (what build_panel globs), not a row count: a supplier revision of the volume
# column alone would pass a row count and a date-range check. raw_data_dir is
# recorded beside it.
def root_relative(p):
    """`p` resolved, as a path relative to the project root when it is inside it.
    A relative `p` is taken as already relative to the root, not to the cwd."""
    q = Path(p)
    q = (q if q.is_absolute() else PROJECT_ROOT / q).resolve()
    try:
        return str(q.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(q)


def data_fingerprint(data_dir, raw_data_dir):
    """What a published artefact records about the price data it was built from.

    Returns a dict with the resolved link directory, the resolved raw_data_dir,
    where the symlinks actually point, the file count, and
    model.source_key's digest over every CSV in the farm -- the same
    digest a panel's sidecar records.
    """
    import os
    d = Path(data_dir)
    files = list_dir(d, "*.csv")
    # The farm holds hard links or copies (Universe.prepare_data_dir), so each
    # entry is checked against the file of the same name in raw_data_dir: the same
    # file, or a copy with the same size and mtime. GATE 8 compares the result.
    raw = Path(raw_data_dir) if raw_data_dir else None

    def _from_raw(f):
        g = raw / f.name if raw is not None else None
        if g is None or not g.exists():
            return False
        if os.path.samefile(f, g):
            return True
        a, b = f.stat(), g.stat()
        return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)

    if not files:
        target = None
    elif all(_from_raw(f) for f in files):
        target = str(raw.resolve())
    else:
        target = f"MIXED: {sum(not _from_raw(f) for f in files)} entries not from raw_data_dir"
    key = source_key(files)
    # Root-relative paths, so the same data in a second checkout writes the same
    # v34_params*.json. GATE 8 compares through root_relative() on both sides, so
    # artefacts that record absolute paths also compare.
    return {
        "link_dir": root_relative(d),
        "link_target_dir": root_relative(target) if target and not target.startswith("MIXED") else target,
        "raw_data_dir": root_relative(raw_data_dir) if raw_data_dir else None,
        "n_files": key["n_files"],
        "digest": key["digest"],
        "digest_covers": ("every byte of every CSV in link_dir, the volume column "
                          "included; recompute with config.data_fingerprint()"),
    }


def require_cache(path, what="score panel"):
    """Return `path` if it exists and is current, or raise with the remedy.

    Panels live under cache/<tag>/ in the checkout. A shared location such as
    /tmp would let one checkout read another's panel.
    """
    p = Path(path)
    if p.exists():
        return _verified(p, what)
    u = _cache_owner(p)
    tag = u.tag if u is not None else "<universe>"
    raise FileNotFoundError(
        f"{what} not found at {p}.\n"
        f"  Build it with\n"
        f"      ./venv/bin/python run.py --universe {tag} --steps pipeline\n"
        f"  using the venv interpreter; see requirements.txt.")


# ======================================================================================
# Fit-cache and source-data keys.
# ======================================================================================
# seed_cache_key() keys a cached model fit; source_key() keys the price CSVs a
# panel is built from. Both hash content, never a path or an mtime. Callers pass
# code_files (every source file that can change the fit; this file is added
# automatically), panel_path (hashed by content) and parts (the values that
# select the computation: universe tag, seeds, purge mode). A miss is a refit.


_SELF = Path(__file__).resolve()


def seed_cache_key(code_files, panel_path, parts, length=16):
    """Return a short hex key over code files, panel content and `parts`.

    `code_files` and `panel_path` are paths, hashed as whole files byte for byte
    (this file is always included); `parts` is any repr-able structure.
    Raises rather than returning a weak key if a named file is missing: a key
    computed over a file that is not there would silently collide with one that
    had it.
    """
    h = hashlib.sha256()
    for f in list(code_files) + [_SELF]:
        p = Path(f)
        if not p.exists():
            raise FileNotFoundError(
                f"seed_cache_key: {p} does not exist, so the key would not "
                f"describe the code that produced the fit")
        h.update(p.read_bytes())
    p = Path(panel_path)
    if not p.exists():
        raise FileNotFoundError(f"seed_cache_key: panel {p} does not exist")
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    h.update(repr(parts).encode())
    return h.hexdigest()[:length]


# ---------------------------------------------------------------------------
# The source-data key.
# ---------------------------------------------------------------------------
# For each file in name order: the stem, then the sha256 of its bytes. Published
# v34_params*.json files record this digest and GATE 8 compares against it, so
# the algorithm must not change. Unlike seed_cache_key, it does not hash its own
# source.
_FILE_HASHES = {}      # (resolved path, size, mtime_ns) -> hex, per process


def _file_sha256(p):
    st = p.stat()
    k = (str(p), st.st_size, st.st_mtime_ns)
    if k not in _FILE_HASHES:
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        _FILE_HASHES[k] = h.hexdigest()
    return _FILE_HASHES[k]


def source_key(files):
    """Content key over a set of source CSVs.

    Returns {"digest": "sha256:<hex>", "n_files": n, "files": {stem: sha256}}.
    `files` may be symlinks; the bytes read are the targets'. The per-file map is
    what lets a key miss say which names were added, removed or changed.
    """
    h = hashlib.sha256()
    per = {}
    for f in sorted((Path(x) for x in files), key=lambda x: x.name):
        d = _file_sha256(f.resolve())
        per[f.stem] = d
        h.update(f.stem.encode())
        h.update(bytes.fromhex(d))
    return {"digest": "sha256:" + h.hexdigest(), "n_files": len(per), "files": per}


def key_difference(old_files, new_files):
    """One line naming what changed between two `files` maps, or None if equal."""
    removed = sorted(set(old_files) - set(new_files))
    added = sorted(set(new_files) - set(old_files))
    changed = sorted(s for s in set(old_files) & set(new_files)
                     if old_files[s] != new_files[s])
    if not (removed or added or changed):
        return None

    def _few(xs):
        return ", ".join(xs[:8]) + (f" (+{len(xs) - 8} more)" if len(xs) > 8 else "")
    parts = []
    if removed:
        parts.append(f"{len(removed)} removed: {_few(removed)}")
    if added:
        parts.append(f"{len(added)} added: {_few(added)}")
    if changed:
        parts.append(f"{len(changed)} changed content: {_few(changed)}")
    return "; ".join(parts)
