#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Prop-Firm Drawdown & Daily Loss Simulator
=========================================

An open-source educational tool by PURPLEDGE TECHNOLOGIES LTD (PurplEdge)
https://purpledge.io  |  MIT License

Educational & analytical math tool only — not investment advice, investment
marketing, or portfolio management.
כלי חישוב לימודי ואנליטי בלבד — אינו מהווה ייעוץ השקעות, שיווק השקעות או ניהול תיקי השקעות.

What it does
------------
Simulates how three common evaluation-account drawdown models react to the
same sequence of trades:

* ``static``   – the floor is fixed at ``starting_balance - max_drawdown``.
* ``eod``      – End-of-Day trailing: the floor trails the highest *closing*
                 balance of each session.
* ``intraday`` – Intraday trailing: the floor trails the highest equity seen at
                 any moment, including unrealized open-trade highs (``mfe``).

An optional Daily Loss Limit (DLL) is evaluated per session against the
balance at the start of that session. An optional ``trail_lock`` caps how high
a trailing floor may rise (many rule sets stop trailing at the starting
balance).

Conventions (documented so results are reproducible)
----------------------------------------------------
* All money math uses :class:`decimal.Decimal` – no binary float drift.
* Touching a limit counts as a breach (``equity <= floor``).
* Within one trade the order is conservative: the favorable excursion (``mfe``)
  is applied first (which can raise an intraday trailing floor), then the
  adverse excursion (``mae``, if > 0) is tested, then the closing P&L.
* If a breach happens on an excursion, the account is treated as flattened at
  that equity (balance = the low reached).
* The simulation stops at the first breach.

Only the Python 3 standard library is used.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Dict, Iterable, List, Optional, Sequence, Union

__version__ = "1.0.0"
__author__ = "PURPLEDGE TECHNOLOGIES LTD"
__license__ = "MIT"

DISCLAIMER_EN = (
    "Educational & analytical math tool only — not investment advice, "
    "investment marketing, or portfolio management."
)
DISCLAIMER_HE = (
    "כלי חישוב לימודי ואנליטי בלבד — אינו מהווה ייעוץ השקעות, "
    "שיווק השקעות או ניהול תיקי השקעות."
)

STATIC = "static"
EOD = "eod"
INTRADAY = "intraday"
DRAWDOWN_TYPES = (STATIC, EOD, INTRADAY)

REASON_MAX_DRAWDOWN = "max_drawdown"
REASON_DAILY_LOSS = "daily_loss"

Number = Union[Decimal, int, str, float]
ZERO = Decimal("0")
MAX_INPUT = Decimal("1e12")  # absurdly large inputs are rejected


