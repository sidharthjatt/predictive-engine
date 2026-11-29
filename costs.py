"""
costs.py -- what a trade costs: slippage and market impact, Indian transaction
charges, capital-gains tax and the tax ledger, the participation cap, and the
capacity measure.

Sections, in order:
  1. slippage and market impact (SLIPPAGE, fill_price, impact)
  2. transaction charges (compute_leg_charges, the rate card, the Nautilus fee
     model) and calc_tc, the one wrapper the engines call
  3. capital-gains tax rules and the Ledger
  4. the participation cap and the notices a non-research run carries
  5. capacity: buy fills against the stock's traded value, measured after a run

The run settings these read (profile, impact, cap) are in settings.py. The rule
for a buy that cash cannot fully pay for is in portfolio.py.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from pathlib import Path
from typing import Dict, Set, Tuple

import numpy as np
import pandas as pd

from settings import profile_axis

# ======================================================================================
# SLIPPAGE AND MARKET IMPACT
# ======================================================================================
# SLIPPAGE is a fraction of the fill price, symmetric and independent of order size:
# a buy pays price * (1 + SLIPPAGE), a sale receives price * (1 - SLIPPAGE). The
# engines are reconciled against each other, so every one must read this constant
# rather than carry its own copy. The size-sensitive model (impact) is added on top
# only under the `tradeable` profile.
#
# fill_price rounds to the paisa. It does not place the price on NSE's tick: the
# prices are split and bonus adjusted, so the tick at the time cannot be known.

# 15 basis points each way.
SLIPPAGE = 0.0015


class MissingVolume(Exception):
    """A size-sensitive fill had no prior-20-session median volume to size against.

    Raised rather than falling back to the flat rate: a fallback would label a run
    "tradeable" while some of its fills were priced with research arithmetic.
    """


def impact(qty, median_vol, k):
    """Square-root market impact as a fraction of price, on top of SLIPPAGE.

        impact = k * sqrt(qty / median_vol)

    `qty` is the order size in shares, `median_vol` the symbol's prior-20-session
    median volume (prior so the day's own volume is never used, median so one block
    trade does not allow a large fill); the participation cap uses the same inputs.
    k has no default because it is swept. Raises MissingVolume when `median_vol` is
    absent or non-positive.

    At k=0.002 an order at 10% of median volume pays 6.3 bp on top of the 15 bp
    base; one at 100% pays 20 bp on top.
    """
    if median_vol is None or median_vol != median_vol or median_vol <= 0:
        raise MissingVolume(
            f"size-sensitive fill of {qty:,} share(s) has no usable prior-20d "
            f"median volume (got {median_vol!r}); refusing to fall back to the "
            f"flat rate, which would put research arithmetic in a tradeable "
            f"artefact")
    if qty <= 0:
        return 0.0
    return float(k) * (float(qty) / float(median_vol)) ** 0.5


def fill_price(raw, rate, buy):
    """The price a fill trades at: `raw` moved by `rate` against the trade, to the
    paisa. round(raw x (1 + rate), 2) for a buy, round(raw x (1 - rate), 2) for a
    sale, in float64 and rounded by NumPy (half to even on the binary value), as
    predictive-backtest's engine.fill_price does, so the two codebases price the
    same order the same way. 3450 x 0.9985 = 3444.825 gives 3444.82 here and
    3444.83 under Python's round."""
    x = np.float64(raw) * (1.0 + rate) if buy else np.float64(raw) * (1.0 - rate)
    return float(np.round(x, 2))


def buy_price(raw, qty, median_vol, k):
    """Fill price paid for a BUY. k=None is the flat model."""
    return fill_price(raw, SLIPPAGE + (0.0 if k is None else impact(qty, median_vol, k)), True)


def sell_price(raw, qty, median_vol, k):
    """Fill price received for a SELL. k=None is the flat model."""
    return fill_price(raw, SLIPPAGE + (0.0 if k is None else impact(qty, median_vol, k)), False)


def first_priced_date(vol20):
    """{symbol: earliest date at which it has a usable prior-20d median}.

    This map defines the flat-rate exemption. A fill before its symbol's first
    priced date has no median because the rolling window has not filled yet (a
    late lister with fewer than `win` sessions of history). A symbol with no usable
    median anywhere is absent from the map, so a fill on it raises: missing volume
    data is a defect, not a window boundary.
    """
    out = {}
    for sym, series in (vol20 or {}).items():
        dates = [d for d, m in series.items() if m == m and m > 0]
        if dates:
            out[sym] = min(dates)
    return out


def resolve(sym, dt, vol20, first_priced):
    """(median, exempt) for one fill, or raise.

    Returns (median, False) when the symbol has a usable median on `dt`.
    Returns (None, True) ONLY when `dt` precedes the symbol's first priced date --
    the start-of-window boundary, which the caller charges at the flat rate and
    MUST count.
    Raises MissingVolume in every other case, including a symbol that never has a
    median and a hole after the window has started.
    """
    med = (vol20 or {}).get(sym, {}).get(dt, float("nan"))
    if med == med and med > 0:
        return med, False
    first = first_priced.get(sym)
    if first is not None and dt < first:
        return None, True
    if first is None:
        raise MissingVolume(
            f"{sym} has no usable prior-20d median on ANY date, so {dt} is not a "
            f"start-of-window boundary; this is missing volume data, not the "
            f"opening-session gap, and is not exempt")
    raise MissingVolume(
        f"{sym} has no prior-20d median on {dt}, which is ON OR AFTER its first "
        f"priced date {first}; the window had already started, so this is a hole "
        f"in the volume series and is not the opening-session exemption")


# ======================================================================================
# TRANSACTION CHARGES (Zerodha, Dhan, Upstox; NSE and BSE)
# ======================================================================================
# Indian broker transaction charges
# Segments: equity (delivery, intraday, futures, options), commodity (futures,
# options), and currency (futures, options) for Zerodha and Upstox. The core is
# framework-agnostic; NautilusFeeModel adapts it to NautilusTrader.
#
# The regulatory legs (STT/CTT, exchange transaction charges, SEBI turnover fee,
# stamp duty, GST) are the same for every broker. Only brokerage and DP charges
# differ. Rates were checked against the brokers' published charge pages
# (zerodha.com/charges, dhan.co/pricing, upstox.com/brokerage-charges) on the
# SPEC_LOCK verified_on date.
#
# F&O STT is the rate most likely to change at a budget: futures 0.05% and options
# SPEC_LOCK and rerun the self-test.
#
# BSE equity transaction charges depend on the scrip group. 0.00375% is the A/B-group
# rate; check the group before trusting BSE figures for illiquid scrips.
# ====================================================================================

# ------------------------------------------------------------------ SPEC_LOCK ----
SPEC_LOCK = {
    "module": "qbeast_in_charges",
    "version": "V1-CHG-001",
    "rates_effective": "2026-04-01",   # post Budget-2026 F&O STT hike
    "verified_on": "2026-06-25",
    "gst_rate": "0.18",
}

# ------------------------------------------------------------------ enums --------
class Broker(str, Enum):
    ZERODHA = "ZERODHA"
    DHAN = "DHAN"
    UPSTOX = "UPSTOX"


class Segment(str, Enum):
    EQUITY = "EQUITY"
    COMMODITY = "COMMODITY"
    CURRENCY = "CURRENCY"


class Product(str, Enum):
    DELIVERY = "DELIVERY"     # CNC, equity only
    INTRADAY = "INTRADAY"     # MIS, equity only
    FUTURES = "FUTURES"
    OPTIONS = "OPTIONS"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Exchange(str, Enum):
    NSE = "NSE"
    BSE = "BSE"
    MCX = "MCX"


