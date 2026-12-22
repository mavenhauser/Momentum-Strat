"""QQQ reversal tracker, live (user decision 2026-12-22): watches only. No orders, no messages.

Each "DTS: QQQ 5M CLOSE" alert (script v1.1) carries the bar's high, low, VWAP and QQQ's 20-day
average range. The turn is found by the same code as the nightly report (reversal_report), so the
two can be compared. A stock signal skipped by the QQQ-against-the-trade rules is listed when the
turn agrees with its side. The day is kept in state/reversal_live/<date>.json and logged.

  venv/bin/python3 -m day_trading_setup.executor.reversal_live      (today so far)
"""
import json
import logging
import sys
from datetime import datetime

from day_trading_setup.executor import reversal_report as rr
from day_trading_setup.executor import settings
from day_trading_setup.executor.journal import NY

log = logging.getLogger("dts")
FOLDER = settings.STATE_DIR / "reversal_live"


def _minutes(hm):
    return int(hm[:2]) * 60 + int(hm[3:])


def missing(bars):
    """5-minute bars that never arrived (the first one closes at 09:35)."""
    if not bars:
        return 0
    return (_minutes(bars[-1][0]) - _minutes("09:35")) // 5 + 1 - len(bars)


def refresh(day):
    """Turns and let-in signals from everything received so far today. Whichever of a QQQ bar and
    a stock signal of the same moment arrives first, the result is the same."""
    states = rr.reversal_states([tuple(b) for b in day["bars"]], day["adr"], vwaps=day["vwaps"])
    let_in = []
    for s in day["blocked"]:
        st, sgn = rr.state_at(states, s["t"]), 1 if s["side"] == "LONG" else -1
        if st and st[1] == sgn and sgn * st[2] < 0 and not s["flat"]:
            let_in.append(s)
    old = (day["turns"], day["let_in"])
    day.update(turns=rr.turns(states), let_in=let_in, now=states[-1][1] if states else 0, missing=missing(day["bars"]))
    for x in day["turns"]:
        if x not in old[0]:
            log.info("reversal tracker: QQQ turned %s at %s (%+.2f%% from its open)", x["turn"], x["t"], x["qqq_pct"])
    for x in let_in:
        if x not in old[1]:
            log.info("reversal tracker: %s %s %s was skipped by the QQQ rule; the turn agrees with it", x["side"], x["ticker"], x["t"])
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / f"{day['date']}.json").write_text(json.dumps(day, indent=1))


def on_bar(state, sig, t):
    if not sig.bar:                        # alert still on script v1.0: close and open only
        return
    hm, high, low, vwap, adr = sig.bar
    day = state.get("reversal") or {}
    if day.get("date") != t.date().isoformat():
        day = state["reversal"] = dict(date=t.date().isoformat(), adr=adr, bars=[], vwaps=[], blocked=[], turns=[], let_in=[])
    if day["bars"] and hm <= day["bars"][-1][0]:      # a repeated or late bar
        return
    day["bars"].append([hm, sig.stop, high, low, sig.price, 0.0])
    day["vwaps"].append(vwap)
    refresh(day)


def on_blocked(state, sig, t, flat):
    """A stock signal the QQQ-against-the-trade rules skipped."""
    day = state.get("reversal") or {}
    if day.get("date") != t.date().isoformat():
        return
    day["blocked"].append(dict(t=t.strftime("%H:%M"), ticker=sig.ticker, side=sig.side, grade=sig.grade,
                               price=sig.price, stop=sig.stop, flat=bool(flat)))
    refresh(day)


def summary(day):
    turns = ", ".join(f"{x['turn']} at {x['t']}" for x in day["turns"]) or "none"
    let_in = ", ".join(f"{x['ticker']} {x['side'].lower()} {x['t']}" for x in day["let_in"]) or "none"
    now = {1: "turned up", -1: "turned down", 0: "no turn on"}[day.get("now", 0)]
    return (f"{day['date']} last bar {day['bars'][-1][0]}: {now}; turns: {turns}; skipped signals the turn agrees with: {let_in}"
            + (f"; {day['missing']} QQQ bar(s) not received" if day.get("missing") else ""))


def load(day_iso):
    try:
        return json.loads((FOLDER / f"{day_iso}.json").read_text())
    except (OSError, ValueError):
        return None


if __name__ == "__main__":
    iso = sys.argv[1] if len(sys.argv) > 1 else datetime.now(NY).date().isoformat()
    d = load(iso)
    print(summary(d) if d else f"{iso}: no QQQ bars tracked")