def to_decimal(value: Number, name: str = "value") -> Decimal:
    """Convert ``value`` to a finite Decimal.

    Floats are converted through ``repr`` so ``0.1`` becomes ``Decimal('0.1')``
    rather than its binary approximation.
    """
    if isinstance(value, bool):
        raise TypeError(f"{name}: booleans are not numbers here")
    try:
        if isinstance(value, Decimal):
            result = value
        elif isinstance(value, int):
            result = Decimal(value)
        elif isinstance(value, float):
            result = Decimal(repr(value))
        elif isinstance(value, str):
            result = Decimal(value.strip().replace(",", "").replace("$", ""))
        else:
            raise TypeError(f"{name}: unsupported type {type(value).__name__}")
    except InvalidOperation as exc:
        raise ValueError(f"{name}: cannot parse {value!r} as a number") from exc
    if not result.is_finite():
        raise ValueError(f"{name}: must be finite, got {value!r}")
    if abs(result) > MAX_INPUT:
        raise ValueError(f"{name}: magnitude must be <= 1e12, got {value!r}")
    return result


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AccountRules:
    """Evaluation-account rule set."""

    starting_balance: Number
    max_drawdown: Number
    drawdown_type: str = EOD
    daily_loss_limit: Optional[Number] = None
    trail_lock: Optional[Number] = None
    name: str = ""

    def __post_init__(self) -> None:
        sb = to_decimal(self.starting_balance, "starting_balance")
        dd = to_decimal(self.max_drawdown, "max_drawdown")
        if sb <= 0:
            raise ValueError("starting_balance must be > 0")
        if dd <= 0:
            raise ValueError("max_drawdown must be > 0")
        if dd >= sb:
            raise ValueError("max_drawdown must be smaller than starting_balance")
        dtype = str(self.drawdown_type).strip().lower()
        if dtype not in DRAWDOWN_TYPES:
            raise ValueError(f"drawdown_type must be one of {DRAWDOWN_TYPES}")
        dll = None
        if self.daily_loss_limit is not None:
            dll = to_decimal(self.daily_loss_limit, "daily_loss_limit")
            if dll <= 0:
                raise ValueError("daily_loss_limit must be > 0 (or None)")
        lock = None
        if self.trail_lock is not None:
            lock = to_decimal(self.trail_lock, "trail_lock")
            if lock < sb - dd:
                raise ValueError("trail_lock cannot be below the initial floor")
        object.__setattr__(self, "starting_balance", sb)
        object.__setattr__(self, "max_drawdown", dd)
        object.__setattr__(self, "drawdown_type", dtype)
        object.__setattr__(self, "daily_loss_limit", dll)
        object.__setattr__(self, "trail_lock", lock)

    @property
    def initial_floor(self) -> Decimal:
        return self.starting_balance - self.max_drawdown

    def floor_for_peak(self, peak: Decimal) -> Decimal:
        """Drawdown floor implied by a given high-water mark."""
        if self.drawdown_type == STATIC:
            return self.initial_floor
        floor = peak - self.max_drawdown
        if self.trail_lock is not None and floor > self.trail_lock:
            floor = self.trail_lock
        return max(floor, self.initial_floor)


@dataclass(frozen=True)
class Trade:
    """One closed trade.

    ``pnl`` – realized result (net of costs). ``day`` – session number
    (non-decreasing). ``mfe`` / ``mae`` – optional maximum favorable / adverse
    excursion magnitudes (>= 0) reached while the trade was open.
    """

    pnl: Number
    day: int = 1
    mfe: Number = 0
    mae: Number = 0

    def __post_init__(self) -> None:
        pnl = to_decimal(self.pnl, "pnl")
        mfe = to_decimal(self.mfe, "mfe")
        mae = to_decimal(self.mae, "mae")
        if mfe < 0 or mae < 0:
            raise ValueError("mfe and mae are magnitudes and must be >= 0")
        if isinstance(self.day, bool) or not isinstance(self.day, int) or self.day < 1:
            raise ValueError("day must be an integer >= 1")
        object.__setattr__(self, "pnl", pnl)
        object.__setattr__(self, "mfe", mfe)
        object.__setattr__(self, "mae", mae)

    @property
    def high(self) -> Decimal:
        """Best open-trade P&L reached (never below the close or zero)."""
        return max(self.mfe, self.pnl, ZERO)

    @property
    def low(self) -> Decimal:
        """Worst open-trade P&L magnitude reached (>= 0)."""
        return max(self.mae, -self.pnl, ZERO)


@dataclass
class StepRecord:
    step: int
    day: int
    pnl: Decimal
    balance: Decimal
    low_equity: Decimal
    peak: Decimal
    floor: Decimal
    day_pnl: Decimal
    daily_floor: Optional[Decimal]
    drawdown_buffer: Decimal
    daily_buffer: Optional[Decimal]
    buffer: Decimal
    breached: bool = False
    reason: Optional[str] = None