# ------------------------------------------------------------- rounding ----------
_ZERO = Decimal("0")
_RUPEE = Decimal("1")
_PAISA = Decimal("0.01")


def _r_rupee(x: Decimal) -> Decimal:
    """STT/CTT and stamp duty round to the nearest rupee (HALF_UP, per broker note)."""
    return x.quantize(_RUPEE, rounding=ROUND_HALF_UP)


def _r_paisa(x: Decimal) -> Decimal:
    """All other charges round to 2 decimals (HALF_UP)."""
    return x.quantize(_PAISA, rounding=ROUND_HALF_UP)


# --------------------------------------------------- regulatory rate card --------
# Keyed by (Segment, Product). Rates are FRACTIONS of notional (price * qty).
# 'stt_rate'   : STT (equity/currency) or CTT (commodity), applied on 'stt_sides'.
# 'txn'        : exchange transaction charge per Exchange (both sides).
# 'sebi'       : SEBI turnover fee (both sides); overridden to 1/cr for agri commodity.
# 'stamp'      : stamp duty (BUY side only).
# 'dp'         : True only for equity delivery (charged on the SELL leg, per scrip/day).
RATE_CARD: Dict[Tuple[Segment, Product], dict] = {
    (Segment.EQUITY, Product.DELIVERY): {
        "stt_rate": "0.001",  "stt_sides": {Side.BUY, Side.SELL},
        "txn": {Exchange.NSE: "0.0000307", Exchange.BSE: "0.0000375"},
        "sebi": "0.000001", "stamp": "0.00015", "dp": True,
    },
    (Segment.EQUITY, Product.INTRADAY): {
        "stt_rate": "0.00025", "stt_sides": {Side.SELL},
        "txn": {Exchange.NSE: "0.0000307", Exchange.BSE: "0.0000375"},
        "sebi": "0.000001", "stamp": "0.00003", "dp": False,
    },
    (Segment.EQUITY, Product.FUTURES): {
        "stt_rate": "0.0005", "stt_sides": {Side.SELL},          # 0.05% (Apr-2026)
        "txn": {Exchange.NSE: "0.0000183", Exchange.BSE: "0"},
        "sebi": "0.000001", "stamp": "0.00002", "dp": False,
    },
    (Segment.EQUITY, Product.OPTIONS): {
        "stt_rate": "0.0015", "stt_sides": {Side.SELL},          # 0.15% on premium (Apr-2026)
        "txn": {Exchange.NSE: "0.0003553", Exchange.BSE: "0.000325"},
        "sebi": "0.000001", "stamp": "0.00003", "dp": False,
    },
    (Segment.COMMODITY, Product.FUTURES): {
        "stt_rate": "0.0001", "stt_sides": {Side.SELL},          # CTT 0.01% non-agri
        "txn": {Exchange.MCX: "0.000021", Exchange.NSE: "0.000001"},
        "sebi": "0.000001", "stamp": "0.00002", "dp": False,
    },
    (Segment.COMMODITY, Product.OPTIONS): {
        "stt_rate": "0.0005", "stt_sides": {Side.SELL},          # CTT 0.05%
        "txn": {Exchange.MCX: "0.000418", Exchange.NSE: "0.00001"},
        "sebi": "0.000001", "stamp": "0.00003", "dp": False,
    },
    (Segment.CURRENCY, Product.FUTURES): {
        "stt_rate": "0", "stt_sides": set(),                     # no STT on currency
        "txn": {Exchange.NSE: "0.0000035", Exchange.BSE: "0.0000045"},
        "sebi": "0.000001", "stamp": "0.000001", "dp": False,
    },
    (Segment.CURRENCY, Product.OPTIONS): {
        "stt_rate": "0", "stt_sides": set(),
        "txn": {Exchange.NSE: "0.000311", Exchange.BSE: "0.00001"},
        "sebi": "0.000001", "stamp": "0.000001", "dp": False,
    },
}

# ------------------------------------------------------- brokerage table ---------
# ('zero',) | ('flat', rupees) | ('pct_cap', rate, cap_rupees) -> min(rate*notional, cap)
_BK_DISCOUNT = {
    (Segment.EQUITY, Product.INTRADAY): ("pct_cap", "0.0003", "20"),
    (Segment.EQUITY, Product.FUTURES):  ("pct_cap", "0.0003", "20"),
    (Segment.EQUITY, Product.OPTIONS):  ("flat", "20"),
    (Segment.COMMODITY, Product.FUTURES): ("pct_cap", "0.0003", "20"),
    (Segment.COMMODITY, Product.OPTIONS): ("flat", "20"),
    (Segment.CURRENCY, Product.FUTURES):  ("pct_cap", "0.0003", "20"),
    (Segment.CURRENCY, Product.OPTIONS):  ("flat", "20"),
}

BROKERAGE: Dict[Broker, Dict[Tuple[Segment, Product], tuple]] = {
    Broker.ZERODHA: {
        (Segment.EQUITY, Product.DELIVERY): ("zero",),
        **_BK_DISCOUNT,
    },
    Broker.DHAN: {  # identical discount model to Zerodha; no currency segment
        (Segment.EQUITY, Product.DELIVERY): ("zero",),
        (Segment.EQUITY, Product.INTRADAY): ("pct_cap", "0.0003", "20"),
        (Segment.EQUITY, Product.FUTURES):  ("pct_cap", "0.0003", "20"),
        (Segment.EQUITY, Product.OPTIONS):  ("flat", "20"),
        (Segment.COMMODITY, Product.FUTURES): ("pct_cap", "0.0003", "20"),
        (Segment.COMMODITY, Product.OPTIONS): ("flat", "20"),
    },
    Broker.UPSTOX: {  # Upstox charges delivery brokerage, capped at Rs 20
        (Segment.EQUITY, Product.DELIVERY): ("pct_cap", "0.025", "20"),   # SEBI cap 2.5%
        (Segment.EQUITY, Product.INTRADAY): ("pct_cap", "0.001", "20"),
        (Segment.EQUITY, Product.FUTURES):  ("pct_cap", "0.0005", "20"),
        (Segment.EQUITY, Product.OPTIONS):  ("flat", "20"),
        (Segment.COMMODITY, Product.FUTURES): ("pct_cap", "0.0005", "20"),
        (Segment.COMMODITY, Product.OPTIONS): ("flat", "20"),
        (Segment.CURRENCY, Product.FUTURES):  ("pct_cap", "0.0005", "20"),
        (Segment.CURRENCY, Product.OPTIONS):  ("flat", "20"),
    },
}

# DP (depository) base charge per scrip per day, EQUITY DELIVERY SELL only. Pre-GST.
# GST on DP is folded into the aggregated GST line (matches contract-note maths).
DP_BASE: Dict[Broker, str] = {
    Broker.ZERODHA: "13.00",   # 3.50 CDSL + 9.50 Zerodha  (-> 15.34 incl. GST)
    Broker.DHAN:    "12.50",   #                            (-> 14.75 incl. GST)
    Broker.UPSTOX:  "20.00",   # 3.50 CDSL + 16.50 Upstox   (-> 23.60 incl. GST)
}

GST_RATE = Decimal(SPEC_LOCK["gst_rate"])
_SEBI_AGRI = Decimal("0.0000001")  # Rs 1 / crore for agri commodities


