"""Side quote recorder (user decision 2026-12-21): what would a market order have paid?

The journal books every fill at the market price (the first trade in the option's 1-minute
candle, see reprice.py). A market order pays the ask to buy and gets the bid to sell, so the
journal can be better than real market fills by up to half the spread on each side. Our
TastyTrade feed is ~15 minutes delayed, but a delayed quote is still the real bid/ask, just
late: recording every quote for the contracts we hold and lining it up afterwards gives the
bid/ask at each fill.

This process only LISTENS: it opens its own TastyTrade quote stream (as reprice.py does) and
has no order code. It does not touch the executor's state; it only reads the positions file.

Recorded during regular hours (09:25-16:20 ET, weekdays):
  - QQQ (to measure the feed's exact delay against real-time minute bars)
  - every open position's option
  - every option with a fill in the last FOLLOW_MIN minutes (so the quote at a sale, which
    arrives ~15 minutes later, is still captured after the position is closed)
One line per change per symbol, at most once a second, to state/quotes/YYYY-MM-DD.jsonl:
  {"r": receipt epoch ms, "s": streamer symbol, "b": bid, "a": ask, "bs": bid size, "as": ask size}

  python -m day_trading_setup.executor.quote_recorder            (runs forever; launchd keeps it up)
  python -m day_trading_setup.executor.quote_recorder --once 60  (record 60 s now, any time, then exit)
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from datetime import datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo

from . import settings

NY = ZoneInfo("America/New_York")
QUOTE_DIR = settings.STATE_DIR / "quotes"
START, STOP = dtime(9, 25), dtime(16, 20)
FOLLOW_MIN = 30          # keep a contract subscribed this long after its last fill
REFRESH_S = 10           # re-read the positions file this often
FLUSH_S = 1.0            # write changed quotes at most once a second per symbol
STOCKS = ["QQQ"]
log = logging.getLogger("dts.quotes")


def state_file():
    return settings.STATE_FILE if settings.EXECUTE else settings.DRY_STATE_FILE


def streamer_symbol(p):
    if p.get("streamer"):
        return p["streamer"]
    exp = datetime.fromisoformat(p["expiry"]).strftime("%y%m%d")
    return f".{p['ticker']}{exp}{p['right']}{p['strike']:g}"


def wanted(now):
    """Symbols to record now: QQQ, open positions, and contracts filled in the last FOLLOW_MIN."""
    try:
        st = json.loads(state_file().read_text())
    except Exception:                       # mid-write or missing: keep the current set
        return None
    out = set(STOCKS)
    for p in (st.get("positions") or {}).values():
        out.add(streamer_symbol(p))
    cutoff = now - timedelta(minutes=FOLLOW_MIN)
    for p in (st.get("closed") or [])[-60:]:
        last = max((datetime.fromisoformat(e["t"]) for e in p.get("events", [])
                    if str(e.get("action", "")).startswith(("BUY", "SELL"))), default=None)
        if last and last.astimezone(NY) >= cutoff:
            out.add(streamer_symbol(p))
    return out


def in_session(now):
    return now.weekday() < 5 and START <= now.time() < STOP


async def record(until=None):
    sys.path.insert(0, str(settings.REPO))
    from src.tastytrade_client import config
    from tastytrade import DXLinkStreamer, Session
    from tastytrade.dxfeed import Quote

    QUOTE_DIR.mkdir(parents=True, exist_ok=True)
    sess = Session(provider_secret=config.TT_CLIENT_SECRET, refresh_token=config.TT_REFRESH_TOKEN)
    subs, last_written, pending = set(), {}, {}
    last_refresh = 0.0
    async with DXLinkStreamer(sess) as st:
        while True:
            now = datetime.now(NY)
            if until is None and not in_session(now):
                return
            if until is not None and time.time() >= until:
                return
            if time.time() - last_refresh >= REFRESH_S:
                last_refresh = time.time()
                want = wanted(now)
                if want is not None:
                    add, drop = sorted(want - subs), sorted(subs - want)
                    if add:
                        await st.subscribe(Quote, add)
                        log.info("recording %s", ", ".join(add))
                    if drop:
                        await st.unsubscribe(Quote, drop)
                        log.info("stopped %s", ", ".join(drop))
                    subs = set(want)
            try:
                q = await asyncio.wait_for(st.get_event(Quote), FLUSH_S)
                b, a = q.bid_price, q.ask_price
                if b is not None and a is not None:
                    pending[q.event_symbol] = (float(b), float(a), float(q.bid_size or 0), float(q.ask_size or 0))
            except asyncio.TimeoutError:
                pass
            flush(pending, last_written, now)


def flush(pending, last_written, now):
    if not pending:
        return
    ms = int(time.time() * 1000)
    lines = []
    for sym, v in list(pending.items()):
        prev = last_written.get(sym)
        if prev and prev[1] == v:
            del pending[sym]
            continue
        if prev and ms - prev[0] < FLUSH_S * 1000:
            continue                          # wait for the next second
        lines.append(json.dumps({"r": ms, "s": sym, "b": v[0], "a": v[1], "bs": v[2], "as": v[3]}))
        last_written[sym] = (ms, v)
        del pending[sym]
    if lines:
        with open(QUOTE_DIR / f"{now.date().isoformat()}.jsonl", "a") as f:
            f.write("\n".join(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", type=int, default=0, help="record this many seconds now, then exit")
    a = ap.parse_args(argv)
    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    h = logging.FileHandler(settings.LOG_DIR / "dts_quotes.log")
    h.setLevel(logging.INFO)                  # the streamer library logs every message at DEBUG
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[h])
    for noisy in ("tastytrade", "websockets", "httpx", "httpcore", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if a.once:
        asyncio.run(record(until=time.time() + a.once))
        return
    log.info("quote recorder started")
    backoff = 5
    while True:
        if not in_session(datetime.now(NY)):
            time.sleep(30)
            continue
        try:
            asyncio.run(record())
            backoff = 5
        except Exception as e:                # a dropped stream: reconnect; never touches the executor
            log.warning("stream error %s: %s; reconnecting in %ss", type(e).__name__, e, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 120)


if __name__ == "__main__":
    main()
