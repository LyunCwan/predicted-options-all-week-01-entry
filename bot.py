"""Live runner for Lyun Theta Options (predicted-options-all-week-01).

Runs on the entrant's own machine, never in the grading sandbox.
Reads CT_API_KEY and COMMIT8 from the environment (the key is never
committed), tags every race order mf1.<commit8>.<n> with a persisted
monotonic counter, and trades options only (Deribit BTC_USDC /
ETH_USDC iron condors, asset_class "option") so the window stays
pure. The only non-option order this project ever places is the
far-below-touch BTC-USD bind order in bind.py, which never fills.

Quotes, IV and spot come from Deribit's public book summary
(predicted.gg serves no quotes); orders are marketable limits priced
off that book, long wings first on entry and short legs first on
exit, so risk is defined at every instant. State (order counter,
open condors, day lock) is persisted atomically so a restart resumes
instead of reusing a client_order_id or doubling a structure. The
book flattens for good before the 2027-01-04T21:30Z deadline.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import strategy as S

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
DERIBIT = "https://www.deribit.com/api/v2/public"
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["COMMIT8"]
STATE_FILE = os.environ.get("BOT_STATE", "bot-state.json")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "Chrome/131.0 Safari/537.36")
RACE_END = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
FINAL_FLATTEN = datetime(2027, 1, 4, 19, 30, tzinfo=timezone.utc)
INITIAL_CONDORS = 3  # 3 condors x 4 legs clears the 10-fill gate


def log(*args):
    print(datetime.now(timezone.utc).isoformat(), *args, flush=True)


def http(method, url, body=None, auth=False):
    args = ["curl", "-sS", "-m", "40", "-w", "\n%{http_code}", "-X",
            method, url, "-H", f"User-Agent: {UA}"]
    if auth:
        args += ["-H", f"Authorization: Bearer {KEY}"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "-d",
                 json.dumps(body)]
    out = subprocess.run(args, capture_output=True, text=True).stdout
    text, _, code = out.rpartition("\n")
    try:
        return int(code), json.loads(text)
    except (ValueError, json.JSONDecodeError):
        return 0, {}


class Bot:
    def __init__(self):
        if os.path.exists(STATE_FILE):
            self.state = json.load(open(STATE_FILE))
        else:
            self.state = {"n": 0, "condors": [], "day": {},
                          "last_open": 0}
        self.save()

    def save(self):
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.state, fh, indent=2)
        os.replace(tmp, STATE_FILE)

    # -- venue reads -------------------------------------------------
    def equity(self):
        _, data = http("GET", f"{API}/v1/account", auth=True)
        try:
            return float(data.get("equity"))
        except (TypeError, ValueError):
            return None

    def positions(self):
        _, data = http("GET", f"{API}/v1/positions", auth=True)
        out = {}
        for p in data.get("items", []) if isinstance(data, dict) else []:
            try:
                qty = float(p.get("qty") or 0)
            except (TypeError, ValueError):
                continue
            if qty and p.get("symbol"):
                out[p["symbol"]] = qty
        return out

    def deribit_book(self):
        """symbol -> book-summary row for BTC_USDC/ETH_USDC options."""
        _, data = http(
            "GET", f"{DERIBIT}/get_book_summary_by_currency"
                   "?currency=USDC&kind=option")
        book = {}
        for row in data.get("result", []) if isinstance(data, dict) \
                else []:
            name = row.get("instrument_name", "")
            if name.startswith(("BTC_USDC-", "ETH_USDC-")):
                book[name] = row
        return book

    # -- orders ------------------------------------------------------
    def order(self, symbol, side, qty, effect, ref_price=None):
        parsed = S.parse_symbol(symbol)
        underlying = parsed[0] if parsed else "BTC_USDC"
        qty = S.round_qty(underlying, qty)
        if qty <= 0:
            log("ORDER SKIPPED zero qty", symbol)
            return {}
        self.state["n"] += 1
        self.save()
        oid = f"mf1.{COMMIT8}.{self.state['n']}"
        body = {"client_order_id": oid, "symbol": symbol,
                "asset_class": "option", "side": side,
                "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
                "position_effect": effect, "time_in_force": "gtc"}
        if ref_price:
            # Marketable limit off the Deribit touch: cross 2% so the
            # paper fill lands, never chase beyond it.
            px = ref_price * (1.02 if side == "buy" else 0.98)
            body["type"] = "limit"
            body["limit_price"] = str(
                S.round_price(underlying, px, side))
        else:
            body["type"] = "market"
        code, data = http("POST", f"{API}/v1/orders", body, auth=True)
        order = data.get("order", data) if isinstance(data, dict) \
            else {}
        log("ORDER", oid, side, symbol, body["qty"], body["type"],
            body.get("limit_price", ""), "HTTP", code,
            order.get("status"), "filled", order.get("filled_qty"),
            (data.get("details") or {}).get("reason", "")
            if code >= 400 else "")
        return order

    def cancel_stale(self):
        _, data = http("GET", f"{API}/v1/orders?status=open", auth=True)
        for o in data.get("items", []) if isinstance(data, dict) \
                else []:
            cid = o.get("client_order_id", "")
            if cid.startswith("mf1:"):
                continue  # the bind order rests for the whole race
            http("DELETE", f"{API}/v1/orders/{o['id']}", auth=True)
            log("CANCEL stale", cid, o.get("symbol"))

    # -- condor lifecycle --------------------------------------------
    def open_condor(self, condor, qty, now):
        legs = S.condor_legs(condor, qty)
        filled = 0
        placed = []
        for leg in legs:
            order = self.order(leg["symbol"], leg["side"], leg["qty"],
                               "open", leg["ref_price"])
            if order.get("status") in ("filled", "partially_filled",
                                       "accepted"):
                filled += 1
                placed.append(leg)
            else:
                # A refused leg (e.g. venue wide-spread gate) aborts
                # the structure: unwind whatever filled so the book
                # never carries a naked short or a stray wing.
                log("CONDOR ABORT", condor["underlying"],
                    condor["expiry"], "leg refused", leg["symbol"])
                for done in reversed(placed):
                    side = "sell" if done["side"] == "buy" else "buy"
                    self.order(done["symbol"], side, qty, "close",
                               done["ref_price"])
                    time.sleep(2)
                return 0
            time.sleep(2)
        record = {
            "underlying": condor["underlying"],
            "expiry": condor["expiry"], "qty": qty,
            "credit_per_unit": condor["credit_per_unit"],
            "max_loss_per_unit": condor["max_loss_per_unit"],
            "legs": [{"symbol": leg["symbol"], "side": leg["side"]}
                     for leg in legs],
            "shorts": {side: condor[side]["short"]["instrument_name"]
                       for side in ("put", "call")},
            "opened_at": now.isoformat(), "legs_accepted": filled,
        }
        self.state["condors"].append(record)
        self.state["last_open"] = now.timestamp()
        self.save()
        log("CONDOR OPEN", condor["underlying"], condor["expiry"],
            "qty", qty, "credit/unit",
            round(condor["credit_per_unit"], 1), "maxloss",
            round(condor["max_loss_per_unit"] * qty, 1))
        return filled

    def close_condor(self, record, book, reason):
        # Buy back shorts first, then sell the wings: defined risk
        # at every step, never a naked short.
        legs = sorted(record["legs"],
                      key=lambda l: 0 if l["side"] == "sell" else 1)
        for leg in legs:
            row = book.get(leg["symbol"], {})
            ref = row.get("ask_price") if leg["side"] == "sell" \
                else row.get("bid_price")
            side = "buy" if leg["side"] == "sell" else "sell"
            self.order(leg["symbol"], side, record["qty"], "close",
                       ref)
            time.sleep(2)
        log("CONDOR CLOSE", record["underlying"], record["expiry"],
            reason)

    def condor_mark(self, record, book):
        """Executable cost to close one unit, from Deribit touches."""
        total = 0.0
        for leg in record["legs"]:
            row = book.get(leg["symbol"], {})
            if leg["side"] == "sell":      # short: buy back at ask
                px = row.get("ask_price") or row.get("mark_price")
                if not px:
                    return None
                total += px
            else:                          # long wing: sell at bid
                px = row.get("bid_price") or 0.0
                total -= px
        return max(total, 0.0)

    def spot(self, book, underlying):
        for name, row in book.items():
            if name.startswith(underlying + "-") and \
                    row.get("underlying_price"):
                return float(row["underlying_price"])
        return None

    def candidates(self, book, now):
        """(underlying, expiry, spot, rows) in the entry DTE window."""
        groups = {}
        for name, row in book.items():
            parsed = S.parse_symbol(name)
            if not parsed:
                continue
            underlying, expiry, _, _ = parsed
            groups.setdefault((underlying, expiry), []).append(row)
        out = []
        for (underlying, expiry), rows in groups.items():
            days = S.dte(expiry, now)
            if S.DTE_MIN <= days <= S.DTE_MAX:
                spot = self.spot(book, underlying)
                if spot:
                    out.append((abs(days - 4.5), underlying, expiry,
                                spot, rows))
        out.sort(key=lambda c: c[0])
        return out

    # -- main loop ---------------------------------------------------
    def tick(self, now):
        equity = self.equity()
        if not equity:
            log("tick skipped: account unavailable")
            return
        day_key = now.date().isoformat()
        day = self.state["day"]
        if day.get("date") != day_key:
            day = {"date": day_key, "start_equity": equity,
                   "locked": False}
            self.state["day"] = day
            self.save()
        book = self.deribit_book()
        pos = self.positions()
        day_ret = equity / day["start_equity"] - 1.0
        log(f"tick equity={equity:.2f} day_ret={day_ret:+.4%} "
            f"condors={len(self.state['condors'])} "
            f"positions={len(pos)} locked={day['locked']}")
        if not book:
            log("tick: Deribit book unavailable, holding")
            return
        self.cancel_stale()

        # Drop condor records whose legs are all gone (expiry/close).
        alive = []
        for record in self.state["condors"]:
            if any(leg["symbol"] in pos for leg in record["legs"]):
                alive.append(record)
            else:
                log("CONDOR GONE", record["underlying"],
                    record["expiry"])
        self.state["condors"] = alive
        self.save()

        flatten_all = None
        if now >= FINAL_FLATTEN and pos:
            flatten_all = "final flatten before deadline"
        else:
            flatten_all = S.day_action(day_ret, bool(pos))
        if flatten_all:
            for record in list(self.state["condors"]):
                self.close_condor(record, book, flatten_all)
            self.state["condors"] = []
            day["locked"] = True
            self.save()
            # Any unmanaged residual option position: close it too.
            for symbol, qty in sorted(self.positions().items()):
                if S.parse_symbol(symbol):
                    row = book.get(symbol, {})
                    side = "sell" if qty > 0 else "buy"
                    ref = row.get("bid_price") if side == "sell" \
                        else row.get("ask_price")
                    self.order(symbol, side, abs(qty), "close", ref)
            log("FLATTENED", flatten_all, "equity", self.equity())
            return
        if day["locked"]:
            return

        # Per-condor exits.
        for record in list(self.state["condors"]):
            mark = self.condor_mark(record, book)
            spot = self.spot(book, record["underlying"])
            if mark is None or not spot:
                continue
            probe = {"credit_per_unit": record["credit_per_unit"],
                     "expiry": record["expiry"],
                     "put": {"short": {"instrument_name":
                                       record["shorts"]["put"]}},
                     "call": {"short": {"instrument_name":
                                        record["shorts"]["call"]}}}
            reason = S.exit_reason(probe, mark, spot, now)
            if reason:
                self.close_condor(record, book, reason)
                self.state["condors"].remove(record)
                self.save()

        # Entries: first INITIAL_CONDORS at once, then one tranche
        # every TRANCHE_HOURS, never two on the same expiry+underlying.
        if len(self.state["condors"]) >= S.MAX_CONDORS:
            return
        due = len(self.state["condors"]) < INITIAL_CONDORS or \
            now.timestamp() - self.state["last_open"] >= \
            S.TRANCHE_HOURS * 3600
        if not due:
            return
        held = {(c["underlying"], c["expiry"])
                for c in self.state["condors"]}
        risk_used = sum(c["max_loss_per_unit"] * c["qty"]
                        for c in self.state["condors"])
        for _, underlying, expiry, spot, rows in \
                self.candidates(book, now):
            if (underlying, expiry.isoformat()) in held:
                continue
            condor = S.build_condor(rows, underlying, expiry, spot, now)
            if not condor:
                continue
            qty = S.size_condor(condor, equity, risk_used)
            if qty <= 0:
                continue
            self.open_condor(condor, qty, now)
            break  # one new condor per tick; tranches stagger entries

    def run(self):
        while True:
            now = datetime.now(timezone.utc)
            if now >= RACE_END:
                log("race window over, equity", self.equity(),
                    "positions", self.positions())
                return 0
            try:
                self.tick(now)
            except Exception as exc:  # survive API hiccups, keep racing
                log("ERR", type(exc).__name__, exc)
            time.sleep(120)


if __name__ == "__main__":
    sys.exit(Bot().run())