# ----------------------------------------------------------- breakdown -----------
@dataclass(frozen=True)
class ChargeBreakdown:
    """All amounts in INR. `total` is the all-in cost for this single executed leg."""
    broker: str
    segment: str
    product: str
    side: str
    exchange: str
    notional: Decimal
    brokerage: Decimal
    stt_ctt: Decimal
    exchange_txn: Decimal
    sebi: Decimal
    stamp_duty: Decimal
    ipft: Decimal
    dp: Decimal
    gst: Decimal
    total: Decimal
    effective_pct: Decimal   # total / notional * 100

    def to_dict(self) -> dict:
        return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}

    def __str__(self) -> str:
        rows = [
            ("Brokerage", self.brokerage), ("STT/CTT", self.stt_ctt),
            ("Exchange txn", self.exchange_txn), ("SEBI", self.sebi),
            ("Stamp duty", self.stamp_duty), ("IPFT", self.ipft),
            ("DP charge", self.dp), ("GST", self.gst),
        ]
        head = (f"{self.broker} | {self.segment}/{self.product} {self.side} "
                f"@ notional Rs {self.notional:,.2f} ({self.exchange})")
        body = "\n".join(f"    {name:<14}: Rs {amt:>10,.2f}" for name, amt in rows)
        tail = (f"    {'-'*28}\n    {'TOTAL':<14}: Rs {self.total:>10,.2f}"
                f"   ({self.effective_pct:.4f}% of notional)")
        return f"{head}\n{body}\n{tail}"


# --------------------------------------------------------- brokerage calc --------
def _brokerage(broker: Broker, segment: Segment, product: Product,
               notional: Decimal, female: bool) -> Decimal:
    try:
        rule = BROKERAGE[broker][(segment, product)]
    except KeyError as exc:
        raise ValueError(
            f"{broker.value} does not support {segment.value}/{product.value}"
        ) from exc

    if rule[0] == "zero":
        bk = _ZERO
    elif rule[0] == "flat":
        bk = Decimal(rule[1])
    elif rule[0] == "pct_cap":
        rate, cap = Decimal(rule[1]), Decimal(rule[2])
        bk = min(notional * rate, cap)
    else:  # pragma: no cover  (guarded by tests)
        raise ValueError(f"Unknown brokerage rule {rule!r}")

    # Dhan gives a flat 50% brokerage discount to female account holders.
    if female and broker is Broker.DHAN:
        bk = bk * Decimal("0.5")
    return _r_paisa(bk)


# ----------------------------------------------------------- core API ------------
def compute_leg_charges(
    broker: Broker,
    segment: Segment,
    product: Product,
    side: Side,
    price,                       # per-unit price; OPTION PREMIUM for options
    quantity,                    # total units (lots * lot_size)
    exchange: Exchange,
    *,
    female: bool = False,        # Dhan female 50% brokerage discount
    is_agri: bool = False,       # agri commodity -> SEBI 1/crore (and verify CTT exemption)
    include_dp: bool = True,     # apply DP on equity-delivery sell legs
    include_ipft: bool = False,  # NSE IPFT (negligible: ~Rs 0.01/crore); off by default
    ipft_rate: str = "0.0000000001",
) -> ChargeBreakdown:
    """
    Compute all transaction charges for ONE executed leg (single side of a trade).

    `notional = price * quantity`. For options, pass the PREMIUM as `price`; the
    statutory legs (STT, txn, SEBI, stamp) are correctly levied on premium turnover.

    Returns a frozen `ChargeBreakdown`. Use `compute_roundtrip()` for buy+sell totals.
    """
    key = (segment, product)
    if key not in RATE_CARD:
        raise ValueError(f"Unsupported segment/product: {segment.value}/{product.value}")
    card = RATE_CARD[key]

    notional = Decimal(str(price)) * Decimal(str(quantity))
    if notional < 0:
        raise ValueError("notional must be non-negative (pass positive price and quantity)")

    # 1) Brokerage (broker-specific)
    brokerage = _brokerage(broker, segment, product, notional, female)

    # 2) STT / CTT, only on the applicable side(s)
    if side in card["stt_sides"]:
        stt = _r_rupee(notional * Decimal(card["stt_rate"]))
    else:
        stt = _ZERO

    # 3) Exchange transaction charge, both sides
    txn_rates = card["txn"]
    if exchange not in txn_rates:
        raise ValueError(
            f"{exchange.value} not valid for {segment.value}/{product.value}; "
            f"valid: {[e.value for e in txn_rates]}"
        )
    txn = _r_paisa(notional * Decimal(txn_rates[exchange]))

    # 4) SEBI turnover fee, both sides (agri commodity uses Rs 1/crore)
    sebi_rate = _SEBI_AGRI if (segment is Segment.COMMODITY and is_agri) else Decimal(card["sebi"])
    sebi = _r_paisa(notional * sebi_rate)

    # 5) Stamp duty, buy side only
    stamp = _r_rupee(notional * Decimal(card["stamp"])) if side is Side.BUY else _ZERO

    # 6) IPFT (NSE), optional and negligible
    ipft = _r_paisa(notional * Decimal(ipft_rate)) if include_ipft else _ZERO

    # 7) DP charge, equity delivery sell only, per scrip (pre-GST base)
    dp = Decimal(DP_BASE[broker]) if (card["dp"] and side is Side.SELL and include_dp) else _ZERO

    # 8) GST, 18% on (brokerage + txn + SEBI + DP + IPFT)
    gst = _r_paisa((brokerage + txn + sebi + dp + ipft) * GST_RATE)

    total = brokerage + stt + txn + sebi + stamp + ipft + dp + gst
    eff = (total / notional * Decimal("100")) if notional > 0 else _ZERO

    return ChargeBreakdown(
        broker=broker.value, segment=segment.value, product=product.value,
        side=side.value, exchange=exchange.value, notional=notional,
        brokerage=brokerage, stt_ctt=stt, exchange_txn=txn, sebi=sebi,
        stamp_duty=stamp, ipft=ipft, dp=dp, gst=gst, total=total,
        effective_pct=eff.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
    )


def compute_roundtrip(
    broker: Broker, segment: Segment, product: Product,
    buy_price, sell_price, quantity, exchange: Exchange, **kw
) -> Dict[str, ChargeBreakdown | Decimal]:
    """
    Buy + sell round-trip. Returns {'buy', 'sell', 'total_charges', 'net_pnl'}.
    `net_pnl` = gross P&L (sell - buy on notional) minus all-in charges.
    """
    buy = compute_leg_charges(broker, segment, product, Side.BUY,
                              buy_price, quantity, exchange, **kw)
    sell = compute_leg_charges(broker, segment, product, Side.SELL,
                               sell_price, quantity, exchange, **kw)
    total_charges = buy.total + sell.total
    gross = (Decimal(str(sell_price)) - Decimal(str(buy_price))) * Decimal(str(quantity))
    return {
        "buy": buy,
        "sell": sell,
        "total_charges": _r_paisa(total_charges),
        "net_pnl": _r_paisa(gross - total_charges),
    }


