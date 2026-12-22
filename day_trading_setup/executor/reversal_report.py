"""QQQ reversal test, report only (user decision 2026-12-22): no orders, nothing sent to the executor.

Finds the moment QQQ turns, in either direction, and shows what the signals the live QQQ rules
skipped would have made if a detected reversal had let them in.

A reversal UP is on after a completed 5-minute bar when, that day:
  - QQQ had fallen at least LEG x its average daily range (20 sessions) below its open, and
  - the bar closes above VWAP and above the highs of the last LOOKBACK bars (30 minutes).
It stays on until QQQ makes a new low of the day, or a reversal DOWN (the mirror image) appears.

A skipped signal counts when its side is the reversal's side, QQQ is still on the other side of
its open, and nothing but the QQQ-against-the-trade rules blocked it. Its P&L is the one the
nightly as-if build already priced (its own exits, traded prices, no spread).
Two years (Jan 2025 - Dec 18, 2026, option dollars, 3 alert orders): +$6.3k, 2025 -$5.7k,
2026 +$12.0k, 6 of 8 quarters; three days made more than the whole gain, so it is not live.

  venv/bin/python3 -m day_trading_setup.executor.reversal_report --date 2026-12-22

Needs research/asif/out/<date>.signals.json (asif_day.py). Writes state/reversal_report/<date>.json
and prints the day's summary, the running total and a one-line journal note.
"""
import argparse
import asyncio
import json
from datetime import date, datetime, timedelta

from day_trading_setup.executor import settings
from day_trading_setup.executor.journal import NY

LEG = 0.15
LOOKBACK = 6
ADR_DAYS = 20
SIGNALS = settings.STATE_DIR.parent / "research" / "asif" / "out"


def reversal_states(bars, adr, vwaps=None):
    """bars: one day's [(close time "HH:MM", o, h, l, c, v)] in order. Returns [(close time, state,
    % from the open)] with state 1 (turned up), -1 (turned down) or 0, from completed bars only.
    vwaps: each bar's VWAP when it is already known (the live alert); else it is built from the bars."""
    out, state, pv, vol = [], 0, 0.0, 0.0
    if not bars:
        return out
    op = lo = hi = bars[0][1]
    for i, (hm, _, h, l, c, v) in enumerate(bars):
        pv += (h + l + c) / 3 * v
        vol += v
        vwap = vwaps[i] if vwaps else pv / vol if vol else c
        if (state == 1 and l < lo) or (state == -1 and h > hi):
            state = 0
        lo, hi = min(lo, l), max(hi, h)
        if i >= LOOKBACK:
            last = bars[i - LOOKBACK:i]
            if op - lo >= LEG * adr and c > vwap and c > max(b[2] for b in last):
                state = 1
            elif hi - op >= LEG * adr and c < vwap and c < min(b[3] for b in last):
                state = -1
        out.append((hm, state, 100 * (c / op - 1)))
    return out


def state_at(states, hm):
    """The last completed bar's (close time, state, % from open) at "HH:MM", or None."""
    done = [s for s in states if s[0] <= hm]
    return done[-1] if done else None


def only_qqq_blocked(reasons):
    ok = ("QQQ below its open", "QQQ above its open", "before 10:30 only with QQQ")
    return bool(reasons) and all(r.startswith(ok) for r in reasons)


def admitted(signals, states):
    """The skipped signals a detected reversal would have let in."""
    out = []
    for s in signals:
        if s.get("pnl") is None or not only_qqq_blocked(s.get("blocked_by")):
            continue
        st = state_at(states, s["opened"])
        sgn = 1 if s["side"] == "LONG" else -1
        if st and st[1] == sgn and sgn * st[2] < 0:
            out.append({k: s.get(k) for k in ("ticker", "side", "grade", "opened", "result", "stock_r", "pnl", "contract", "qty")})
    return out


def turns(states):
    prev, out = 0, []
    for hm, st, pct in states:
        if st and st != prev:
            out.append(dict(t=hm, turn="up" if st > 0 else "down", qqq_pct=round(pct, 2)))
        prev = st
    return out


def note(trn, adm):
    where = ", ".join(f"{x['turn']} at {x['t']} (QQQ {x['qqq_pct']:+.2f}%)" for x in trn) or "none"
    s = f"QQQ reversal test (not traded): reversals found: {where}; "
    if not adm:
        return s + "no skipped signal would have been let in."
    rows = ", ".join(f"{a['ticker']} {a['side'].lower()} {a['opened']} ${a['pnl']:+,.0f}" for a in adm)
    return s + f"{len(adm)} skipped signal(s) let in: {rows}; total ${sum(a['pnl'] for a in adm):+,.0f}."


def qqq_days(day):
    from day_trading_setup.executor import reprice
    start = datetime.combine(day - timedelta(days=40), datetime.min.time(), tzinfo=NY)
    raw = asyncio.run(reprice._candles5(["QQQ"], start))["QQQ"]
    days = {}
    for k, v in sorted(raw.items()):
        t = datetime.fromtimestamp(k / 1000, NY)
        days.setdefault(t.date(), []).append(((t + timedelta(minutes=5)).strftime("%H:%M"), *v))
    return days


def build(day, days):
    before = [d for d in sorted(days) if d < day][-ADR_DAYS:]
    if len(before) < ADR_DAYS or len(days.get(day, [])) < 36:
        raise SystemExit(f"not enough QQQ bars for {day}: {len(before)} earlier days, {len(days.get(day, []))} bars")
    adr = sum(max(b[2] for b in days[d]) - min(b[3] for b in days[d]) for d in before) / ADR_DAYS
    signals = json.loads((SIGNALS / f"{day.isoformat()}.signals.json").read_text())
    states = reversal_states(days[day], adr)
    trn, adm = turns(states), admitted(signals, states)
    return dict(date=day.isoformat(), adr=round(adr, 2), turns=trn, admitted=adm,
                pnl=round(sum(a["pnl"] for a in adm)), note=note(trn, adm))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now(NY).date().isoformat(), help="one date or several, comma-separated")
    a = ap.parse_args(argv)
    todo = [date.fromisoformat(x) for x in a.date.split(",")]
    days = qqq_days(min(todo))
    d = settings.STATE_DIR / "reversal_report"
    d.mkdir(parents=True, exist_ok=True)
    for day in todo:
        doc = build(day, days)
        (d / f"{doc['date']}.json").write_text(json.dumps(doc, indent=1))
        print(doc["date"], doc["note"])
        live = json.loads(p.read_text()) if (p := settings.STATE_DIR / "reversal_live" / f"{doc['date']}.json").exists() else None
        if live:
            key = lambda xs: [(x["t"], x["turn"]) for x in xs]
            print("  live tracker:", "same turns" if key(live["turns"]) == key(doc["turns"]) else f"DIFFERENT turns: {key(live['turns'])}",
                  f"({live['missing']} QQQ bars not received)" if live.get("missing") else "")
    done = [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))]
    print(f"Running total: {len(done)} days, {sum(len(x['admitted']) for x in done)} trades, ${sum(x['pnl'] for x in done):+,.0f}")


if __name__ == "__main__":
    main()