@dataclass
class SimulationResult:
    rules: AccountRules
    steps: List[StepRecord] = field(default_factory=list)
    breached: bool = False
    breach_step: Optional[int] = None
    breach_day: Optional[int] = None
    breach_reason: Optional[str] = None
    final_balance: Decimal = ZERO
    peak_equity: Decimal = ZERO
    final_floor: Decimal = ZERO
    remaining_drawdown_buffer: Decimal = ZERO
    remaining_buffer: Decimal = ZERO
    max_drawdown_from_peak: Decimal = ZERO

    @property
    def floor_progression(self) -> List[Decimal]:
        """Floor after each step (index 0 = before any trade)."""
        return [self.rules.initial_floor] + [s.floor for s in self.steps]

    @property
    def equity_curve(self) -> List[Decimal]:
        return [self.rules.starting_balance] + [s.balance for s in self.steps]

    def to_dict(self) -> Dict[str, object]:
        def fmt(v):
            return None if v is None else str(v)

        return {
            "rules": {
                "name": self.rules.name,
                "starting_balance": fmt(self.rules.starting_balance),
                "max_drawdown": fmt(self.rules.max_drawdown),
                "drawdown_type": self.rules.drawdown_type,
                "daily_loss_limit": fmt(self.rules.daily_loss_limit),
                "trail_lock": fmt(self.rules.trail_lock),
            },
            "breached": self.breached,
            "breach_step": self.breach_step,
            "breach_day": self.breach_day,
            "breach_reason": self.breach_reason,
            "final_balance": fmt(self.final_balance),
            "peak_equity": fmt(self.peak_equity),
            "final_floor": fmt(self.final_floor),
            "remaining_drawdown_buffer": fmt(self.remaining_drawdown_buffer),
            "remaining_buffer": fmt(self.remaining_buffer),
            "max_drawdown_from_peak": fmt(self.max_drawdown_from_peak),
            "floor_progression": [fmt(f) for f in self.floor_progression],
            "steps": [
                {
                    "step": s.step,
                    "day": s.day,
                    "pnl": fmt(s.pnl),
                    "balance": fmt(s.balance),
                    "low_equity": fmt(s.low_equity),
                    "peak": fmt(s.peak),
                    "floor": fmt(s.floor),
                    "day_pnl": fmt(s.day_pnl),
                    "daily_floor": fmt(s.daily_floor),
                    "drawdown_buffer": fmt(s.drawdown_buffer),
                    "daily_buffer": fmt(s.daily_buffer),
                    "buffer": fmt(s.buffer),
                    "breached": s.breached,
                    "reason": s.reason,
                }
                for s in self.steps
            ],
            "disclaimer_en": DISCLAIMER_EN,
            "disclaimer_he": DISCLAIMER_HE,
        }


# --------------------------------------------------------------------------- #
# Core simulation
# --------------------------------------------------------------------------- #
def _coerce_trades(trades: Iterable[Union[Trade, Number]]) -> List[Trade]:
    out: List[Trade] = []
    for t in trades:
        out.append(t if isinstance(t, Trade) else Trade(pnl=t))
    return out