# ==================================================================== self-test ==
def _selftest() -> None:
    """Zero-skip / zero-xfail worked examples cross-checked vs broker calculators."""
    D = Decimal

    # --- Zerodha equity delivery, 10 sh @ 2800, NSE (buy 2800 / sell 2850) ---
    rt = compute_roundtrip(Broker.ZERODHA, Segment.EQUITY, Product.DELIVERY,
                           2800, 2850, 10, Exchange.NSE)
    assert rt["buy"].stt_ctt == D("28"), rt["buy"].stt_ctt          # 0.1% * 28000
    assert rt["buy"].stamp_duty == D("4"), rt["buy"].stamp_duty     # 0.015% * 28000 = 4.2 -> 4
    assert rt["sell"].dp == D("13.00"), rt["sell"].dp               # Zerodha DP base
    assert rt["sell"].stamp_duty == _ZERO                           # no stamp on sell
    assert rt["buy"].brokerage == _ZERO and rt["sell"].brokerage == _ZERO

    # --- Zerodha NIFTY options SELL, premium 100, 75 qty, NSE ---
    opt = compute_leg_charges(Broker.ZERODHA, Segment.EQUITY, Product.OPTIONS,
                              Side.SELL, 100, 75, Exchange.NSE)
    assert opt.brokerage == D("20"), opt.brokerage
    assert opt.stt_ctt == D("11"), opt.stt_ctt                      # 0.15% * 7500 = 11.25 -> 11

    # --- Equity futures STT must reflect the Apr-2026 0.05% sell rate ---
    fut = compute_leg_charges(Broker.UPSTOX, Segment.EQUITY, Product.FUTURES,
                              Side.SELL, 2000, 100, Exchange.NSE)   # notional 200000
    assert fut.stt_ctt == D("100"), fut.stt_ctt                    # 0.05% * 200000 = 100

    # --- Upstox charges delivery brokerage (Rs 20 cap), Zerodha/Dhan do not ---
    ud = compute_leg_charges(Broker.UPSTOX, Segment.EQUITY, Product.DELIVERY,
                             Side.BUY, 500, 100, Exchange.NSE)      # notional 50000
    assert ud.brokerage == D("20"), ud.brokerage                   # min(2.5%*50000, 20)=20
    zd = compute_leg_charges(Broker.ZERODHA, Segment.EQUITY, Product.DELIVERY,
                             Side.BUY, 500, 100, Exchange.NSE)
    assert zd.brokerage == _ZERO

    # --- Dhan female 50% intraday brokerage discount ---
    df = compute_leg_charges(Broker.DHAN, Segment.EQUITY, Product.INTRADAY,
                             Side.BUY, 1000, 100, Exchange.NSE, female=True)  # notional 100000
    assert df.brokerage == D("10.00"), df.brokerage                # min(0.03%*1e5,20)=20 ->*0.5=10

    # --- Commodity (MCX) futures CTT on sell ---
    com = compute_leg_charges(Broker.ZERODHA, Segment.COMMODITY, Product.FUTURES,
                              Side.SELL, 70000, 1, Exchange.MCX)    # e.g. 1 crude lot proxy
    assert com.stt_ctt == _r_rupee(D("70000") * D("0.0001")), com.stt_ctt  # 0.01% CTT

    # --- Unsupported combos must raise (Dhan has no currency segment) ---
    for seg, prod, brk in [(Segment.CURRENCY, Product.FUTURES, Broker.DHAN)]:
        try:
            compute_leg_charges(brk, seg, prod, Side.BUY, 80, 1000, Exchange.NSE)
            raise AssertionError("expected ValueError for unsupported combo")
        except ValueError:
            pass

    print("[qbeast_in_charges] self-test PASSED (0 skips / 0 xfails)\n")


def calc_tc(price, qty, side):
    """Zerodha equity-delivery charges on NSE for one fill, in rupees, as a float.
    Every engine calls this one function."""
    if price <= 0 or qty <= 0:
        return 0.0
    bd = compute_leg_charges(Broker.ZERODHA, Segment.EQUITY, Product.DELIVERY,
                             Side.BUY if side == "BUY" else Side.SELL,
                             Decimal(str(round(price, 2))), Decimal(str(round(qty, 4))),
                             Exchange.NSE)
    return float(bd.total)


# ======================================================================================
# CAPITAL-GAINS TAX RULES AND THE TAX LEDGER
# ======================================================================================
# Indian capital-gains tax on a realised trade log. The axis is settings.tax; the
# cash deduction is in portfolio.py. This section computes what is owed and when;
# it never touches an equity curve. The rules follow section 3 of the tax
# specification document, with the owner's departures listed below.
#
# Strategy and buy&hold are taxed by the same rules (lot matching, holding-period
# test, rates, regime split, annual exemption). The difference between their bills
# is the tax cost of turnover. The published `bh` line is a daily-rebalanced
# equal-weight index with no lots, so it cannot be taxed; a held buy&hold portfolio
# is a different construction, reported beside it and never substituted for it.
#
# Holding period is computed per lot, never assumed: positions survive rebalances
# through the rank buffer, so some lots do become long-term. max_holding_days lets
# a check watch for it.
#
# Two separate keys, which must not be merged:
#   rate       keyed on the SALE DATE: old before 2024-07-23, new on or after it.
#   exemption  keyed on the FINANCIAL YEAR: Rs 1,00,000 for FY < 2024, Rs 1,25,000
#              for FY >= 2024. A lot sold on 2024-05-30 gets the new exemption and
#              the old rate.
#
# Every financial year gets the full annual exemption, including the partial first
# and last years of the window; the document does not pro-rate. The last year,
# which section 3(9) would assess after the window ends, is settled on the window's
# last session after that day's fills (Ledger.due_on, liability_schedule). That
# settlement date is the owner's decision; the document is silent on it.
#
# A taxed run pays less than its own untaxed trade log implies, because each
# deduction shrinks later positions. Only the taxed run's figure may appear in
# FY_TAX_STATEMENT; it is what the portfolio paid and it reconciles with FY_EQUITY.
#
# Charges are not deducted from the gain (section 3(C), treatment (ii)): the gain is
# the price difference only. This overstates the tax, so it cannot flatter the
# strategy. Not modelled: surcharge, s.112A grandfathering, the basic exemption
# limit, advance-tax timing. The portfolio is treated as a standalone taxpayer,
# though the exemption is really per person.

# ---------------------------------------------------------------------------
# SECTION 3, ITEMS 1-8. Every constant below is the document's, not a default.
# ---------------------------------------------------------------------------
CGT_REGIME_CHANGE = pd.Timestamp("2024-07-23")   # item 8, the transfer-date cut

# ---------------------------------------------------------------------------
# The owner's rules where the document departs from the Income-tax Act for listed
# equity under s.111A/112A:
#   holding period  long-term only when held MORE THAN TWELVE CALENDAR MONTHS
#                   (sale date after the buy date plus 12 months), not a day
#                   count; the document's `held_days >= 365` is retired.
#   within a year   a net short-term loss is set off against long-term gains.
#   carry-forward   a net short-term loss carries forward up to 8 financial
#                   years against later short- and long-term gains; a net
#                   long-term loss up to 8 years against later long-term gains
#                   only; oldest loss first; set off before the LTCG exemption.
#   cess            4% health and education cess on the tax.
# STILL LEFT OUT: surcharge (it depends on the person's total income), the basic
# exemption limit, advance-tax instalment timing; the timely return filing that
# carry-forward requires is assumed.
# ---------------------------------------------------------------------------
LTCG_HOLD_MONTHS = 12
CARRY_FORWARD_YEARS = 8
CESS_RATE = 0.04

# item 1-4, keyed on the SALE DATE via regime_of()
STCG_RATE = {"old": 0.15,  "new": 0.20}
LTCG_RATE = {"old": 0.10,  "new": 0.125}

# item 5-6, keyed on the FINANCIAL YEAR -- a DIFFERENT condition from the rates.
LTCG_EXEMPTION_OLD = 100_000.0     # FY < 2024
LTCG_EXEMPTION_NEW = 125_000.0     # FY >= 2024
LTCG_EXEMPTION_FY_CUT = 2024

