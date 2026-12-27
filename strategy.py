"""Pure strategy logic for Lyun Theta Options.

Defined-risk premium selling on Deribit crypto options (BTC_USDC /
ETH_USDC, quoted live on Deribit's public API; predicted.gg serves no
quotes and fills against its own book). The book is a small set of
iron condors: short ~0.16-0.26 delta put and call, long wings one
width further out, so every structure has a hard max loss known at
entry. MPPM(gamma=10) over five NYSE-day splits punishes variance
far harder than it rewards mean return, so total defined risk is
capped near 2% of the $100k paper equity, entries are tranched, and
each condor is closed at +40% of credit, -1.6x credit, a touched
short strike, or before expiry -- theta is harvested in small,
steady clips instead of being held for the last cent into gamma.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

UNDERLYINGS = ("BTC_USDC", "ETH_USDC")
# Per-underlying venue steps on predicted.gg (verified live).
STEPS = {"BTC_USDC": {"qty": 0.01, "min_qty": 0.01, "price": 5.0},
         "ETH_USDC": {"qty": 0.1, "min_qty": 0.1, "price": 0.2}}
MAX_CONDORS = 5
MAX_RISK_FRAC = 0.022          # total defined max loss / equity
CONDOR_RISK_FRAC = 0.0055      # per-condor defined max loss / equity
SHORT_DELTA = (0.16, 0.26)     # target |delta| band for short legs
WING_WIDTH_FRAC = 0.04         # wing width as a fraction of spot
MIN_CREDIT_FRAC = 0.11        # net credit / wing width, per side
MAX_SPREAD_FRAC = 0.105         # (ask-bid)/mid cap on short legs
DTE_MIN, DTE_MAX = 1.6, 12.0    # entry window, days to expiry
CLOSE_DTE = 0.9                # never hold into expiry gamma
TAKE_PROFIT = 0.40             # fraction of credit captured
STOP_MULT = 1.6                # close at this multiple of credit lost
DAY_STOP = -0.0035             # portfolio day stop, flatten + lock
DAY_LOCK = 0.0030              # portfolio day profit lock, flatten
TRANCHE_HOURS = 6              # stagger new condors


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_delta(spot, strike, years, iv, kind):
    """Black-Scholes delta (r=0); iv as a fraction, kind 'C'/'P'."""
    if spot <= 0 or strike <= 0 or years <= 0 or iv <= 0:
        return 0.0
    d1 = (math.log(spot / strike) + 0.5 * iv * iv * years) / (
        iv * math.sqrt(years))
    return norm_cdf(d1) if kind == "C" else norm_cdf(d1) - 1.0


def parse_symbol(symbol):
    """BTC_USDC-1JAN27-50000-C -> (underlying, expiry_date, strike, kind)."""
    parts = symbol.split("-")
    if len(parts) != 4:
        return None
    underlying, exp, strike, kind = parts
    try:
        expiry = datetime.strptime(exp, "%d%b%y").date()
        strike = float(strike.replace("d", "."))
    except ValueError:
        return None
    if kind not in ("C", "P"):
        return None
    return underlying, expiry, strike, kind


def dte(expiry, now):
    """Days until Deribit expiry (08:00 UTC on the expiry date)."""
    exp_dt = datetime(expiry.year, expiry.month, expiry.day, 8,
                      tzinfo=timezone.utc)
    return (exp_dt - now).total_seconds() / 86400.0


def round_qty(underlying, qty):
    step = STEPS[underlying]["qty"]
    q = math.floor(qty / step + 1e-9) * step
    return round(q, 8)


def round_price(underlying, price, side):
    """Round a limit to the venue increment, crossing slightly."""
    inc = STEPS[underlying]["price"]
    if side == "buy":
        return round(math.ceil(price / inc - 1e-9) * inc, 8)
    return round(max(inc, math.floor(price / inc + 1e-9) * inc), 8)


def _side(rows, spot, years, kind, width):
    """Pick (short, long) rows for one condor side, or None.

    rows: Deribit book-summary dicts for one underlying+expiry+kind
    with bid_price/ask_price/mark_iv. Short leg: |delta| closest to
    the middle of SHORT_DELTA with a tight enough spread. Long wing:
    first strike at least `width` beyond the short strike.
    """
    lo, hi = SHORT_DELTA
    target = (lo + hi) / 2.0
    cands = []
    for r in rows:
        bid, ask = r.get("bid_price"), r.get("ask_price")
        if not bid or not ask or ask <= 0:
            continue
        mid = (bid + ask) / 2.0
        if mid <= 0 or (ask - bid) / mid > MAX_SPREAD_FRAC:
            continue
        parsed = parse_symbol(r["instrument_name"])
        if not parsed:
            continue
        strike = parsed[2]
        delta = abs(bs_delta(spot, strike, years,
                             (r.get("mark_iv") or 0) / 100.0, kind))
        if lo * 0.7 <= delta <= hi * 1.35:
            cands.append((abs(delta - target), strike, r, delta))
    if not cands:
        return None
    cands.sort(key=lambda c: c[0])
    for _, strike, short, delta in cands:
        wing_strike = strike - width if kind == "P" else strike + width
        wings = []
        for r in rows:
            parsed = parse_symbol(r["instrument_name"])
            if not parsed or not r.get("ask_price"):
                continue
            k = parsed[2]
            bid, ask = r.get("bid_price"), r.get("ask_price")
            if not bid or (ask - bid) / ((ask + bid) / 2.0) > \
                    MAX_SPREAD_FRAC:
                continue  # venue refuses wide-spread option orders
            if kind == "P" and k <= wing_strike:
                wings.append((strike - k, r))
            if kind == "C" and k >= wing_strike:
                wings.append((k - strike, r))
        if not wings:
            continue
        wings.sort(key=lambda w: w[0])
        actual_width, wing = wings[0]
        if actual_width > width * 1.8:
            continue  # nearer wings unquoted: risk would balloon
        credit = short["bid_price"] - wing["ask_price"]
        if credit < MIN_CREDIT_FRAC * actual_width:
            continue
        return {"short": short, "long": wing, "width": actual_width,
                "credit": credit, "delta": delta}
    return None


def build_condor(rows, underlying, expiry, spot, now):
    """Assemble one iron condor from book-summary rows, or None."""
    years = max(dte(expiry, now), 0.01) / 365.0
    width = WING_WIDTH_FRAC * spot
    puts = [r for r in rows if r["instrument_name"].endswith("-P")]
    calls = [r for r in rows if r["instrument_name"].endswith("-C")]
    put_side = _side(puts, spot, years, "P", width)
    call_side = _side(calls, spot, years, "C", width)
    if not put_side or not call_side:
        return None
    credit = put_side["credit"] + call_side["credit"]
    # Round-trip fees are ~0.03% of spot per leg, 8 legs a condor;
    # require credit at least 3x that or fees eat the theta.
    if credit < 2.5 * 8 * 0.0003 * spot:
        return None
    max_width = max(put_side["width"], call_side["width"])
    return {"underlying": underlying, "expiry": expiry.isoformat(),
            "spot": spot, "put": put_side, "call": call_side,
            "credit_per_unit": credit,
            "max_loss_per_unit": max_width - credit}


def size_condor(condor, equity, risk_used):
    """Qty so defined max loss fits per-condor and total risk caps."""
    budget = min(CONDOR_RISK_FRAC * equity,
                 MAX_RISK_FRAC * equity - risk_used)
    if budget <= 0 or condor["max_loss_per_unit"] <= 0:
        return 0.0
    qty = round_qty(condor["underlying"],
                    budget / condor["max_loss_per_unit"])
    if qty < STEPS[condor["underlying"]]["min_qty"]:
        return 0.0
    return qty


def condor_legs(condor, qty):
    """Order legs, long wings first so risk is defined at all times."""
    legs = []
    for side in ("put", "call"):
        s = condor[side]
        legs.append({"symbol": s["long"]["instrument_name"],
                     "side": "buy", "qty": qty, "effect": "open",
                     "ref_price": s["long"]["ask_price"]})
    for side in ("put", "call"):
        s = condor[side]
        legs.append({"symbol": s["short"]["instrument_name"],
                     "side": "sell", "qty": qty, "effect": "open",
                     "ref_price": s["short"]["bid_price"]})
    return legs


def exit_reason(condor, mark_value_per_unit, spot, now):
    """mark_value_per_unit: current cost to close one unit (>=0).

    Returns a reason string or None. Profit is credit minus the
    closing cost; the stop and take-profit are set off entry credit.
    """
    credit = condor["credit_per_unit"]
    if credit <= 0:
        return "bad credit record"
    pnl = credit - mark_value_per_unit
    if pnl >= TAKE_PROFIT * credit:
        return f"take profit {pnl:.0f}/{credit:.0f}"
    if pnl <= -STOP_MULT * credit:
        return f"stop {-pnl:.0f} vs credit {credit:.0f}"
    expiry = datetime.strptime(condor["expiry"], "%Y-%m-%d").date()
    if dte(expiry, now) < CLOSE_DTE:
        return "expiry approaching"
    for side in ("put", "call"):
        short = condor[side]["short"]
        strike = parse_symbol(short["instrument_name"])[2]
        if side == "put" and spot <= strike * 1.007:
            return "put short strike touched"
        if side == "call" and spot >= strike * 0.993:
            return "call short strike touched"
    return None


def day_action(day_ret, has_positions):
    """Portfolio-level day bounds; flatten and lock the split."""
    if not has_positions:
        return None
    if day_ret <= DAY_STOP:
        return "day stop"
    if day_ret >= DAY_LOCK:
        return "day profit lock"
    return None