def simulate(rules: AccountRules, trades: Iterable[Union[Trade, Number]]) -> SimulationResult:
    """Run ``trades`` through ``rules`` and return a :class:`SimulationResult`."""
    seq = _coerce_trades(trades)
    dll = rules.daily_loss_limit
    balance = rules.starting_balance
    peak = rules.starting_balance
    floor = rules.floor_for_peak(peak)
    day_start = balance
    current_day: Optional[int] = None
    max_dd_from_peak = ZERO
    hwm = rules.starting_balance
    result = SimulationResult(rules=rules)

    for index, trade in enumerate(seq, start=1):
        if current_day is None:
            current_day = trade.day
        elif trade.day < current_day:
            raise ValueError(f"trade {index}: day {trade.day} is before day {current_day}")
        elif trade.day > current_day:
            # Session close of the previous day.
            if rules.drawdown_type == EOD and balance > peak:
                peak = balance
                floor = rules.floor_for_peak(peak)
            day_start = balance
            current_day = trade.day

        open_balance = balance
        daily_floor = (day_start - dll) if dll is not None else None
        reason: Optional[str] = None

        # 1) Favorable excursion first (conservative for intraday trailing).
        if rules.drawdown_type == INTRADAY:
            high_equity = open_balance + trade.high
            if high_equity > peak:
                peak = high_equity
                floor = rules.floor_for_peak(peak)
            hwm = max(hwm, high_equity)
        else:
            hwm = max(hwm, open_balance)

        # 2) Adverse excursion (only when the trade actually went below entry).
        low_equity = open_balance - trade.low
        if trade.low > 0:
            max_dd_from_peak = max(max_dd_from_peak, hwm - low_equity)
            if low_equity <= floor:
                reason = REASON_MAX_DRAWDOWN
            elif daily_floor is not None and low_equity <= daily_floor:
                reason = REASON_DAILY_LOSS

        if reason is not None:
            balance = low_equity
        else:
            # 3) Close.
            balance = open_balance + trade.pnl
            if balance <= floor:
                reason = REASON_MAX_DRAWDOWN
            elif daily_floor is not None and balance <= daily_floor:
                reason = REASON_DAILY_LOSS
            if reason is None and rules.drawdown_type == INTRADAY and balance > peak:
                peak = balance
                floor = rules.floor_for_peak(peak)
            hwm = max(hwm, balance)
            max_dd_from_peak = max(max_dd_from_peak, hwm - balance)

        dd_buffer = max(balance - floor, ZERO)
        daily_buffer = max(balance - daily_floor, ZERO) if daily_floor is not None else None
        buffer = dd_buffer if daily_buffer is None else min(dd_buffer, daily_buffer)
        if reason is not None:
            dd_buffer = ZERO if reason == REASON_MAX_DRAWDOWN else dd_buffer
            buffer = ZERO

        result.steps.append(
            StepRecord(
                step=index,
                day=trade.day,
                pnl=trade.pnl,
                balance=balance,
                low_equity=low_equity,
                peak=peak,
                floor=floor,
                day_pnl=balance - day_start,
                daily_floor=daily_floor,
                drawdown_buffer=dd_buffer,
                daily_buffer=daily_buffer,
                buffer=buffer,
                breached=reason is not None,
                reason=reason,
            )
        )
        if reason is not None:
            result.breached = True
            result.breach_step = index
            result.breach_day = trade.day
            result.breach_reason = reason
            break

    # Final session close (EOD trailing ratchets on the last close too).
    if not result.breached and seq and rules.drawdown_type == EOD and balance > peak:
        peak = balance
        floor = rules.floor_for_peak(peak)

    result.final_balance = balance
    result.peak_equity = hwm
    result.final_floor = floor
    result.max_drawdown_from_peak = max_dd_from_peak
    if result.breached:
        result.remaining_drawdown_buffer = max(balance - floor, ZERO)
        result.remaining_buffer = ZERO
    else:
        result.remaining_drawdown_buffer = balance - floor
        # Next trade assumed to start a fresh session (full DLL available).
        result.remaining_buffer = (
            result.remaining_drawdown_buffer
            if dll is None
            else min(result.remaining_drawdown_buffer, dll)
        )
    return result


def compare_models(
    starting_balance: Number,
    max_drawdown: Number,
    trades: Sequence[Union[Trade, Number]],
    daily_loss_limit: Optional[Number] = None,
    trail_lock: Optional[Number] = None,
) -> Dict[str, SimulationResult]:
    """Run the same trades through static, EOD and intraday rule sets."""
    seq = _coerce_trades(trades)
    return {
        dtype: simulate(
            AccountRules(starting_balance, max_drawdown, dtype, daily_loss_limit, trail_lock),
            seq,
        )
        for dtype in DRAWDOWN_TYPES
    }


# --------------------------------------------------------------------------- #
# Risk budget per trade
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RiskBudget:
    ticks: int
    dollars_per_trade: Decimal
    dollars_per_contract: Decimal
    budget_per_loss: Decimal


