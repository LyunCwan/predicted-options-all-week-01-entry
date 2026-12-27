"""Offline checks for the Lyun Theta Options strategy."""

from datetime import date, datetime, timezone

import strategy as S

NOW = datetime(2026, 12, 27, 21, 30, tzinfo=timezone.utc)


def row(name, bid, ask, iv=60.0):
    return {"instrument_name": name, "bid_price": bid,
            "ask_price": ask, "mark_iv": iv,
            "underlying_price": 49600.0}


def fake_book():
    rows = []
    # BTC spot 49600, expiry 1JAN27: put wing/short, call short/wing.
    rows.append(row("BTC_USDC-1JAN27-45000-P", 145, 160, 69))
    rows.append(row("BTC_USDC-1JAN27-46000-P", 235, 260, 66))
    rows.append(row("BTC_USDC-1JAN27-47000-P", 380, 410, 63))
    rows.append(row("BTC_USDC-1JAN27-48000-P", 615, 640, 61))
    rows.append(row("BTC_USDC-1JAN27-52000-C", 485, 515, 61))
    rows.append(row("BTC_USDC-1JAN27-53000-C", 305, 330, 62))
    rows.append(row("BTC_USDC-1JAN27-54000-C", 185, 200, 63))
    rows.append(row("BTC_USDC-1JAN27-55000-C", 110, 120, 64))
    return rows


def test_parse_and_dte():
    assert S.parse_symbol("BTC_USDC-1JAN27-50000-C") == \
        ("BTC_USDC", date(2027, 1, 1), 50000.0, "C")
    assert S.parse_symbol("SPY261221C00550000") is None
    assert 4.4 < S.dte(date(2027, 1, 1), NOW) < 4.6


def test_delta_band():
    d = S.bs_delta(49600, 46000, 4.5 / 365, 0.66, "P")
    assert -0.25 < d < -0.05, d
    d = S.bs_delta(49600, 54000, 4.5 / 365, 0.63, "C")
    assert 0.05 < d < 0.25, d


def test_build_and_size():
    condor = S.build_condor(fake_book(), "BTC_USDC", date(2027, 1, 1),
                            49600.0, NOW)
    assert condor is not None
    assert condor["credit_per_unit"] > 0
    assert condor["max_loss_per_unit"] > condor["credit_per_unit"]
    qty = S.size_condor(condor, 100_000.0, 0.0)
    assert qty >= 0.01
    assert condor["max_loss_per_unit"] * qty <= \
        S.CONDOR_RISK_FRAC * 100_000 + 1e-6
    # Total risk cap binds when the book is already full.
    assert S.size_condor(condor, 100_000.0,
                         S.MAX_RISK_FRAC * 100_000) == 0.0
    legs = S.condor_legs(condor, qty)
    assert [l["side"] for l in legs] == ["buy", "buy", "sell", "sell"]


def test_exits():
    condor = S.build_condor(fake_book(), "BTC_USDC", date(2027, 1, 1),
                            49600.0, NOW)
    credit = condor["credit_per_unit"]
    assert S.exit_reason(condor, credit * 0.4, 49600, NOW)  # take profit
    assert S.exit_reason(condor, credit * 3.5, 49600, NOW)  # stop
    assert S.exit_reason(condor, credit * 0.9, 49600, NOW) is None
    near_expiry = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert S.exit_reason(condor, credit * 0.9, 49600, near_expiry)
    assert S.day_action(-0.004, True) == "day stop"
    assert S.day_action(0.004, True) == "day profit lock"
    assert S.day_action(0.001, True) is None
    assert S.day_action(-0.01, False) is None


def test_rounding():
    assert S.round_qty("BTC_USDC", 0.123) == 0.12
    assert S.round_qty("ETH_USDC", 0.99) == 0.9
    assert S.round_price("BTC_USDC", 261, "sell") == 260
    assert S.round_price("BTC_USDC", 261, "buy") == 265
    assert S.round_price("ETH_USDC", 1.03, "sell") == 1.0


if __name__ == "__main__":
    test_parse_and_dte()
    test_delta_band()
    test_build_and_size()
    test_exits()
    test_rounding()
    print("all strategy tests passed")
