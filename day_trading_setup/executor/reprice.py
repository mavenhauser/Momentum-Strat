"""Re-price simulated fills from 1-minute option history.

The executor's live quotes come from TastyTrade's API feed, which for this account
is the 15-minute-delayed demo feed (found 2026-10-16), so every dry-run fill was
priced off a quote about 15 minutes old. The feed's 1-minute candles are accurate,
just published 15 minutes late, so once a fill is more than ~15 minutes old its
true price can be looked up:

  true price  open of the 1-minute candle containing the fill time (the first trade
              after the alert); if the option did not trade that minute, the last
              close in the 5 minutes before, else the next open within 5 minutes
  realistic   true price +/- half the bid/ask spread logged at the fill (the width
              of the delayed quote; spreads move far less than prices)

When the option did not trade in the fill's own minute, the nearby trade is moved
by the option's delta times the stock's move between that minute and the fill
(2026-11-09: DELL 372.5C's nearest trade was 5 minutes later, after DELL ran
+$3.3, so the unadjusted entry was ~$0.95 too high); with no trade within 5
minutes the nearest within 30 is used the same way. A fill is priced only once
the candles cover 5 minutes past it (DELAY + WINDOW): LRCX's 2R sale on Nov 9
was priced at 15:37, when the candles still ended near 15:22, and fell back to
the delayed quote; fills left without a price are retried on later runs.

For the premium ladder test (from LADDER_TEST_FROM) each closed trade's option
1-minute bars from entry to its last sale are kept too, keyed
"<ticker>|<opened_at>|BARS" (weekly options' history is gone once they expire,
so this is also the archive the tests are replayed from). For the volume-fade test
(from EXIT_TESTS_FROM) the stock's 5-minute bars with volume, from VF_SESSIONS
sessions before the entry to its last sale, are kept as "<ticker>|<opened_at>|VOL5".

Results go to state/dts_reprice_<mode>.json keyed by "<ticker>|<event time>", which
journal.py reads. Re-running only fetches events that are not priced yet.

  python -m day_trading_setup.executor.reprice [--mode dry|paper] [--since 2026-10-14] [--redo 2026-11-09]
"""
import argparse
import asyncio
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from day_trading_setup.executor import settings

NY = ZoneInfo("America/New_York")
DELAY = timedelta(minutes=16)          # candles become available ~15 min after the minute
WINDOW_MS = 5 * 60 * 1000
WIDE_MS = 30 * 60 * 1000               # delta-adjusted fallback for thinly traded strikes
CANDLE_BATCH = 14                      # symbols per candle subscription
READY = DELAY + timedelta(milliseconds=WINDOW_MS)   # candles cover the whole window after the fill
RETRY_FROM = "2026-11-09"              # older unpriced fills (no priced_at) are left as they are


def reprice_path(mode):
    return settings.STATE_DIR / f"dts_reprice_{mode}.json"


def streamer_symbol(trade):
    if trade.get("streamer"):
        return trade["streamer"]
    exp = datetime.fromisoformat(trade["expiry"]).strftime("%y%m%d")
    return f".{trade['ticker']}{exp}{trade['right']}{trade['strike']:g}"


def fills(trade):
    """The trade's BUY / SELL events (HOLD notes, e.g. a single contract held at 2R or a
    strong-close overnight hold, carry no fill)."""
    return [ev for ev in trade["events"] if ev["action"].startswith(("BUY", "SELL"))]


def event_key(trade, ev):
    if ev.get("action") == "BARS":
        return f"{trade['ticker']}|{trade['opened_at']}|BARS"
    if ev.get("action") == "VOL5":
        return f"{trade['ticker']}|{trade['opened_at']}|VOL5"
    if ev.get("action") == "CHECK":
        return f"{trade['ticker']}|{trade['opened_at']}|TL{settings.TIME_LIMIT_MIN}"
    return f"{trade['ticker']}|{ev['t']}"