def max_safe_risk(
    buffer: Number,
    tick_value: Number,
    contracts: int = 1,
    losses_to_survive: int = 1,
    cost_per_contract: Number = 0,
) -> RiskBudget:
    """Largest whole-tick stop that keeps equity strictly above the floor.

    The buffer is split evenly across ``losses_to_survive`` consecutive full
    losses. Because touching the floor is a breach, the result is the largest
    tick count whose loss is *strictly less* than the per-loss budget.
    ``cost_per_contract`` (commission + fees, round turn) is deducted first.
    """
    buf = to_decimal(buffer, "buffer")
    tv = to_decimal(tick_value, "tick_value")
    cost = to_decimal(cost_per_contract, "cost_per_contract")
    if tv <= 0:
        raise ValueError("tick_value must be > 0")
    if cost < 0:
        raise ValueError("cost_per_contract must be >= 0")
    for nm, v in (("contracts", contracts), ("losses_to_survive", losses_to_survive)):
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError(f"{nm} must be an integer >= 1")
    if buf <= 0:
        return RiskBudget(0, ZERO, ZERO, max(buf, ZERO))
    per_loss = buf / Decimal(losses_to_survive)
    per_contract = per_loss / Decimal(contracts) - cost
    if per_contract <= 0:
        return RiskBudget(0, ZERO, ZERO, per_loss)
    ticks = int((per_contract / tv).to_integral_value(rounding=ROUND_CEILING)) - 1
    ticks = max(ticks, 0)
    per_contract_risk = Decimal(ticks) * tv
    return RiskBudget(
        ticks=ticks,
        dollars_per_trade=per_contract_risk * Decimal(contracts),
        dollars_per_contract=per_contract_risk,
        budget_per_loss=per_loss,
    )


# --------------------------------------------------------------------------- #
# Presets (illustrative, editable — not tied to any specific provider)
# --------------------------------------------------------------------------- #
PRESETS: Dict[str, Dict[str, object]] = {
    "50K": {"starting_balance": "50000", "max_drawdown": "2000",
            "daily_loss_limit": "1000", "trail_lock": "50000"},
    "100K": {"starting_balance": "100000", "max_drawdown": "3000",
             "daily_loss_limit": "2000", "trail_lock": "100000"},
    "150K": {"starting_balance": "150000", "max_drawdown": "4500",
             "daily_loss_limit": "3000", "trail_lock": "150000"},
}

# Tick values in USD per contract (standard CME specifications).
TICK_VALUES: Dict[str, Decimal] = {
    "ES": Decimal("12.50"), "MES": Decimal("1.25"),
    "NQ": Decimal("5.00"), "MNQ": Decimal("0.50"),
    "YM": Decimal("5.00"), "MYM": Decimal("0.50"),
    "RTY": Decimal("5.00"), "M2K": Decimal("0.50"),
    "CL": Decimal("10.00"), "MCL": Decimal("1.00"),
    "GC": Decimal("10.00"), "MGC": Decimal("1.00"),
}


def preset_rules(name: str, drawdown_type: str = EOD) -> AccountRules:
    key = name.strip().upper()
    if key not in PRESETS:
        raise KeyError(f"unknown preset {name!r}; choose from {sorted(PRESETS)}")
    p = PRESETS[key]
    return AccountRules(
        starting_balance=p["starting_balance"],
        max_drawdown=p["max_drawdown"],
        drawdown_type=drawdown_type,
        daily_loss_limit=p["daily_loss_limit"],
        trail_lock=p["trail_lock"],
        name=key,
    )