BUCKETS = ("short_old", "short_new", "long_old", "long_new")


def is_long_term(buy_date, sale_date):
    """True when the lot was held MORE than twelve calendar months: sold after the buy
    date plus 12 months.
    """
    return pd.Timestamp(sale_date) > (pd.Timestamp(buy_date)
                                      + pd.DateOffset(months=LTCG_HOLD_MONTHS))


def long_term_mask(lots):
    """is_long_term over a lots frame with buy_date and sell_date columns."""
    b = pd.to_datetime(lots["buy_date"])
    s = pd.to_datetime(lots["sell_date"] if "sell_date" in lots else lots["date"])
    return s > b + pd.DateOffset(months=LTCG_HOLD_MONTHS)


class CarryForward:
    """Losses brought forward, by the financial year they arose in.

    short  usable against later short-term, then long-term gains
    long   usable against later long-term gains only
    A loss from year f may be set off in years f+1 to f+8; the oldest goes first.
    The caller assesses years in ascending order with one instance.
    """

    def __init__(self):
        self.pools = {"short": [], "long": []}     # [fy, amount] each
        self.last_fy = None

    def start(self, fy):
        if self.last_fy is not None and fy <= self.last_fy:
            raise ValueError(f"carry-forward: FY {fy} assessed after FY {self.last_fy}; "
                             f"years must be assessed in ascending order")
        self.last_fy = fy
        for k in self.pools:
            self.pools[k] = [p for p in self.pools[k]
                             if fy - p[0] <= CARRY_FORWARD_YEARS and p[1] > 0]

    def use(self, kind, need):
        got = 0.0
        for p in self.pools[kind]:
            if got >= need:
                break
            t = min(p[1], need - got)
            p[1] -= t
            got += t
        return got

    def add(self, kind, fy, amount):
        if amount > 0:
            self.pools[kind].append([fy, amount])

    def balance(self):
        return {k: sum(p[1] for p in v) for k, v in self.pools.items()}


def financial_year(ts):
    """The Indian financial year containing `ts`, as its START year."""
    ts = pd.Timestamp(ts)
    return ts.year - (1 if ts.month < 4 else 0)


def fy_label(fy):
    """FY 2024 -> 'FY2024-25'. For reports; never used as a key."""
    return f"FY{fy}-{str(fy + 1)[2:]}"


def regime_of(sale_date):
    """'new' on or after the cutoff, else 'old'. Section 3(8), the SALE date."""
    return "new" if pd.Timestamp(sale_date) >= CGT_REGIME_CHANGE else "old"


def exemption_for_fy(fy):
    """The LTCG annual exemption for a financial year. Section 3(5)/(6).

    Keyed on the financial year, not the sale date: FY2024-25 draws Rs 1,25,000
    even for a lot sold in May 2024 at the old rate.
    """
    return LTCG_EXEMPTION_NEW if fy >= LTCG_EXEMPTION_FY_CUT else LTCG_EXEMPTION_OLD


def max_holding_days(lots):
    """The longest holding period in a lot frame, or None when it is empty.

    checks.py's LTCG-boundary condition calls this so a universe whose lots cross
    the long-term threshold is reported, not silently routed to the long-term
    buckets. Keep it called.
    """
    if lots is None or lots.empty:
        return None
    return int(lots["held_days"].max())


def realized_buckets(lots):
    """{fy: {short_old, short_new, long_old, long_new}} -- section 3(A)'s cross.

    The four buckets are {short,long} x {old,new}: the holding-period test and
    the regime test are independent, so all four can be occupied in one year.
    Every financial year present in `lots` gets an entry, including zeroed ones,
    so a caller iterating years cannot silently skip a loss year.
    """
    out = {}
    if lots is None or lots.empty:
        return out
    for fy, g in lots.groupby("fy"):
        b = dict.fromkeys(BUCKETS, 0.0)
        for _, r in g.iterrows():
            key = ("long_" if r["is_long"] else "short_") + r["regime"]
            b[key] += float(r["gain"])
        out[int(fy)] = b
    return out


def tax_for_fy(fy, b, cf=None):
    """The tax owed for one financial year, and every intermediate.

    `b` holds the year's realised gains in the four buckets. `cf` is the
    CarryForward of the run, assessed in ascending years; None assesses the year
    alone (nothing brought forward, nothing carried out), which is right for a
    single sale. The steps, in the order the Act applies them:

      1. within each head the buckets net: short_old + short_new, long_old + long_new
      2. a net short-term loss is set off against this year's long-term gain
      3. brought-forward short losses against short-term gains, then long-term;
         brought-forward long losses against long-term gains; oldest first
      4. what is left of this year's losses is carried forward
      5. the LTCG exemption, on long-term gains left after set-off
      6. rates by sale date (old/new), split as section 3.4 splits them
      7. 4% cess on the tax
    """
    if cf is None:
        cf = CarryForward()
    cf.start(fy)
    # 1 ---------------------------------------------------------------------
    stcg_net = b["short_old"] + b["short_new"]
    ltcg_net = b["long_old"] + b["long_new"]
    st_left = max(stcg_net, 0.0)
    lt_left = max(ltcg_net, 0.0)
    st_loss = max(-stcg_net, 0.0)
    lt_loss = max(-ltcg_net, 0.0)
    # 2 ---------------------------------------------------------------------
    stcl_vs_ltcg = min(st_loss, lt_left)
    st_loss -= stcl_vs_ltcg
    lt_left -= stcl_vs_ltcg
    # 3 ---------------------------------------------------------------------
    bf_short_vs_st = cf.use("short", st_left)
    st_left -= bf_short_vs_st
    bf_short_vs_lt = cf.use("short", lt_left)
    lt_left -= bf_short_vs_lt
    bf_long_vs_lt = cf.use("long", lt_left)
    lt_left -= bf_long_vs_lt
    # 4 ---------------------------------------------------------------------
    cf.add("short", fy, st_loss)
    cf.add("long", fy, lt_loss)
    # 5, 6 -- STCG: no exemption; the old-rate part is taken first, as before
    stcg_taxable = st_left
    stcg_old_t = min(max(b["short_old"], 0.0), stcg_taxable)
    stcg_new_t = stcg_taxable - stcg_old_t
    stcg_tax = stcg_old_t * STCG_RATE["old"] + stcg_new_t * STCG_RATE["new"]
    # LTCG: the exemption on what set-off left; ltcg_new_t is taken FIRST out of
    # the taxable remainder, which leaves the exemption against the old-rate
    # gains (section 3.4, unchanged).
    exemption = exemption_for_fy(fy)
    exemption_used = min(lt_left, exemption)
    ltcg_taxable = max(lt_left - exemption, 0.0)
    ltcg_new_t = min(ltcg_taxable, max(b["long_new"], 0.0))
    ltcg_old_t = ltcg_taxable - ltcg_new_t
    ltcg_tax = ltcg_old_t * LTCG_RATE["old"] + ltcg_new_t * LTCG_RATE["new"]
    # 7 ---------------------------------------------------------------------
    tax_before_cess = stcg_tax + ltcg_tax
    cess = tax_before_cess * CESS_RATE
    left = cf.balance()
    return {
        "fy": fy, "fy_label": fy_label(fy),
        **{k: b[k] for k in BUCKETS},
        "stcg_net": stcg_net, "ltcg_net": ltcg_net,
        "stcl_set_off_vs_ltcg": stcl_vs_ltcg,
        "bf_short_used": bf_short_vs_st + bf_short_vs_lt, "bf_long_used": bf_long_vs_lt,
        "cf_short_added": st_loss, "cf_long_added": lt_loss,
        "cf_short_balance": left["short"], "cf_long_balance": left["long"],
        "stcg_taxable": stcg_taxable,
        "stcg_old_taxed": stcg_old_t, "stcg_new_taxed": stcg_new_t,
        "stcg_tax": stcg_tax,
        "exemption": exemption, "ltcg_after_set_off": lt_left,
        "exemption_used": exemption_used,
        "ltcg_taxable": ltcg_taxable,
        "ltcg_old_taxed": ltcg_old_t, "ltcg_new_taxed": ltcg_new_t,
        "ltcg_tax": ltcg_tax,
        "tax_before_cess": tax_before_cess, "cess": cess,
        "total_tax": tax_before_cess + cess,
    }