def time_limit_check(trade):
    """The time-limit test's checkpoint for a trade (TIME_LIMIT_MIN after entry), as a
    pseudo-event to price like a fill, or None: only for trades opened from
    TIME_LIMIT_TEST_FROM, with no sale before the checkpoint, and the checkpoint the same
    day before CLOSE_EXIT_FROM (after that the trade is sold at the close anyway)."""
    if not trade.get("opened_at") or trade["opened_at"][:10] < settings.TIME_LIMIT_TEST_FROM:
        return None
    if trade["opened_at"][:10] >= settings.TIME_LIMIT_LIVE_FROM:     # the rule itself sells from then on
        return None
    opened = datetime.fromisoformat(trade["opened_at"]).astimezone(NY)
    at = opened + timedelta(minutes=settings.TIME_LIMIT_MIN)
    if at.date() != opened.date() or (at.hour, at.minute) >= settings.CLOSE_EXIT_FROM:
        return None
    sells = [ev for ev in fills(trade) if ev["action"].startswith("SELL")]
    if sells and min(datetime.fromisoformat(ev["t"]) for ev in sells) <= at:
        return None
    return {"t": at.isoformat(), "action": "CHECK"}


def as_traded_exits(trade):
    """The trade's sales as the system made them: a sale rebooked by user decision
    (the event keeps the original as "replaced_event") counts at its original."""
    return [ev.get("replaced_event") or ev for ev in fills(trade)[1:]]


def bars_check(trade):
    """Pseudo-event to keep a closed trade's option bars (entry to last as-traded sale)
    for the premium ladder test, or None."""
    if not trade.get("closed_at") or not trade.get("opened_at") or trade["opened_at"][:10] < settings.LADDER_TEST_FROM:
        return None
    exits = as_traded_exits(trade)
    if not exits:
        return None
    return {"t": max(ev["t"] for ev in exits), "action": "BARS", "from": trade["opened_at"]}