def parse_sequence(text: str) -> List[Trade]:
    """Parse ``"500,-200;300:450:100"`` into trades.

    ``;`` or a newline starts a new session (day). Each comma-separated token
    is ``pnl`` or ``pnl:mfe:mae``.
    """
    trades: List[Trade] = []
    sessions = [s for s in text.replace("\r", "").replace("\n", ";").split(";")]
    day = 0
    for session in sessions:
        tokens = [t.strip() for t in session.split(",") if t.strip()]
        if not tokens:
            continue
        day += 1
        for tok in tokens:
            parts = [p.strip() for p in tok.split(":")]
            if len(parts) > 3:
                raise ValueError(f"bad token {tok!r}; use pnl or pnl:mfe:mae")
            pnl = parts[0]
            mfe = parts[1] if len(parts) > 1 and parts[1] else "0"
            mae = parts[2] if len(parts) > 2 and parts[2] else "0"
            trades.append(Trade(pnl=pnl, day=day, mfe=mfe, mae=mae))
    return trades


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _format_table(res: SimulationResult) -> str:
    head = f"{'#':>3} {'day':>3} {'pnl':>10} {'balance':>12} {'peak':>12} {'floor':>12} {'buffer':>10}  status"
    lines = [head, "-" * len(head)]
    for s in res.steps:
        status = f"BREACH ({s.reason})" if s.breached else "ok"
        lines.append(
            f"{s.step:>3} {s.day:>3} {s.pnl:>10} {s.balance:>12} {s.peak:>12} "
            f"{s.floor:>12} {s.buffer:>10}  {status}"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Prop-Firm Drawdown & Daily Loss Simulator (PurplEdge, MIT). " + DISCLAIMER_EN
    )
    ap.add_argument("--preset", choices=sorted(PRESETS), help="illustrative account preset")
    ap.add_argument("--balance", help="starting balance")
    ap.add_argument("--max-dd", help="max drawdown amount")
    ap.add_argument("--dll", help="daily loss limit (omit for none)")
    ap.add_argument("--lock", help="trail lock level (floor stops rising here)")
    ap.add_argument("--type", default="compare", choices=list(DRAWDOWN_TYPES) + ["compare"])
    ap.add_argument("--sequence", default="600,-250;400:900:0,-700;1200:1600:300,-500;350,-900:0:200;-600",
                    help="trades: ',' between trades, ';' between days, token pnl[:mfe:mae]")
    ap.add_argument("--instrument", default="MNQ", choices=sorted(TICK_VALUES))
    ap.add_argument("--contracts", type=int, default=1)
    ap.add_argument("--losses", type=int, default=3, help="consecutive full losses to survive")
    ap.add_argument("--json", action="store_true", help="print JSON instead of tables")
    args = ap.parse_args(argv)

    base = dict(PRESETS[args.preset]) if args.preset else dict(PRESETS["50K"])
    if args.balance:
        base["starting_balance"] = args.balance
    if args.max_dd:
        base["max_drawdown"] = args.max_dd
    if args.dll is not None:
        base["daily_loss_limit"] = args.dll or None
    if args.lock is not None:
        base["trail_lock"] = args.lock or None

    trades = parse_sequence(args.sequence)
    types = DRAWDOWN_TYPES if args.type == "compare" else (args.type,)
    output = {}
    for dtype in types:
        rules = AccountRules(base["starting_balance"], base["max_drawdown"], dtype,
                             base.get("daily_loss_limit"), base.get("trail_lock"),
                             name=args.preset or "custom")
        res = simulate(rules, trades)
        risk = max_safe_risk(res.remaining_buffer, TICK_VALUES[args.instrument],
                             args.contracts, args.losses)
        output[dtype] = (res, risk)

    if args.json:
        payload = {}
        for dtype, (res, risk) in output.items():
            d = res.to_dict()
            d["max_safe_risk"] = {"instrument": args.instrument, "contracts": args.contracts,
                                  "losses_to_survive": args.losses, "ticks": risk.ticks,
                                  "dollars_per_trade": str(risk.dollars_per_trade)}
            payload[dtype] = d
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    for dtype, (res, risk) in output.items():
        print(f"\n=== {dtype.upper()} ===")
        print(_format_table(res))
        print(f"final balance {res.final_balance} | peak {res.peak_equity} | "
              f"floor {res.final_floor} | remaining buffer {res.remaining_buffer}")
        if res.breached:
            print(f"BREACHED at step {res.breach_step} (day {res.breach_day}, {res.breach_reason})")
        print(f"max risk/trade to survive {args.losses} full losses on {args.contracts}x "
              f"{args.instrument}: {risk.ticks} ticks = ${risk.dollars_per_trade}")
    print("\n" + DISCLAIMER_EN)
    print(DISCLAIMER_HE)
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
    sys.exit(main())