def assess_years(buckets_by_fy, fys=None):
    """{fy: tax_for_fy(...)} for every year, assessed in ascending order with one
    CarryForward. `fys` adds years with no realised gain (they still age losses)."""
    cf = CarryForward()
    years = sorted(set(buckets_by_fy) | set(fys or ()))
    return {fy: tax_for_fy(fy, buckets_by_fy.get(fy, dict.fromkeys(BUCKETS, 0.0)), cf)
            for fy in years}


def assess_dates(fys, trading_days):
    """{fy: assessment date or None} -- section 3(9).

    Each financial year is assessed once, on the first trading day at or after
    31 March, as a single lump sum. None means no trading day in the window
    qualifies (the last year of the window); the caller must handle that year
    rather than drop it.
    """
    days = pd.DatetimeIndex(sorted(pd.DatetimeIndex(trading_days)))
    out = {}
    for fy in sorted(fys):
        due = pd.Timestamp(year=fy + 1, month=3, day=31)
        later = days[days >= due]
        out[int(fy)] = (later[0] if len(later) else None)
    return out


def liability_schedule(lots, trading_days):
    """-> (DataFrame of per-FY tax, {date: rupees due}) for the engine hook.

    The frame is FY_TAX_STATEMENT's content. The dict is what the in-loop
    deduction consumes: one entry per assessed financial year, keyed by the
    trading day the lump sum comes out of cash.

    A year section 3(9) would assess after the window is settled on its last
    session, matching Ledger.due_on, so every year is in the dict and
    `assessed_basis` says which rule dated it. portfolio.py moves the cash.
    """
    buckets = realized_buckets(lots)
    rows = list(assess_years(buckets).values())
    when = assess_dates(buckets.keys(), trading_days)
    last = pd.Timestamp(max(pd.DatetimeIndex(trading_days)))
    for r in rows:
        d = when[r["fy"]]
        # The note is a column so each FY_TAX_STATEMENT row says which rule dated it.
        if d is not None:
            r["assessed_on"] = d
            r["assessed"] = True
            r["assessed_basis"] = "section 3(9)"
            r["assessed_note"] = ""
        else:
            due_d = pd.Timestamp(year=r["fy"] + 1, month=3, day=31)
            r["assessed_on"] = last
            r["assessed"] = True
            r["assessed_basis"] = "backtest end"
            r["assessed_note"] = (
                f"SETTLED AT THE BACKTEST END -- section 3(9) would assess "
                f"{r['fy_label']} on the first trading day at or after "
                f"{due_d.date()}, outside the window. Settled on {last.date()}, "
                f"after that day's fills, on gains realised to that date, with the "
                f"same set-off, carry-forward, full annual exemption and cess (decision "
                f"of 2026-09-25; the document is silent on a window ending mid-year).")
    due = {r["assessed_on"]: r["total_tax"]
           for r in rows if r["assessed"] and r["total_tax"] > 0}
    return pd.DataFrame(rows), due


# ---------------------------------------------------------------------------
# THE IN-LOOP LEDGER
# ---------------------------------------------------------------------------
# Tax cannot be computed from a finished untaxed run and charged back: each
# deduction reduces cash, cash sizes the orders, and the orders produce the gains.
# So the ledger accrues as the run goes. Every sell is bucketed from the position
# actually held, and each year's assessment reads only what was realised by then.
# The ledger holds no cash; portfolio.py does the subtraction.
class Ledger:
    """Realised-gain accumulator with per-financial-year assessment.

    buy(sym, qty, price, date)     record an opened lot
    sell(sym, qty, price, date)    -> realised gain, and bucket it
    due_on(date, after_fills)      -> rupees to deduct before (or, for a year
                                      assessed inside itself, after) the fills
    """

    def __init__(self, dates):
        self.lots = {}
        self.realized = {}
        self.assessed = set()
        self.rows = []
        # When each year falls due under section 3(9), from the run's own calendar.
        # A year whose date never arrives is absent here; it is settled at the end.
        d = pd.DatetimeIndex(sorted(pd.DatetimeIndex(dates)))
        # The last session, on which every year still unassessed is settled
        # (due_on, after_fills=True). None for an empty calendar.
        self.end = d[-1] if len(d) else None
        self.settled_at_end = set()
        # Losses brought forward, one pool for the run. CarryForward.start enforces
        # ascending assessment order.
        self.cf = CarryForward()
        self.assess_on = {}
        for fy in sorted({financial_year(x) for x in d}):
            later = d[d >= pd.Timestamp(year=fy + 1, month=3, day=31)]
            if len(later):
                self.assess_on.setdefault(later[0], []).append(fy)

    def buy(self, sym, qty, price, date):
        self.lots.setdefault(sym, []).append([int(qty), float(price), date])

    def sell(self, sym, qty, price, date):
        """Realise `qty` of `sym` FIFO. Returns the gain; buckets it by FY."""
        need, gain = int(qty), 0.0
        while need > 0 and self.lots.get(sym):
            lot = self.lots[sym][0]
            take = min(need, lot[0])
            held = (date - lot[2]).days
            g = take * (float(price) - lot[1])
            fy = financial_year(date)
            is_long = is_long_term(lot[2], date)
            key = ("long_" if is_long else "short_") + regime_of(date)
            self.realized.setdefault(fy, dict.fromkeys(BUCKETS, 0.0))[key] += g
            self.rows.append({
                "symbol": sym, "buy_date": lot[2], "sell_date": date,
                "qty": take, "buy_price": lot[1], "sell_price": float(price),
                "held_days": held, "is_long": is_long,
                "regime": regime_of(date), "fy": fy, "gain": g})
            gain += g
            lot[0] -= take
            need -= take
            if lot[0] == 0:
                self.lots[sym].pop(0)
        return gain

    def due_on(self, date, after_fills=False):
        """Rupees due on `date`, or 0.0. Each financial year is assessed once.

        The engine calls this before the day's fills (after_fills=False) and again
        after them (after_fills=True). A year whose assessment day falls inside
        that same year (31 March is a trading day) is assessed in the second call,
        so a sale that day is taxed with its own year. Every other year is assessed
        in the first call. On the last session, after its fills, every year not yet
        assessed is settled on what was realised to that date.
        """
        fys = self.assess_on.get(pd.Timestamp(date), [])
        total = 0.0
        for fy in fys:
            if (financial_year(date) == fy) != after_fills:
                continue
            if fy in self.assessed:
                continue
            self.assessed.add(fy)
            b = self.realized.get(fy)
            if b:
                total += tax_for_fy(fy, b, self.cf)["total_tax"]
        # Settlement at the backtest end: years section 3(9) would assess after the
        # window, on what was realised by this date, with the same tax_for_fy.
        if after_fills and self.end is not None and pd.Timestamp(date) == self.end:
            for fy in sorted(self.realized):
                if fy in self.assessed:
                    continue
                self.assessed.add(fy)
                self.settled_at_end.add(fy)
                total += tax_for_fy(fy, self.realized[fy], self.cf)["total_tax"]
        return total

    def leaked(self):
        """Gains realised into a financial year that was already assessed.

        Empty is the expected answer. A non-empty list means a gain was realised
        after its own year's assessment and escaped tax. A sale on a same-year
        assessment day is not one: that year is assessed after the day's fills.
        """
        out = []
        for r in self.rows:
            for d, fys in self.assess_on.items():
                if r["fy"] in fys and r["sell_date"] > d:
                    out.append(r)
                    break
        return out