def vol_check(trade):
    """Pseudo-event to keep a closed trade's 5-minute stock bars with volume for the
    volume-fade test, or None."""
    if not trade.get("closed_at") or not trade.get("opened_at") or trade["opened_at"][:10] < settings.EXIT_TESTS_FROM:
        return None
    exits = as_traded_exits(trade)
    if not exits:
        return None
    opened = datetime.fromisoformat(trade["opened_at"])
    return {"t": max(ev["t"] for ev in exits), "action": "VOL5",
            "from": (opened - timedelta(days=settings.VF_SESSIONS * 7 // 5 + 4)).isoformat()}


async def _candles5(symbols, start):
    """{symbol: {bar start ms: [open, high, low, close, volume]}} of regular-hours 5-minute bars."""
    import sys
    sys.path.insert(0, str(settings.REPO))
    from src.tastytrade_client import config
    from tastytrade import DXLinkStreamer, Session
    from tastytrade.dxfeed import Candle
    sess = Session(provider_secret=config.TT_CLIENT_SECRET, refresh_token=config.TT_REFRESH_TOKEN)
    out = {s: {} for s in symbols}
    async with DXLinkStreamer(sess) as st:
        await st.subscribe_candle(symbols, "5m", start)
        loop = asyncio.get_event_loop()
        deadline = loop.time() + max(60, 6 * len(symbols))
        while loop.time() < deadline:
            try:
                c = await asyncio.wait_for(st.get_event(Candle), 8)
            except asyncio.TimeoutError:
                break
            base = c.event_symbol.split("{")[0]
            if base in out and c.time and c.high is not None:
                v = [float(c.open), float(c.high), float(c.low), float(c.close), float(c.volume or 0)]
                if v[1] == v[1] and v[1] > 0:
                    hm = datetime.fromtimestamp(int(c.time) / 1000, NY).strftime("%H:%M")
                    if "09:30" <= hm < "16:00":
                        out[base][int(c.time)] = v
    return out


async def _candles(symbols, start):
    import sys
    sys.path.insert(0, str(settings.REPO))
    from src.tastytrade_client import config
    from tastytrade import DXLinkStreamer, Session
    from tastytrade.dxfeed import Candle
    sess = Session(provider_secret=config.TT_CLIENT_SECRET, refresh_token=config.TT_REFRESH_TOKEN)
    out = {s: {} for s in symbols}
    async with DXLinkStreamer(sess) as st:
        await st.subscribe_candle(symbols, "1m", start)
        # History arrives first, then live updates keep coming for actively traded
        # contracts, so stop at a hard deadline or after a quiet spell.
        loop = asyncio.get_event_loop()
        deadline = loop.time() + max(45, 3 * len(symbols))
        while loop.time() < deadline:
            try:
                c = await asyncio.wait_for(st.get_event(Candle), 5)
            except asyncio.TimeoutError:
                break
            base = c.event_symbol.split("{")[0]
            if base in out and c.time and c.open is not None and c.close is not None:
                o, cl = float(c.open), float(c.close)
                if o == o and cl == cl and o > 0:      # skip NaN / empty bars
                    out[base][int(c.time)] = (o, cl)
    return out


def _stock_at(stock, minute, which):
    """Stock price at a minute: its open (which=0) or close (1), else the nearest close before."""
    if not stock:
        return None
    if minute in stock:
        return stock[minute][which]
    before = [m for m in stock if minute - WIDE_MS <= m < minute]
    return stock[max(before)][1] if before else None


def alert_price(ev, ticker=None):
    """The stock price at the fill: the one recorded with the sale (since 2026-11-26), else the
    price in the fill's TradingView alert ("... @ 221.12 ..."), but only if that alert is about
    this stock. A day-rule sale is triggered by any stock's MARK alert, and that stock's price
    once priced LRCX's put at 0.01 (Dec 1) and GOOGL's at 30.14 (Dec 2) (fixed 2026-12-03)."""
    if ev.get("stock_px") is not None:
        return float(ev["stock_px"])
    alert = ev.get("alert") or ""
    if ticker is not None and (alert.startswith("DTS: QQQ") or not re.search(rf"\b{re.escape(ticker)}\b", alert)):
        return None
    m = re.search(r"@ ([0-9]+(?:\.[0-9]+)?)", alert)
    return float(m.group(1)) if m else None


def true_price(bars, when, stock=None, delta=None, at=None):
    """(price, how) from {minute_start_ms: (open, close)} for a fill at `when`.

    stock: the underlying's 1-minute {minute: (open, close)}; delta: the option's
    signed delta. With both, a trade from another minute is moved by delta x the
    stock's move from that minute to the fill. at: the stock price at the fill (the
    alert's price); default the fill minute's open."""
    t = int(when.timestamp() * 1000)
    minute = t - t % 60000
    hm = lambda m: f"{datetime.fromtimestamp(m / 1000, NY):%H:%M}"
    if minute in bars:
        return bars[minute][0], f"1m open {hm(minute)}"
    s_fill = at if at is not None else _stock_at(stock, minute, 0)
    can_adjust = s_fill is not None and delta is not None and delta == delta

    def adjusted(px, m, which, how):
        if not can_adjust:
            return px, how
        s_ref = _stock_at(stock, m, which)
        if s_ref is None:
            return px, how
        move = delta * (s_fill - s_ref)
        return round(max(px + move, 0.01), 2), f"{how} {move:+.2f} (delta x stock {s_ref:.2f} -> {s_fill:.2f})"

    for width in (WINDOW_MS, WIDE_MS):
        if width == WIDE_MS and not can_adjust:
            break
        before = [m for m in bars if minute - width <= m < minute]
        after = [m for m in bars if minute < m <= minute + width]
        b = max(before) if before else None
        a = min(after) if after else None
        if b is None and a is None:
            continue
        if a is None or (b is not None and minute - b <= a - minute):
            return adjusted(bars[b][1], b, 1, f"1m close {hm(b)}")
        return adjusted(bars[a][0], a, 0, f"1m open {hm(a)}")
    return None, "no trades within 5 minutes" + (" (30 with the stock price)" if can_adjust else "")


_OPT = re.compile(r"^\.([A-Z]+)(\d{6})([CP])(\d+(?:\.\d+)?)$")
NEIGHBOUR_STEPS = (0.5, 1, 1.5, 2, 2.5, 5, 7.5, 10, 15, 20)


def neighbour_symbols(symbol):
    """Same-expiry, same-right symbols around this strike (fixed 2026-12-03)."""
    m = _OPT.match(symbol or "")
    if not m:
        return []
    root, exp, right, k = m.group(1), m.group(2), m.group(3), float(m.group(4))
    fmt = lambda x: str(int(x)) if x == int(x) else str(round(x, 2))
    return [f".{root}{exp}{right}{fmt(k + sg * d)}" for d in NEIGHBOUR_STEPS for sg in (-1, 1) if k + sg * d > 0]


def interpolated_price(symbol, bars_by_symbol, when, stock=None):
    """(price, how) from the nearest strikes below and above that traded within 5 minutes of the
    fill, interpolated by strike; None if either side is missing (fixed 2026-12-03: ANET's 197.5
    call, untraded until 11:46, was booked at a stale delayed quote of 5.12 against ~3.7)."""
    m = _OPT.match(symbol or "")
    if not m:
        return None
    k = float(m.group(4))
    t = int(when.timestamp() * 1000); minute = t - t % 60000
    near = {}
    for sym in neighbour_symbols(symbol):
        b = bars_by_symbol.get(sym) or {}
        ms = [x for x in b if abs(x - minute) <= WINDOW_MS]
        if ms:
            x = min(ms, key=lambda x: abs(x - minute))
            near[float(_OPT.match(sym).group(4))] = (b[x][0] if x >= minute else b[x][1], sym)
    lo = max((x for x in near if x < k), default=None); hi = min((x for x in near if x > k), default=None)
    if lo is None or hi is None:
        return None
    (pl, sl), (ph, sh) = near[lo], near[hi]
    # by implied volatility, not price: option prices curve with the strike, so a straight line between
    # two strikes overstates the one in the middle. Needs the stock price at the fill; else no estimate.
    from day_trading_setup.executor import estimate
    s_px = _stock_at(stock, minute, 0) if stock else None
    if not s_px:
        return None
    exp = datetime.strptime("20" + m.group(2), "%Y%m%d").date(); right = m.group(3)
    yrs = estimate.years_to(exp, when)
    vl = estimate.implied_vol(pl, s_px, lo, yrs, right); vh = estimate.implied_vol(ph, s_px, hi, yrs, right)
    if not vl or not vh:
        return None
    vol = vl + (k - lo) / (hi - lo) * (vh - vl)
    price = round(estimate.bs_price(s_px, k, yrs, vol, right), 2)
    return price, (f"no trade in this strike near the fill: from {sl} {pl:.2f} and {sh} {ph:.2f} "
                   f"(implied volatility {vl:.0%} / {vh:.0%}, stock {s_px:.2f})")


def _gap_min(how, fill_iso):
    """Minutes between the fill and the 1-minute trade its price came from (999 if none)."""
    m = re.search(r"1m (?:open|close) (\d\d):(\d\d)", how or "")
    if not m:
        return 999
    f = datetime.fromisoformat(fill_iso).astimezone(NY)
    return abs(int(m.group(1)) * 60 + int(m.group(2)) - (f.hour * 60 + f.minute))


def signed_delta(trade):
    d = trade.get("delta")
    if d is None:
        return None
    return abs(d) if trade.get("right") == "C" else -abs(d)


def run(mode="dry", since="2026-10-14T09:30", redo=None):
    """Price fills not priced yet (and retry ones left without a price). redo: an ISO
    date whose fills are all priced again."""
    state_file = settings.STATE_FILE if mode == "paper" else settings.DRY_STATE_FILE
    state = json.loads(state_file.read_text())
    path = reprice_path(mode)
    done = json.loads(path.read_text()) if path.exists() else {}
    now = datetime.now(NY)
    trades = [t for t in state["closed"] + list(state["positions"].values()) if t.get("opened_at", "") >= since]

    def due(ev, key):
        if datetime.fromisoformat(ev["t"]) > now - READY:
            return False
        if redo and ev["t"][:10] == redo:
            return True
        if key not in done:
            return True
        r = done[key]
        if r.get("true") is not None:
            return False
        # retry a fill left without a price only if it was priced before its candles were complete
        if r.get("priced_at"):
            return datetime.fromisoformat(r["priced_at"]) < datetime.fromisoformat(ev["t"]) + READY
        return ev["t"][:10] >= RETRY_FROM

    todo = [(t, ev) for t in trades for ev in fills(t) if due(ev, event_key(t, ev))]
    todo += [(t, ev) for t in trades for ev in [time_limit_check(t)] if ev and due(ev, event_key(t, ev))]
    todo += [(t, ev["replaced_event"]) for t in trades for ev in fills(t)
             if ev.get("replaced_event") and due(ev["replaced_event"], event_key(t, ev["replaced_event"]))]
    todo += [(t, ev) for t in trades for ev in [bars_check(t)] if ev and due(ev, event_key(t, ev))]
    vol = [(t, ev) for t in trades for ev in [vol_check(t)] if ev and due(ev, event_key(t, ev))]
    if vol:
        tickers = sorted({t["ticker"] for t, _ in vol})
        start5 = min(datetime.fromisoformat(ev["from"]) for _, ev in vol).astimezone(NY).replace(hour=9, minute=30, second=0, microsecond=0)
        b5 = {}
        for i in range(0, len(tickers), CANDLE_BATCH):
            b5.update(asyncio.run(_candles5(tickers[i:i + CANDLE_BATCH], start5)))
        for t, ev in vol:
            lo = int(datetime.fromisoformat(ev["from"]).timestamp() * 1000)
            hi = int(datetime.fromisoformat(ev["t"]).timestamp() * 1000)
            b = b5.get(t["ticker"], {})
            done[event_key(t, ev)] = {"symbol": t["ticker"], "side": "VOL5", "true": None,
                                      "bars": [[m, *b[m]] for m in sorted(b) if lo <= m <= hi],
                                      "priced_at": now.isoformat(timespec="seconds")}
        path.write_text(json.dumps(done, indent=1))
    if not todo:
        return done, len(vol)
    symbols = sorted({streamer_symbol(t) for t, _ in todo} | {t["ticker"] for t, _ in todo})
    start = min(datetime.fromisoformat(ev.get("from", ev["t"])) for _, ev in todo).astimezone(NY).replace(hour=9, minute=30, second=0, microsecond=0)
    # TastyTrade refuses a candle subscription that is too big ("subscription size
    # ... too big", 2026-11-12 with a week of trades), so fetch in batches.
    bars = {}
    for i in range(0, len(symbols), CANDLE_BATCH):
        bars.update(asyncio.run(_candles(symbols[i:i + CANDLE_BATCH], start)))
    for t, ev in todo:
        if ev["action"] == "BARS":
            lo = int(datetime.fromisoformat(ev["from"]).timestamp() * 1000) // 60000 * 60000
            hi = int(datetime.fromisoformat(ev["t"]).timestamp() * 1000) // 60000 * 60000
            b = bars.get(streamer_symbol(t), {})
            done[event_key(t, ev)] = {"symbol": streamer_symbol(t), "side": "BARS", "true": None,
                                      "bars": [[m, *b[m]] for m in sorted(b) if lo <= m <= hi],
                                      "priced_at": now.isoformat(timespec="seconds")}
            continue
        price, how = true_price(bars[streamer_symbol(t)], datetime.fromisoformat(ev["t"]),
                                bars.get(t["ticker"]), signed_delta(t), alert_price(ev, t["ticker"]))
        if price is None or _gap_min(how, ev["t"]) > WINDOW_MS / 60000:
            nb = neighbour_symbols(streamer_symbol(t))
            missing = [x for x in nb if x not in bars]
            for i in range(0, len(missing), CANDLE_BATCH):
                bars.update(asyncio.run(_candles(missing[i:i + CANDLE_BATCH], start)))
            est = interpolated_price(streamer_symbol(t), bars, datetime.fromisoformat(ev["t"]), bars.get(t["ticker"]))
            if est:
                price, how = est
        spread = (ev["ask"] - ev["bid"]) if ev.get("bid") is not None and ev.get("ask") is not None else None
        minute = int(datetime.fromisoformat(ev["t"]).timestamp() * 1000) // 60000 * 60000
        traded = sum(1 for m in bars[streamer_symbol(t)] if minute - 29 * 60000 <= m <= minute)
        done[event_key(t, ev)] = {"symbol": streamer_symbol(t), "true": price, "how": how, "spread": spread,
                                  "trade_minutes_30": traded,
                                  "recorded": ev.get("price"),
                                  "side": "CHECK" if ev["action"] == "CHECK" else "BUY" if ev["action"].startswith("BUY") else "SELL",
                                  "priced_at": now.isoformat(timespec="seconds")}
    path.write_text(json.dumps(done, indent=1))
    return done, len(todo)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("dry", "paper"), default="paper" if settings.EXECUTE else "dry")
    ap.add_argument("--since", default="2026-10-14T09:30")
    ap.add_argument("--redo", help="price every fill of this date (YYYY-MM-DD) again")
    a = ap.parse_args(argv)
    done, n = run(a.mode, a.since, a.redo)
    missing = [k for k, v in done.items() if v["true"] is None and v.get("side") not in ("BARS", "VOL5")]
    print(f"priced {n} new fills; {len(done)} total; {len(missing)} without a 1-minute price: {missing}")


if __name__ == "__main__":
    main()