# ======================================================================================
# PARTICIPATION CAP AND PROFILE NOTICES
# ======================================================================================
# What the execution-realism profile (settings.profile_axis) does to a run: the
# participation cap, the cap keywords for backtest_exposure, and the notices a
# non-research run carries.
#
#     research   participation_cap = None   (the default; reproduces the published
#                                            history and is what every gate compares)
#     tradeable  participation_cap = 1.00
#
# The cap is opt-in because it changes the strategy being measured, unlike the row
# rule in reports.py, which removes fills at prices that did not trade. It is passed
# to backtest_exposure as an argument, never set as a module global, so it cannot
# leak into a later in-process step.
#
# A buy is capped at `participation_cap` x the symbol's prior-20-session median
# volume. The remainder stays in cash: it is not reallocated to the next name (that
# would change selection) and not carried to the next session (the engine has no
# order state).
#
# The tradeable profile is not a cost-only transform of the research run; it changes
# which trades happen. Shrinking an early oversized order frees cash for names
# further down the score-ordered buy loop, and it can also bring an order the
# research run refused for cash inside the budget. Capping can therefore raise the
# number of names held and the return of a cell.

def participation_cap():
    """The cap as a fraction of prior-20-session median volume, or None.

    The profile's own value unless run.py was given --cap (settings.pcap_axis), which
    replaces it for the run. --cap under research is refused before this is read.
    """
    from settings import pcap_axis
    if pcap_axis.selected() is not None and not profile_axis.is_default():
        return pcap_axis.selected()
    return profile_axis.PROFILES[profile_axis.selected()]["participation_cap"]


def cap_kwargs(u, vol20=None):
    """The participation-cap keywords for backtest_exposure on universe `u`.

    {"participation_cap": None} under research; otherwise the cap plus vol20, the
    prior-20-session median volume from the universe's own farm. The cap key is
    always present, even when None: backtest_exposure refuses to guess which
    profile a caller meant. Every engine builds these keywords here so they all
    read the volume the same way.

    impact_k (settings.impact_axis) is added only when --impact is non-zero; under
    research a non-zero k is refused rather than dropped.

    `vol20`, when given, is a series this function returned earlier for the same
    universe and is reused instead of reading every price file again.
    """
    from settings import impact_axis as _imp
    cap = participation_cap()
    if cap is None:
        _imp.check_profile()
        return {"participation_cap": None}
    import settings as _cfg
    import market_data
    from market_data import _load_calendar
    if vol20 is None:
        vol20 = market_data.median_volume(u.prepare_data_dir(), _load_calendar(),
                                  _cfg.BT_START_DATE, _cfg.BT_END_DATE)
    kw = {"participation_cap": cap, "vol20": vol20}
    if not _imp.is_default():
        kw["impact_k"] = _imp.impact_k()
    return kw


def research_only(caller):
    """Declare that `caller` measures the research profile, and REFUSE if the run
    selected another one. Returns the research cap, which is None.

    A tool that passes no vol20 cannot apply the cap, so under `tradeable` it would
    measure research under a tradeable label. Declaring it research-only makes it
    stop instead. Use this only where research is the intended measurement; a
    caller that should honour the selected profile passes participation_cap() and
    the vol20 that goes with it.
    """
    if profile_axis.selected() != profile_axis.DEFAULT:
        raise SystemExit(
            f"{caller} is declared research-only, but this run selected "
            f"profile '{profile_axis.selected()}'.\n"
            f"  It passes no vol20, so the participation cap could not be applied "
            f"even though the profile asks for it, and the result would be a "
            f"research measurement wearing a '{profile_axis.selected()}' label.\n"
            f"  Either run it without --profile, or give it the vol20 that "
            f"backtest_exposure needs and drop this declaration.")
    return profile_axis.PROFILES[profile_axis.DEFAULT]["participation_cap"]


# ---------------------------------------------------------------------------
# A NON-RESEARCH PROFILE IS UNGATED, AND MUST SAY SO WHEREVER IT PUBLISHES
# ---------------------------------------------------------------------------
# No gate cell covers the tradeable profile, so a tradeable run that completes has
# not been verified. run.py banners this notice at the start and end of a
# non-default-profile run and it is written into the run's params JSON.
UNGATED_NOTICE = (
    "UNGATED: no gate cell covers this profile. It completes end to end, which is "
    "not the same as being verified -- STEP 16 and STEP 17 first ran under it on "
    "2026-09-16 and nothing replays what they produce. Do not publish these "
    "numbers as checked."
)

# Whether the cap bound on a run depends on the cap value, capital, universe and
# data; at cap=1.00 it often binds on no fill, and the tradeable artefacts then equal
# their research twins. Do not store a claim about it: cap_report counts it from
# the run's own daily_skipped artefacts.


def cap_report(cells):
    """What the participation cap actually did, read from this run's artefacts.

    `cells` is an iterable of (universe_tag, arm_name). Returns a list of lines.

    Every number is counted from the daily_skipped_<artefact_tag>.csv this run
    wrote. A cell whose artefact is absent is reported absent, not inert.
    """
    import csv
    from pathlib import Path
    from settings import REGISTRY

    if profile_axis.is_default():
        return []
    out, total, unread = [], 0, 0
    # The file name must come from the writer's rule, backtest_runs.artefact_tag,
    # so every axis (tax, cadence, ...) is in it, not only the profile.
    import sys as _sys
    _res = str(Path(__file__).resolve().parent / "results")
    if _res not in _sys.path:
        _sys.path.insert(0, _res)
    import backtest_runs as audit_step
    for tag, arm in cells:
        f = (Path(REGISTRY[tag].metrics_dir)
             / f"daily_skipped_{audit_step.artefact_tag(REGISTRY[tag], arm)}.csv")
        if not f.exists():
            out.append(f"    {tag} {arm}: daily_skipped artefact not written "
                       f"({f.name}) -- NOT MEASURED, not inert")
            unread += 1
            continue
        n = sum(1 for r in csv.DictReader(f.open(newline=""))
                if r["reason"].strip().lower() == "participation cap")
        total += n
        out.append(f"    {tag} {arm}: {n} fill(s) capped"
                   f"{'' if n else '  -- cap inert on this cell, this run'}")
    head = (f" PARTICIPATION CAP, COUNTED FROM THIS RUN'S OWN daily_skipped: "
            f"{total} capped fill(s) across {len(out) - unread} cell(s)"
            + (f", {unread} NOT MEASURED" if unread else ""))
    return [head] + out


def gate_status():
    """The gate caveat for this run's profile, or None when it is gated.

    `research` is the profile every gate cell uses and every document compares
    against, so it returns None and nothing is added to a research artefact -- the
    byte-identical gate depends on that.
    """
    return None if profile_axis.is_default() else (
        f"{UNGATED_NOTICE} THE CAP'S EFFECT ON THIS RUN IS NOT ASSERTED HERE: it "
        f"is counted from this run's own daily_skipped artefacts and printed in "
        f"the closing banner. No stored sentence in this file says whether the cap "
        f"bound, because one used to and it was wrong about six runs on "
        f"2026-09-22.")


# ======================================================================================
# CAPACITY
# ======================================================================================
# Can the universe absorb the orders a run sent? Measured after a run from its own
# artefacts and the universe's raw price files; it changes no results file. run.py
# prints it into run.log and RUN.txt, and dashboard.py puts it in each run's
# "capacity" block.
#
#     order % ADV   each buy fill's value (qty x fill price) as a percent of the
#                   stock's average traded value (close x volume) over the 20
#                   sessions before the fill, from the raw price files, counting
#                   NSE rows only (exchange == NSE) and averaging over the NSE rows
#                   inside those 20 sessions
#     not measurable  a buy fill with no NSE row in its 20 sessions; never estimated,
#                   counted and shown as a number and a share of the buy fills
#     unfilled cap  the buy value the participation cap left unfilled, as a percent of
#                   the buy value wanted: for each "participation cap" BUY row of
#                   daily_skipped, (wanted - capped) shares at that day's close, over
#                   that plus every buy fill's value
#
# NSE rows only because the supplier's price files mix NSE and BSE rows, and a BSE
# row's volume is BSE's alone. The engine, the participation cap and the model
# features still read every row.
#
# A WARNING is given when any threshold below is passed. They say when the run's
# fills are large next to what the stock trades, which no profile prices in full: the
# research profile has no cap and no impact, and the tradeable profile's cap allows a
# whole day's median volume at impact k 0.

P95_PCT_ADV = 10.0         # 95th-percentile buy fill, percent of 20-day average traded value
MAX_PCT_ADV = 25.0         # any single buy fill
UNFILLED_CAP_PCT = 5.0     # buy value the participation cap left unfilled


def _capacity_raw(raw_dir, sym, cache):
    """(close, average traded value over the 20 sessions before each date) for one
    symbol, as Series indexed by date; None when the file is absent. The traded
    value counts NSE rows only and is averaged over the NSE rows among those 20
    sessions; it is missing when there is none. A file with no exchange column has
    no NSE row. The close is every row's."""
    key = (str(raw_dir), sym)
    if key not in cache:
        import market_data
        import settings
        f = Path(raw_dir) / f"{sym}.csv"
        if not f.exists():
            cache[key] = None
        else:
            d = market_data.read_price_csv(f).set_index("date").sort_index()
            nse = (d["exchange"] == "NSE") if "exchange" in d.columns else False
            tv = (d["close"] * d["volume"]).where(nse)
            cache[key] = (d["close"], tv.rolling(20, min_periods=1).mean().shift(1))
    return cache[key]


def _capacity_pct(values, q):
    """The q-quantile (0..1) of a sorted list, by linear interpolation; None if empty."""
    if not values:
        return None
    pos = (len(values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def capacity_measure(costs, skipped, raw_dir, cache=None):
    """The capacity figures of one run. `costs` is its COSTS_<tag>.csv and `skipped`
    its daily_skipped_<tag>.csv, as DataFrames with dates parsed; `raw_dir` is the
    universe's raw price directory. `cache` may be shared across runs of one call."""
    import pandas as pd
    cache = {} if cache is None else cache
    buys = costs[costs["side"] == "BUY"]
    pct, filled = [], 0.0
    for r in buys.itertuples(index=False):
        v = float(r.qty) * float(r.fill_price)
        filled += v
        s = _capacity_raw(raw_dir, r.symbol, cache)
        adv = s[1].get(pd.Timestamp(r.date), float("nan")) if s is not None else float("nan")
        if adv == adv and adv > 0:
            pct.append(v / adv * 100)
    unfilled = 0.0
    if skipped is not None and len(skipped):
        rows = skipped[(skipped["reason"] == "participation cap") & (skipped["side"] == "BUY")]
        for r in rows.itertuples(index=False):
            m = re.search(r"wanted ([\d,]+) sh, capped to ([\d,]+)", str(r.detail))
            s = _capacity_raw(raw_dir, r.symbol, cache)
            if m is None or s is None:
                continue
            w, q = (float(x.replace(",", "")) for x in m.groups())
            close = s[0].asof(pd.Timestamp(r.date))
            if close == close:
                unfilled += (w - q) * float(close)
    pct.sort()
    n_out = len(buys) - len(pct)
    out = {"buy_fills": len(buys), "measured_fills": len(pct),
           "not_measurable_fills": n_out,
           "not_measurable_pct": n_out / len(buys) * 100 if len(buys) else 0.0,
           "median_pct_adv": _capacity_pct(pct, 0.5), "p95_pct_adv": _capacity_pct(pct, 0.95),
           "max_pct_adv": pct[-1] if pct else None,
           "unfilled_cap_pct": unfilled / (filled + unfilled) * 100 if filled + unfilled else 0.0}
    out["warning"] = capacity_warning(out)
    return out


def capacity_warning(m):
    """The reasons a run passes a threshold, as one sentence, or None."""
    why = []
    if m["p95_pct_adv"] is not None and m["p95_pct_adv"] > P95_PCT_ADV:
        why.append(f"95th-percentile buy fill {m['p95_pct_adv']:.1f}% of 20-day average traded "
                   f"value (limit {P95_PCT_ADV:g}%)")
    if m["max_pct_adv"] is not None and m["max_pct_adv"] > MAX_PCT_ADV:
        why.append(f"largest buy fill {m['max_pct_adv']:.1f}% (limit {MAX_PCT_ADV:g}%)")
    if m["unfilled_cap_pct"] > UNFILLED_CAP_PCT:
        why.append(f"participation cap left {m['unfilled_cap_pct']:.1f}% of buy value unfilled "
                   f"(limit {UNFILLED_CAP_PCT:g}%)")
    return "; ".join(why) if why else None


def capacity_lines(name, m):
    """The run.log and RUN.txt lines for one universe and arm."""
    f = lambda x: "n/a" if x is None else f"{x:.2f}%"
    out = [f"capacity  : {name}: {m['buy_fills']:,} buy fills, of 20-day average traded value "
           f"(NSE rows only) median {f(m['median_pct_adv'])}, 95th percentile "
           f"{f(m['p95_pct_adv'])}, largest {f(m['max_pct_adv'])}; "
           f"{m['not_measurable_fills']:,} not measurable ({m['not_measurable_pct']:.1f}%, no NSE "
           f"row in their 20 sessions); cap left {m['unfilled_cap_pct']:.2f}% of buy value unfilled"]
    if m["warning"]:
        out.append(f"CAPACITY WARNING: {name}: {m['warning']}. The universe may not absorb orders "
                   f"of this size; the return is not reliable at this capital.")
    return out


if __name__ == "__main__":
    _selftest()

    print("=" * 84)
    print(f"SPEC_LOCK {SPEC_LOCK['version']} | rates effective {SPEC_LOCK['rates_effective']} "
          f"| verified {SPEC_LOCK['verified_on']}")
    print("=" * 84, "\n")

    demo = compute_roundtrip(Broker.ZERODHA, Segment.EQUITY, Product.DELIVERY,
                             2800, 2850, 10, Exchange.NSE)
    print(demo["buy"], "\n")
    print(demo["sell"], "\n")
    print(f"  Round-trip charges : Rs {demo['total_charges']:,.2f}")
    print(f"  Net P&L after costs: Rs {demo['net_pnl']:,.2f}")
