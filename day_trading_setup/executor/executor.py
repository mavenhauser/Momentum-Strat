"""Act on one DTS Entry alert by trading weekly options on the IBKR paper account.

TradingView decides every entry, stop, target and exit; this only executes.
LONG -> buy a call, SHORT -> buy a put, this week's expiry, strike nearest the
TradingView entry price, about 1% of net liquidation in premium. The 2R alert
sells half, any EXIT alert (STOP / BE / TRAIL / RUNNER / EOD / TIME) sells the rest.
IBKR prices are used only to fill the option orders.

Stateless per invocation (like the Momentum trader): one alert in, state in
state/dts_positions.json, a file lock so alerts are handled one at a time in
arrival order.

  python -m day_trading_setup.executor.executor --message "DTS: LONG NVDA @ ..."
  python -m day_trading_setup.executor.executor --sweep    # every minute: missed-alert backup, retries, 15:56 ET safety close
  python -m day_trading_setup.executor.executor --status

Dry run unless DTS_EXECUTE=1: contract choice, sizing and quotes are real, no
orders are sent, fills are simulated at mid and kept in a separate state file.
SAFETY: refuses to start unless IBKR_PORT is a paper port (7497 / 4002), and
never sells more contracts than IBKR reports actually held.
"""
import argparse
import fcntl
import hashlib
import html
import json
import re
import logging
import os
import socket
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src import config
from day_trading_setup.executor import contracts, estimate, fsio, settings, signals

NY = ZoneInfo("America/New_York")
log = logging.getLogger("dts")


# ---------------------------------------------------------------- utilities

def opening_window(t):
    """True from 09:30 until settings.OPEN_STALE_QUOTES_UNTIL, while the delayed option
    quotes are still the previous session's closing quotes (bug fix 2026-12-04)."""
    return (9, 30) <= (t.hour, t.minute) < settings.OPEN_STALE_QUOTES_UNTIL


def now_ny():
    return datetime.now(NY)


def notify(text):
    """Telegram message in HTML: <b>bold</b> for the key facts, blank lines between
    paragraphs. The log gets the same text without tags, on one line."""
    plain = re.sub(r"<[^>]+>", "", text)
    log.info("notify: %s", html.unescape(re.sub(r"\n+", " | ", plain)))
    if not settings.NOTIFY:
        return
    try:
        from src import telegram_client
        telegram_client.send_message(text, parse_mode="HTML")
    except Exception as e:  # a Telegram outage must never block trading
        log.warning("telegram failed: %s", e)


def state_path():
    return settings.STATE_FILE if settings.EXECUTE else settings.DRY_STATE_FILE


def load_state():
    p = state_path()
    if p.exists():
        return json.loads(fsio.retry(p.read_text))
    return {"positions": {}, "closed": [], "processed": {}}


def save_state(state):
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # keep the duplicate-check memory and history bounded
    state["processed"] = dict(sorted(state["processed"].items(), key=lambda kv: kv[1])[-500:])
    state["closed"] = state["closed"][-300:]
    tmp = p.with_suffix(".tmp")
    fsio.retry(tmp.write_text, json.dumps(state, indent=2, default=str))
    fsio.retry(os.replace, tmp, p)


def mode_tag():
    return "PAPER" if settings.EXECUTE else "DRY RUN"


def ibkr_status(up, detail=""):
    """Record IBKR reachability and tell the user on a change: a warning when it
    first goes down, a note when it comes back. Repeated failures stay quiet."""
    f = settings.IBKR_DOWN_FILE
    if up:
        if f.exists():
            since = f.read_text().strip()
            f.unlink()
            notify(f"{title('IBKR RECONNECTED')}\nTWS is accepting connections again on port {config.IBKR_PORT}.\n\n"
                   f"<i>Down since {h(since)}</i>")
        return
    if f.exists():
        return
    settings.STATE_DIR.mkdir(parents=True, exist_ok=True)
    f.write_text(now_ny().strftime("%H:%M ET"))
    effect = ("<b>Paper orders cannot be placed</b> until it is back: entries are skipped, "
              "exits fail and are retried on the next alert." if settings.EXECUTE else
              "Trading continues on the broker's quotes; sizing is unaffected (notional account).")
    notify(f"{title('⚠️ IBKR NOT CONNECTED')}\n<b>TWS isn't accepting connections on port {config.IBKR_PORT}.</b>\n"
           f"Check TWS is open and logged in to the paper account.\n\n{effect}\n\n<i>{h(detail)}</i>")


def check_tws_port(t):
    """Cheap reachability probe (a plain TCP connect, no API session), run by the
    sweep job every 5 minutes during market hours."""
    if t.weekday() >= 5 or not (settings.HEALTH_START <= (t.hour, t.minute) < settings.HEALTH_END) or t.minute % 5:
        return
    try:
        with socket.create_connection((config.IBKR_HOST, config.IBKR_PORT), timeout=3):
            ibkr_status(True)
    except OSError as e:
        ibkr_status(False, f"port check: {e}")


def assert_paper_port():
    if config.IBKR_PORT not in settings.PAPER_PORTS:
        sys.exit(f"REFUSING TO RUN: IBKR_PORT={config.IBKR_PORT} is not a paper port {settings.PAPER_PORTS}.")


# ---------------------------------------------------------------- broker

class Broker:
    """IBKR for account value, real positions, live quotes and orders; TastyTrade
    for the option chain and liquidity snapshot (same split as the Momentum trader)."""

    def __init__(self):
        self.ib = None
        self.tt = None
        self.last_quote = (None, None, None)   # (bid, ask, source) behind the last fill, for the journal
        self.stock_now = None                  # live stock price from the alert being handled (QUOTE_DELAY_ADJUST)
        self.last_adjust = None                # how the last fill's delayed quote was moved to stock_now
        self._stock_then = {}
        self.last_row = None                   # (streamer symbol, snapshot row) behind the last quote

    def connect(self):
        assert_paper_port()
        from src.tastytrade_client import TastytradeClient
        self.tt = TastytradeClient()
        self.tt.connect()
        try:
            from src.ibkr_client import IBKRClient
            client = IBKRClient(client_id=settings.IBKR_CLIENT_ID)
            client.connect()
            self.ib = client
            ibkr_status(True)
        except Exception as e:
            ibkr_status(False, f"{type(e).__name__}: {e}")
            if settings.EXECUTE:
                raise RuntimeError(f"IBKR not reachable on port {config.IBKR_PORT}: {e}")
            log.warning("IBKR not reachable (%s) - dry run continues on TastyTrade quotes only", e)

    def close(self):
        for c in (self.ib, self.tt):
            try:
                if c:
                    c.disconnect()
            except Exception:
                pass

    def nlv(self):
        """Account size trades are sized off: the notional strategy account
        (settings.SIZING_ACCOUNT), so sizing never depends on IBKR being reachable."""
        return settings.SIZING_ACCOUNT, "notional"

    def earnings(self, tickers):
        """{ticker: (expected report date, "BMO" / "AMC" / None)} from TastyTrade."""
        from tastytrade.metrics import get_market_metrics
        self.tt._run(self.tt.session.refresh())
        out = {}
        for m in self.tt._run(get_market_metrics(self.tt.session, list(tickers)), timeout=30):
            e = m.earnings
            out[m.symbol] = (e.expected_report_date, e.time_of_day) if e else (None, None)
        return out

    def chain(self, ticker):
        """Full option chain from TastyTrade. Large chains are slow (AMD: ~15 s for
        7,000+ contracts, which tripped the shared client's 15 s limit live on
        2026-10-14), so this allows 60 s and retries once."""
        from tastytrade.instruments import get_option_chain
        cache = self.tt._chain_cache
        if ticker not in cache:
            last = None
            for _ in range(2):
                try:
                    self.tt._run(self.tt.session.refresh())
                    cache[ticker] = self.tt._run(get_option_chain(self.tt.session, ticker), timeout=60)
                    break
                except Exception as e:
                    last = e
                    log.warning("option chain for %s failed (%s), retrying", ticker, type(e).__name__)
            else:
                raise RuntimeError(f"option chain for {ticker} unavailable: {type(last).__name__} {last}")
        return cache[ticker]

    def snapshot(self, streamer_symbols):
        return self.tt.get_option_market_snapshot(streamer_symbols)

    def stock_price(self, ticker):
        """The stock's price on the same (delayed) feed as the option quotes: quote mid, else
        last trade; cached per alert. None if it doesn't arrive in time."""
        if ticker in self._stock_then:
            return self._stock_then[ticker]
        from tastytrade import DXLinkStreamer
        from tastytrade.dxfeed import Quote, Trade

        async def fetch():
            async with DXLinkStreamer(self.tt.session) as st:
                await st.subscribe(Quote, [ticker])
                await st.subscribe(Trade, [ticker])
                q = await self.tt._collect_events(st, Quote, [ticker], 6)
                tr = await self.tt._collect_events(st, Trade, [ticker], 3)
            q, tr = q.get(ticker), tr.get(ticker)
            if q and q.bid_price and q.ask_price and float(q.bid_price) > 0 and float(q.ask_price) > 0:
                return round((float(q.bid_price) + float(q.ask_price)) / 2, 4)
            if tr and tr.price and float(tr.price) > 0:
                return float(tr.price)
            return None
        try:
            px = self.tt._run(fetch(), timeout=20)
        except Exception as e:
            log.warning("stock quote for %s unavailable (%s: %s)", ticker, type(e).__name__, e)
            px = None
        self._stock_then[ticker] = px
        return px

    def adjust(self, pos, q):
        """The delayed quote {bid, ask, ...} for pos moved to the live stock price
        (self.stock_now), or q itself when the rule is off, no live price is known, or the
        stock's delayed price is missing."""
        if not settings.QUOTE_DELAY_ADJUST or not self.stock_now or not q:
            return q
        row = getattr(self, "last_row", None)
        if opening_window(now_ny()) and row and row[0] == pos.get("streamer") and row[1].get("iv"):
            a = estimate.from_vol({**q, "iv": row[1]["iv"]}, self.stock_now, pos["strike"],
                                  date.fromisoformat(pos["expiry"]), pos["right"], now_ny())
            if a.get("adjusted"):
                return a
        then = self.stock_price(pos["ticker"])
        if not then:
            return q
        return estimate.shift_quote(q, then, self.stock_now, pos["strike"], date.fromisoformat(pos["expiry"]),
                                    pos["right"], now_ny())

    def quote(self, pos):
        """(bid, ask, source) for the contract: TastyTrade's quote first (for this
        account the 15-minute-delayed demo feed - found 2026-10-16; see reprice.py),
        IBKR's as fallback. This account's IBKR API option data is 15-minute
        delayed (error 10091, no real-time options subscription for the API -
        seen live 2026-10-14: IBKR 6.75/6.90 vs TastyTrade 6.85/7.00 on the same
        TSLA put), so IBKR is only used when TastyTrade has no two-sided quote.
        None if neither has one."""
        sym = pos.get("streamer")
        if not sym:                           # positions opened before the symbol was stored
            from tastytrade.instruments import OptionType
            exp = date.fromisoformat(pos["expiry"])
            sym = next((o.streamer_symbol for o in self.chain(pos["ticker"]).get(exp, [])
                        if float(o.strike_price) == pos["strike"] and o.option_type == OptionType(pos["right"])), None)
        if sym:
            q = self.snapshot([sym]).get(sym) or {}
            self.last_row = (sym, q)
            if q.get("bid") and q.get("ask"):
                return q["bid"], q["ask"], "TastyTrade"
            if opening_window(now_ny()) and q.get("ask") and q.get("iv") and self.stock_now:
                # yesterday's quote of a strike that was far out of the money (Dec 3 PANW 460 call 0.00/0.20)
                return q.get("bid") or 0.0, q["ask"], "TastyTrade"
        if self.ib:
            bid, ask = self.ib.get_option_bid_ask(pos["expiry_ib"], pos["strike"], pos["right"],
                                                  trading_class=None, symbol=pos["ticker"])
            if bid is not None:
                return bid, ask, "IBKR (may be 15-min delayed)"
        return None

    def real_position(self, pos):
        return self.ib.get_option_position(pos["expiry_ib"], pos["strike"], pos["right"], pos["ticker"])

    def held_on_ibkr(self, pos):
        """(contracts IBKR holds of this option, average price per share), (0, None) if none."""
        for p in self.ib.ib.positions():
            c = p.contract
            if (c.secType == "OPT" and c.symbol == pos["ticker"] and c.lastTradeDateOrContractMonth == pos["expiry_ib"]
                    and float(c.strike) == float(pos["strike"]) and c.right == pos["right"] and p.position > 0):
                return int(p.position), round(float(p.avgCost) / float(c.multiplier or 100), 4)
        return 0, None

    def _order(self, action, pos, qty, price):
        place = self.ib.buy_to_open if action == "BUY" else self.ib.sell_to_close
        trade = place(pos["expiry_ib"], pos["strike"], pos["right"], qty, price,
                      trading_class=None, symbol=pos["ticker"])
        trade = self.ib.wait_for_fill(trade, timeout_seconds=settings.ORDER_FILL_TIMEOUT_SECONDS)
        return int(trade.orderStatus.filled or 0), float(trade.orderStatus.avgFillPrice or 0)

    def fill(self, action, pos, qty):
        """Limit at mid; anything unfilled after the timeout is cancelled and retried
        once at the aggressive side (ask to buy, bid to sell). Returns
        (filled, avg_price, note)."""
        q = self.quote(pos)
        if not q:
            return 0, None, "no two-sided quote"
        bid, ask, src = q
        self.last_adjust = None
        a = self.adjust(pos, {"bid": bid, "ask": ask, "delta": pos.get("delta")})
        if a is not None and a.get("adjusted"):
            self.last_adjust = {"delayed_bid": bid, "delayed_ask": ask, "stock_then": self._stock_then.get(pos["ticker"]),
                                "stock_now": self.stock_now}
            if a.get("how"):
                self.last_adjust.update(how=a["how"], iv=self.last_row[1].get("iv"))
            bid, ask = a["bid"], a["ask"]
        self.last_quote = (bid, ask, src)
        mid = round((bid + ask) / 2, 2)
        if not settings.EXECUTE:
            return qty, mid, f"filled at mid {mid:.2f} (Broker {bid:.2f}/{ask:.2f})"   # messages name no data source (user, 2026-10-18); the real one is kept in the event's quote_source
        filled, avg = self._order(action, pos, qty, mid)
        total, cost = filled, filled * avg
        if filled < qty:
            q2 = self.quote(pos)
            if q2:
                # bug fix 2026-12-05: the retry was priced off the raw quote, which on a delayed feed
                # is ~15 minutes old; it now gets the same live-price adjustment as the first order
                a2 = self.adjust(pos, {"bid": q2[0], "ask": q2[1], "delta": pos.get("delta")})
                if a2 is not None and a2.get("adjusted"):
                    q2 = (a2["bid"], a2["ask"], q2[2])
                price2 = round(q2[1] if action == "BUY" else q2[0], 2)
                f2, a2 = self._order(action, pos, qty - filled, price2)
                total, cost = total + f2, cost + f2 * a2
        avg_all = round(cost / total, 4) if total else None
        return total, avg_all, f"{total}/{qty} filled (Broker quote {bid:.2f}/{ask:.2f})"


# ---------------------------------------------------------------- handlers

def describe(pos):
    kind = "CALL" if pos["right"] == "C" else "PUT"
    return f"{pos['ticker']} {pos['strike']:g} {kind}"


def h(x):
    return html.escape(str(x))


def title(action):
    # Messages read as live trading (user, 2026-10-18): no "DRY RUN" tag. Paper mode
    # keeps its PAPER tag because orders really are sent then.
    tag = " PAPER" if settings.EXECUTE else ""
    return f"<b>DTS{tag} · {action}</b>"


def expiry_label(pos):
    return date.fromisoformat(pos["expiry"]).strftime("%a %d %b")


def money(x):
    return f"{'+' if x >= 0 else '−'}${abs(x):,.0f}"


def signal_line(sig):
    return f"<b>{h(sig.side)} {h(sig.ticker)}</b>"


def qqq_line(sig):
    """The entry alert's market state, e.g. 'QQQ +0.84% (1h +0.30%) above VWAP'."""
    if not sig.qqq:
        return "QQQ trend not in the alert"
    day, hour, above = sig.qqq
    return f"QQQ {day:+.2f}% (1h {hour:+.2f}%) {'above' if above else 'below'} VWAP"


def choose_contract(broker, sig, t, expiry=None):
    """Strike and size for an entry. expiry: force one (the Friday fallback test);
    default this week's (contracts.pick_expiry). Quotes are moved to the alert's live
    stock price first when QUOTE_DELAY_ADJUST is on."""
    today = t.date()
    from tastytrade.instruments import OptionType
    right = "C" if sig.side == "LONG" else "P"
    chain = broker.chain(sig.ticker)
    if expiry is None:
        expiry = contracts.pick_expiry(list(chain.keys()), today, (t.hour, t.minute))
    if expiry is None:
        return None, "no option expiries listed"
    opts = {float(o.strike_price): o for o in chain[expiry] if o.option_type == OptionType(right)}
    look = set(contracts.strike_ladder(opts.keys(), sig.price, right, settings.STRIKES_TO_SCAN))
    snap = broker.snapshot([opts[k].streamer_symbol for k in look])
    quotes = {k: snap.get(opts[k].streamer_symbol) or {} for k in look}
    adjusted = 0
    if settings.QUOTE_DELAY_ADJUST and sig.price:
        then = broker.stock_price(sig.ticker)
        opening = opening_window(t)
        out = {}
        for k, q in quotes.items():
            a = estimate.from_vol(q, sig.price, k, expiry, right, t) if opening else {"adjusted": False}
            if not a.get("adjusted"):
                a = estimate.shift_quote(q, then, sig.price, k, expiry, right, t) if then else q
            out[k] = a
        quotes = out
        adjusted = sum(1 for q in quotes.values() if q.get("adjusted"))
        log.info("sizing quotes for %s moved from the delayed stock price %s to %s (%d of %d strikes%s)",
                 sig.ticker, then, sig.price, adjusted, len(quotes),
                 f", {sum(1 for q in quotes.values() if q.get('how'))} from the feed's volatility (opening window)" if opening else "")
    nlv, _ = broker.nlv()
    move = abs(sig.target - sig.price) if sig.target else None
    base = settings.FRIDAY_SWING_SIZE if contracts.swing_entry(t) else contracts.size_fraction(sig.grade)
    frac = base * (settings.CHOP_SIZE_FACTOR if sig.chop is not None else 1.0)
    floor = settings.MIN_DELTA_0DTE if expiry == today else settings.MIN_DELTA
    early = bool(settings.EARLY_LIQUIDITY_UNTIL) and (t.hour, t.minute) < settings.EARLY_LIQUIDITY_UNTIL
    k, qty, rule, delta = contracts.choose_strike(quotes, sig.price, right, nlv * frac, move, floor, early)
    if k is None:
        return None, f"{rule} ({right}, {expiry})"
    return {"ticker": sig.ticker, "right": right, "expiry": expiry.isoformat(),
            "expiry_ib": expiry.strftime("%Y%m%d"), "strike": k, "streamer": opts[k].streamer_symbol,
            "qty_plan": qty, "delta": delta, "sizing_rule": rule,
            "grade": sig.grade, "size_fraction": frac, "chop": sig.chop, "early_liquidity": early}, None


def friday_fallback(broker, sig, t, why):
    """Friday fallback TEST (report only): for a Friday-morning entry skipped because no
    same-day strike qualified, the strike, size and estimated price next week's expiry
    would have given, or None. Nothing is bought."""
    if not settings.FRIDAY_FALLBACK_TEST or t.weekday() != 4:
        return None
    start, end = settings.ZERO_DTE_WINDOW
    if not (start <= (t.hour, t.minute) < end) or not why or "strike" not in why:
        return None
    try:
        nxt = contracts.week_friday(t.date() + timedelta(days=7))
        exps = sorted(d for d in broker.chain(sig.ticker).keys() if t.date() < d <= nxt)
        if not exps:
            return None
        pos, why2 = choose_contract(broker, sig, t, expiry=exps[-1])
        if not pos:
            return {"expiry": exps[-1].isoformat(), "none": why2}
        q = broker.quote(pos)
        a = broker.adjust(pos, {"bid": q[0], "ask": q[1], "delta": pos.get("delta")}) if q else None
        px = round((a["bid"] + a["ask"]) / 2, 2) if a else None
        return {"expiry": pos["expiry"], "strike": pos["strike"], "right": pos["right"], "streamer": pos["streamer"],
                "qty": pos["qty_plan"], "price": px, "delta": pos.get("delta"), "size_fraction": pos.get("size_fraction"),
                "tv_entry": sig.price, "tv_stop": sig.stop, "tv_target": sig.target}
    except Exception as e:
        log.warning("Friday fallback test for %s failed: %s: %s", sig.ticker, type(e).__name__, e)
        return None


def skip(state, sig, t, reason):
    state.setdefault("skipped", []).append({"t": t.isoformat(), "side": sig.side, "ticker": sig.ticker, "reason": reason})
    state["skipped"] = state["skipped"][-500:]


def off_day_list(ticker, d):
    """True only for a ticker today's list file names as held overnight and not on the list.
    Never blocks a ticker just because it is missing from the file: if a refresh fails halfway,
    a new name can have its alert before the file lists it."""
    try:
        day = json.loads(settings.DAY_LIST_FILE.read_text())
    except (OSError, ValueError):
        return False
    return (day.get("date") == d.isoformat() and ticker in (day.get("held_only") or [])
            and ticker not in (day.get("tickers") or []))


def qqq_flat(sig, t, opening):
    """No entry with QQQ flat (settings.QQQ_FLAT_PCT): QQQ within that % of its open at the
    entry alert. Opening entries are exempt."""
    return bool(settings.QQQ_FLAT_PCT and not opening and sig.qqq
                and t.date().isoformat() >= settings.QQQ_FLAT_FROM
                and abs(sig.qqq[0]) < settings.QQQ_FLAT_PCT)


def loser_exit_due(state, sig, t):
    """Early loser exit (settings.LOSER_EXIT) on a MARK alert: True if this position is to be sold
    now. Checked once per position, at the first MARK from the close of the LOSER_EXIT_BARS-th
    5-minute bar after the entry's bar (up to 10 minutes late, else never). A position at 2R or
    partly sold is left alone. The flag is set when the check passes or lapses; a sale sets it in
    on_loser_exit, so a sale that crashes is checked again at the next MARK."""
    pos = state["positions"].get(sig.ticker)
    if (not settings.LOSER_EXIT or not pos or pos.get("loser_checked") or pos.get("trimmed")
            or pos.get("open_qty") != pos.get("qty") or t.date().isoformat() < settings.LOSER_EXIT_FROM
            or sig.price is None or not pos.get("opened_at")):
        return False
    opened = datetime.fromisoformat(pos["opened_at"]).astimezone(t.tzinfo)
    b0 = opened.replace(second=0, microsecond=0) - timedelta(minutes=opened.minute % 5)
    due = b0 + timedelta(minutes=5 * (settings.LOSER_EXIT_BARS + 1))
    if t < due:
        return False
    r = contracts._stock_r(pos, sig.price)
    if t >= due + timedelta(minutes=10) or r >= settings.LOSER_EXIT_R:
        pos["loser_checked"] = True
        return False
    return True


def on_loser_exit(broker, state, sig, t):
    pos = state["positions"].get(sig.ticker)
    if not pos:
        return
    r = contracts._stock_r(pos, sig.price)
    n = settings.LOSER_EXIT_BARS
    nth = f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n, 'th') }"
    why = (f"loser exit: stock {r:+.2f}R ({sig.price:g}) at the {nth} 5-minute close "
           f"after entry, below {settings.LOSER_EXIT_R:g}R")
    close_position(broker, state, pos, t, why, sig.raw)
    pos["loser_checked"] = True


def on_entry(broker, state, sig, t):
    hm = (t.hour, t.minute)
    if t.weekday() >= 5 or not (settings.ENTRY_START <= hm < settings.ENTRY_END):
        return notify(f"{title('IGNORED')}\n{signal_line(sig)}\nOutside the regular session")
    if sig.ticker in state["positions"]:
        return notify(f"{title('IGNORED')}\n{signal_line(sig)}\nAlready holding <b>{h(describe(state['positions'][sig.ticker]))}</b>")
    if off_day_list(sig.ticker, t.date()):
        why = "not on today's list (its alert is kept only for the exits of a position held overnight)"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if contracts.half_day(t.date()) and t.date().isoformat() not in settings.HALF_DAY_TRADE_DATES:
        why = "half day (13:00 close): no new entries"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if contracts.half_day(t.date()) and hm >= settings.HALF_DAY_ENTRY_END:
        e = settings.HALF_DAY_ENTRY_END
        why = f"half day (13:00 close): no new entries from {e[0]}:{e[1]:02d}"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if check_day_rules(state, t):                  # the day's P&L right now, before adding a trade
        on_day_rule(broker, state, sig, t)
    stopped = contracts.day_stopped(state, t.date())
    if stopped:
        why = f"day rules: no new entries today ({stopped})"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    opening = contracts.is_opening(sig)
    if opening and contracts.openings_today(state, t.date()) >= settings.OPENING_MAX:
        why = f"opening entries: {settings.OPENING_MAX} already taken today"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    day_ref = None
    if not opening and settings.QQQ_DIRECTION_UNTIL and hm < settings.QQQ_DIRECTION_UNTIL and not contracts.with_qqq(sig):
        day_ref = contracts.qqq_day_ref(state, sig, t.date())
        if day_ref is None:
            u = settings.QQQ_DIRECTION_UNTIL
            why = f"before {u[0]}:{u[1]:02d} only trades in the direction of QQQ ({qqq_line(sig)})"
            skip(state, sig, t, why)
            track_reversal("on_blocked", state, sig, t, qqq_flat(sig, t, opening))
            return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if (not opening and settings.NO_ENTRY_WHEN_QQQ_EXIT_DUE and settings.QQQ_OPEN_EXIT and sig.qqq
            and (not settings.QQQ_DIRECTION_UNTIL or hm >= settings.QQQ_DIRECTION_UNTIL)
            and (1 if sig.side == "LONG" else -1) * sig.qqq[0] < 0):
        why = (f"QQQ is {'below' if sig.side == 'LONG' else 'above'} its open ({qqq_line(sig)}): "
               f"the QQQ early exit would sell it at the next 5-minute close")
        skip(state, sig, t, why)
        track_reversal("on_blocked", state, sig, t, qqq_flat(sig, t, opening))
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if qqq_flat(sig, t, opening):
        why = f"QQQ flat: within {settings.QQQ_FLAT_PCT:g}% of its open ({qqq_line(sig)})"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    late = None
    if contracts.late_entry(t):
        if sig.grade in settings.LATE_ENTRY_GRADES:
            late = "overnight"
        elif contracts.market_momentum(sig):
            late = "momentum"
        else:
            why = (f"from {settings.ENTRY_CUTOFF[0]}:{settings.ENTRY_CUTOFF[1]:02d} only "
                   f"{' / '.join(sorted(settings.LATE_ENTRY_GRADES))} setups or a strong market trend in the same direction "
                   f"(this one: {sig.grade or 'no grade'}, {qqq_line(sig)})")
            skip(state, sig, t, why)
            return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if t.weekday() == 4 and hm >= settings.FRIDAY_ENTRY_END:
        why = f"no new entries on Friday from {settings.FRIDAY_ENTRY_END[0]}:{settings.FRIDAY_ENTRY_END[1]:02d}"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if contracts.swing_entry(t):
        swings = sum(contracts.weekend_swing(p) for p in state["positions"].values())
        why = None
        if sig.grade not in settings.FRIDAY_SWING_GRADES:
            why = f"Friday swing: only {' / '.join(sorted(settings.FRIDAY_SWING_GRADES))} setups (this one: {sig.grade or 'no grade'})"
        elif swings >= settings.FRIDAY_SWING_MAX:
            why = f"Friday swing: {swings} already open (max {settings.FRIDAY_SWING_MAX})"
        if why:
            skip(state, sig, t, why)
            return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n\n<b>{h(why)}</b>")
    if sig.stop is not None and contracts.stop_pct(sig.price, sig.stop) < settings.MIN_STOP_PCT:
        why = f"stop too tight: {contracts.stop_pct(sig.price, sig.stop):.2f}% of price (min {settings.MIN_STOP_PCT:g}%)"
        skip(state, sig, t, why)
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\nStop {sig.stop} · Target {sig.target}\n\n<b>{h(why)}</b>")
    streak = contracts.loss_streak(state["closed"], t.date())
    if settings.LOSS_BRAKE and streak >= settings.LOSS_BRAKE:
        if sig.grade in settings.BRAKE_OVERRIDE_GRADES:
            log.info("loss brake (%d in a row) overridden by a %s setup: %s", streak, sig.grade, sig.raw)
        else:
            why = f"loss brake: {streak} stop-outs in a row today (only {', '.join(sorted(settings.BRAKE_OVERRIDE_GRADES))} setups taken)"
            skip(state, sig, t, why)
            return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\nGrade {h(sig.grade or 'none')}\n\n<b>{h(why)}</b>")
    if len(state["positions"]) >= settings.MAX_OPEN_POSITIONS:
        skip(state, sig, t, f"position limit ({settings.MAX_OPEN_POSITIONS} open)")
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\nAlready at the limit of {settings.MAX_OPEN_POSITIONS} open positions")
    pos, why = choose_contract(broker, sig, t)
    if not pos:
        fb = friday_fallback(broker, sig, t, why)
        skip(state, sig, t, why)
        if fb:
            state["skipped"][-1]["fallback_test"] = fb
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\n{h(why)}"
                      + (f"\n\n<i>Test only (not bought): next week's {fb['strike']:g} {'call' if fb['right'] == 'C' else 'put'} "
                         f"({h(fb['expiry'])}) would have been {fb['qty']} × ≈{fb['price'] or 0:.2f}</i>" if fb and fb.get("qty") else ""))
    q = broker.quote(pos)
    if not q:
        skip(state, sig, t, "no quote")
        return notify(f"{title('SKIPPED')}\n{signal_line(sig)}\nNo quote for <b>{h(describe(pos))}</b>")
    nlv, nlv_src = broker.nlv()
    qty = pos.pop("qty_plan")
    held = broker.held_on_ibkr(pos) if settings.EXECUTE else (0, None)
    if held[0] > 0:
        # bug fix 2026-12-05: an entry retried after an error (3 tries, then the pending list) could
        # buy a second time if the first order had filled before the error. A contract IBKR already
        # holds is recorded as this position instead of being bought again.
        filled, avg = held
        note = f"already held on IBKR ({filled}, from an earlier attempt): recorded, not bought again"
    else:
        filled, avg, note = broker.fill("BUY", pos, qty)
    if not filled:
        skip(state, sig, t, f"order not filled: {note}")
        return notify(f"{title('NOT OPENED')}\n{signal_line(sig)}\n<b>{qty} × {h(describe(pos))}</b> · expiry {expiry_label(pos)}\n\n<i>{h(note)}</i>")
    pos.update(side=sig.side, qty=filled, open_qty=filled, avg_cost=avg, tv_entry=sig.price, tv_stop=sig.stop,
               tv_target=sig.target, level=sig.level, opened_at=t.isoformat(), trimmed=False,
               events=[{"t": t.isoformat(), "alert": sig.raw, "action": f"BUY {filled} @ {avg}",
                        "qty": filled, "price": avg, "bid": broker.last_quote[0], "ask": broker.last_quote[1],
                        "quote_source": broker.last_quote[2],
                        **({"quote_adjust": broker.last_adjust} if broker.last_adjust else {})}],
               nlv=nlv, nlv_source=nlv_src, est_entry=avg)
    if late:
        pos["late"] = late
    if opening:
        pos["opening"] = True
    if day_ref is not None:
        pos["qqq_ref"] = day_ref
    state["positions"][sig.ticker] = pos
    notify(f"{title('BOUGHT')}\n"
           f"<b>{filled} × {h(describe(pos))}</b>\n"
           f"Expiry {expiry_label(pos)} · price <b>{avg:.2f}</b>\n\n"
           f"TradingView {signal_line(sig)} @ {sig.price}\n"
           f"Stock: stop {sig.stop} · 2R target <b>{sig.target}</b> · {h(sig.level)} breakout\n"
           + _option_2r_line(pos, sig, filled, avg) + "\n"
           f"Grade <b>{h(sig.grade or 'none (pre-v6 alert)')}</b> → size <b>{pos.get('size_fraction', 0):.1%}</b>"
           + (f" (half: choppy market, QQQ crossed VWAP {sig.chop}×)" if sig.chop is not None else "") + "\n"
           f"Premium <b>${filled * avg * 100:,.0f}</b> = {filled * avg * 100 / nlv:.1%} of ${nlv:,.0f} ({h(nlv_src)})\n"
           f"Strike chosen: delta {abs(pos['delta']) if pos.get('delta') is not None else float('nan'):.2f} · {h(pos.get('sizing_rule', ''))}\n"
           + ("Opening entry (09:35, QQQ's first-bar direction): not sold by the QQQ-open early exit\n" if opening else "")
           + (f"First hour, QQQ {'down' if sig.side == 'LONG' else 'up'} from its open but {'up' if sig.side == 'LONG' else 'down'} on the day "
              f"(yesterday's close {day_ref:.2f}): its QQQ early exit uses yesterday's close\n" if day_ref is not None else "")
           + ("Friday swing: smaller size, next week's expiry, sold at 15:56 if not at 2R\n" if contracts.weekend_swing(pos) else "")
           + ("Late high-conviction entry: sold at 15:56 if not at 2R\n" if late == "overnight" else "")
           + (f"Late entry on strong market momentum ({h(qqq_line(sig))}): sold at 15:56 if not at 2R\n" if late == "momentum" else "")
           + f"<i>{h(note)}</i>")


def _option_2r_line(pos, sig, qty, avg):
    """Option 2R for reference: R = |delta| x stock stop distance per contract."""
    r = contracts.option_r(pos.get("delta"), sig.price, sig.stop)
    if r is None or avg is None:
        return ""
    return (f"Option: 2R target ≈ <b>{avg + 2 * r:.2f}</b> (+{2 * r:.2f} = +${2 * r * 100 * qty:,.0f} on {qty}) · "
            f"at the stock stop ≈ {max(avg - r, 0):.2f} (−${r * 100 * qty:,.0f})\n")


def _sell(broker, state, pos, qty, t, why, alert_raw):
    if settings.EXECUTE:
        real = int(broker.real_position(pos))
        if real < qty:
            log.warning("state says %s open, IBKR holds %s - selling only what is held", qty, real)
            qty = max(real, 0)
    if qty <= 0:
        return 0, None, "nothing held on IBKR"
    filled, avg, note = broker.fill("SELL", pos, qty)
    if not filled:                      # nothing sold: no event (a "SELL 0" would be priced as a fill)
        return 0, None, note
    stock_px = broker.stock_now if broker.stock_now else contracts.mark_price(pos, state.get("marks"))
    pos["open_qty"] -= filled
    pos["proceeds"] = pos.get("proceeds", 0.0) + filled * (avg or 0.0)
    pos["events"].append({"t": t.isoformat(), "alert": alert_raw, "action": f"SELL {filled} @ {avg} ({why})",
                          "qty": filled, "price": avg, "bid": broker.last_quote[0], "ask": broker.last_quote[1],
                          "quote_source": broker.last_quote[2], "why": why, "stock_px": stock_px,
                          **({"quote_adjust": broker.last_adjust} if broker.last_adjust else {})})
    return filled, avg, note


def _close_record(state, pos, t, why):
    pnl = (pos.get("proceeds", 0.0) - pos["qty"] * pos["avg_cost"]) * 100
    state["closed"].append({**pos, "closed_at": t.isoformat(), "close_reason": why, "pnl_usd": round(pnl, 2)})
    del state["positions"][pos["ticker"]]
    return pnl


def on_runner_target(broker, state, sig, t):
    """The runner target (4R, DTS Entry v17.0) with QQQ on the trade's side of VWAP: sell half
    of what is left and let the rest ride the trail (user, 2026-11-04). A single contract
    left can't be split, so it is sold here, as the 4R exit did before."""
    pos = state["positions"].get(sig.ticker)
    if not pos or not pos["trimmed"] or pos.get("runner_trimmed"):
        return log.info("%gR alert for %s with no runner left to trim - ignored", sig.r_multiple, sig.ticker)
    n = contracts.trim_quantity(pos["open_qty"]) or pos["open_qty"]
    label = f"{sig.r_multiple:g}R"
    filled, avg, note = _sell(broker, state, pos, n, t, f"{label} trim", sig.raw)
    if not filled:
        # bug fix 2026-12-05: a sale that sold nothing no longer counts as done; the error path
        # retries it (3 tries, then every minute from the sweep)
        raise RuntimeError(f"{label} sale of {describe(pos)} not filled: {note}")
    pos["runner_trimmed"] = True
    notify(f"{title(f'{label} TARGET HIT')}\n"
           f"<b>SOLD {filled} × {h(describe(pos))}</b> @ <b>{avg:.2f}</b>\n"
           + (f"{pos['open_qty']} left, riding the trail (market with the trade)\n\n" if pos["open_qty"] > 0
              else "Nothing left: the whole position was sold\n\n") +
           f"TradingView: {h(sig.ticker)} reached {sig.price}\n"
           f"<i>{h(note)}</i>")
    if pos["open_qty"] <= 0:
        _close_record(state, pos, t, f"{label} (fully sold)")
        notify(f"{title('CLOSED')}\n<b>{h(describe(pos))}</b>\nFully sold at {label}\n\n<i>P&amp;L follows once prices are confirmed (about 15 min)</i>")


def on_target(broker, state, sig, t):
    if sig.stop is None:                       # "the rest rides the trail": the runner target
        return on_runner_target(broker, state, sig, t)
    pos = state["positions"].get(sig.ticker)
    if not pos or pos["trimmed"]:
        return log.info("2R alert for %s with no untrimmed position - ignored", sig.ticker)
    n = contracts.trim_quantity(pos["open_qty"])
    if n == 0:
        pos["trimmed"] = True
        pos["events"].append({"t": t.isoformat(), "alert": sig.raw, "action": "HOLD at 2R (single contract)"})
        return notify(f"{title('2R TARGET HIT')}\n<b>Holding 1 × {h(describe(pos))}</b>\n"
                      f"A single contract isn't split: it rides to the trail, break-even or stop\n\n"
                      f"TradingView: {h(sig.ticker)} reached {sig.price}")
    filled, avg, note = _sell(broker, state, pos, n, t, "2R trim", sig.raw)
    if not filled:
        # bug fix 2026-12-05: marking it trimmed made the unsold position a "runner past 2R"
        # (kept by the protect sale, exempt from the QQQ exit, held overnight). Now it stays a
        # not-yet-2R trade and the error path retries the sale.
        raise RuntimeError(f"2R sale of {describe(pos)} not filled: {note}")
    pos["trimmed"] = True
    notify(f"{title('2R TARGET HIT')}\n"
           f"<b>SOLD {filled} × {h(describe(pos))}</b> @ <b>{avg:.2f}</b>\n"
           + (f"{pos['open_qty']} left, riding to the trail or break-even\n\n" if pos["open_qty"] > 0
              else "Nothing left: the whole position was sold\n\n") +
           f"TradingView: {h(sig.ticker)} reached {sig.price}\n"
           f"<i>{h(note)}</i>")
    if pos["open_qty"] <= 0:
        pnl = _close_record(state, pos, t, "2R (fully sold)")
        notify(f"{title('CLOSED')}\n<b>{h(describe(pos))}</b>\nFully sold at 2R\n\n<i>P&amp;L follows once prices are confirmed (about 15 min)</i>")


def real_entry_price(pos):
    """The entry's real 1-minute price once reprice.py has it (about 21 minutes after the fill:
    the sweep prices open positions' entries too), else None."""
    from day_trading_setup.executor import reprice
    if not pos.get("events"):
        return None
    try:
        done = json.loads(reprice.reprice_path("paper" if settings.EXECUTE else "dry").read_text())
    except (OSError, ValueError):
        return None
    return (done.get(reprice.event_key(pos, pos["events"][0])) or {}).get("true")


def check_entry_price(pos):
    """(price, label) the 2-hour check compares with. Bug fix 2026-12-05 (user): it used the
    estimate made at the fill (est_entry), never replaced by the real price, so the rule judged one
    estimate against another (6 of 45 checks Nov 12-Dec 4 would have gone the other way with the
    real entry: Nov 30 SPCX / AVGO / NVDA, Dec 3 JPM sold; Nov 17 WMT, Nov 30 AMAT held). Now:
    with real orders the broker's fill price; otherwise the real 1-minute price once known; the
    estimate only before that."""
    if settings.EXECUTE:
        return pos["avg_cost"], ""
    real = real_entry_price(pos)
    if real:
        return real, " (real)"
    return pos.get("est_entry") or pos["avg_cost"], " (estimate)"


def on_check(broker, state, sig, t):
    """The time limit (live from TIME_LIMIT_LIVE_FROM): DTS Entry's 2-hour check. A trade
    that has sold nothing yet (no 2R) is closed if its option is below the entry price,
    estimated at the alert's live stock price; otherwise it is held and noted."""
    pos = state["positions"].get(sig.ticker)
    if not pos or pos["side"] != sig.side:
        return log.info("2-hour check for %s with no matching position - ignored", sig.ticker)
    if t.date().isoformat() < settings.TIME_LIMIT_LIVE_FROM:
        return log.info("2-hour check for %s before the time limit goes live - ignored", sig.ticker)
    held = (t - datetime.fromisoformat(pos["opened_at"]).astimezone(NY)).total_seconds() / 60
    if pos["trimmed"] or pos["open_qty"] < pos["qty"]:
        return log.info("2-hour check for %s: already sold at 2R - nothing to do", sig.ticker)
    if held < settings.TIME_LIMIT_MIN - settings.TIME_LIMIT_EARLY_MIN:
        return log.info("2-hour check for %s after only %.0f min - ignored", sig.ticker, held)
    if (t.hour, t.minute) >= settings.CLOSE_EXIT_FROM:
        return log.info("2-hour check for %s at %s - the close sells it anyway", sig.ticker, t.strftime("%H:%M"))
    q = broker.quote(pos)
    if not q:
        raise RuntimeError(f"no quote for {describe(pos)} at the 2-hour check")
    a = broker.adjust(pos, {"bid": q[0], "ask": q[1], "delta": pos.get("delta")}) or {"bid": q[0], "ask": q[1]}
    now_px = round((a["bid"] + a["ask"]) / 2, 2)
    entry, of = check_entry_price(pos)
    line = f"option ≈{now_px:.2f} vs entry {entry:.2f}{of} (stock {sig.price})"
    if now_px < entry:
        why = f"time limit: no 2R in {settings.TIME_LIMIT_MIN // 60} h and the option below its entry ({line})"
        return close_position(broker, state, pos, t, why, sig.raw)
    pos["events"].append({"t": t.isoformat(), "alert": sig.raw, "action": f"HOLD at the 2-hour check ({line})"})
    notify(f"{title('2-HOUR CHECK')}\n<b>Holding {pos['open_qty']} × {h(describe(pos))}</b>\n"
           f"No 2R yet, but the option is not below its entry: {h(line)}")


def track_reversal(step, *args):
    """The live reversal tracker (2026-12-22) only watches: whatever goes wrong in it is logged
    and never reaches the alert being handled."""
    try:
        from day_trading_setup.executor import reversal_live
        getattr(reversal_live, step)(*args)
    except Exception as e:
        log.warning("reversal tracker failed (%s): %s: %s", step, type(e).__name__, e)


def qqq_exits_due(state, sig, t):
    """Positions the QQQ 5-minute close in `sig` sells (QQQ_OPEN_EXIT), in the session only."""
    if not contracts.in_session(t):
        return []
    return [p for p in state["positions"].values() if contracts.qqq_open_exit_due(p, sig.price, sig.stop, t)]


def on_qqq_bar(broker, state, sig, t):
    """The early exit (QQQ_OPEN_EXIT, 2026-11-24): a QQQ 5-minute close back through QQQ's
    09:30 open sells every position opened today that has not reached 2R and that the move
    goes against. A failed sale is retried by the next 5-minute bar if QQQ is still there."""
    for pos in qqq_exits_due(state, sig, t):
        side = "below" if pos["side"] == "LONG" else "above"
        if pos.get("qqq_ref"):
            why = f"early exit: QQQ closed {side} yesterday's close before 2R (QQQ {sig.price:.2f} vs {pos['qqq_ref']:.2f})"
        else:
            why = f"early exit: QQQ closed back {side} its 09:30 open before 2R (QQQ {sig.price:.2f} vs its open {sig.stop:.2f})"
        close_position(broker, state, pos, t, why, sig.raw)


def check_day_rules(state, t):
    """Day rules (D4) on the day's P&L now: True if they stop the day (state["day_stop"] is set)."""
    if contracts.day_stopped(state, t.date()) or not contracts.in_session(t):
        return False
    stop = contracts.day_rule_due(state, t.date(), contracts.day_units(state, t.date()), (t.hour, t.minute))
    if not stop:
        return False
    state["day_stop"] = {"date": t.date().isoformat(), "why": stop, "t": t.isoformat()}
    log.info("day rules: %s", stop)
    return True


def on_day_rule(broker, state, sig, t):
    """Day rules (D4): sell and stop new entries for the day. The protect sale keeps runners past
    2R (DAY_PROTECT_KEEP_RUNNERS); the loss limit sells everything."""
    why = state["day_stop"]["why"]
    keep = settings.DAY_PROTECT_KEEP_RUNNERS and why.startswith("green day protected")
    n = kept = 0
    for pos in list(state["positions"].values()):
        if keep and pos.get("trimmed"):
            kept += 1
            pos["events"].append({"t": t.isoformat(), "alert": sig.raw, "action": "HOLD (day rules: runner past 2R kept)"})
            continue
        close_position(broker, state, pos, t, f"day rules: {why}", sig.raw)
        n += 1
    notify(f"{title('DAY STOP')}\n<b>{h(why)}</b>\n{n} open position(s) sold"
           + (f"; {kept} runner(s) past 2R kept, stop at break-even" if kept else "")
           + "; no new entries for the rest of the day")


def queue_close(state, pos, t, why, alert_raw):
    """Bug fix 2026-12-05: a close that sold nothing or only part (no quote, no fill) was reported
    and then forgotten - only crashes were retried - so the rest stayed open until the 15:56 sweep.
    It now goes on the pending list and the sweep retries it every minute (retry_pending).
    One item per position. Returns True if it was added now, False if it was already queued (a
    retry that still fails is then logged, not sent again)."""
    pending = state.setdefault("pending", [])
    if any(x.get("close") == pos["ticker"] and x.get("opened_at") == pos.get("opened_at") for x in pending):
        return False
    pending.append({"close": pos["ticker"], "opened_at": pos.get("opened_at"), "why": why,
                    "raw": alert_raw, "t": t.isoformat(), "tries": 0})
    return True


def close_position(broker, state, pos, t, why, alert_raw):
    filled, avg, note = _sell(broker, state, pos, pos["open_qty"], t, why, alert_raw)
    if pos["open_qty"] > 0:
        if not queue_close(state, pos, t, why, alert_raw):
            return log.info("close of %s still incomplete (%d open, retried every minute): %s", pos["ticker"], pos["open_qty"], note)
        return notify(f"{title('CLOSE INCOMPLETE')}\n<b>{h(describe(pos))}</b>\n<b>{pos['open_qty']} still open</b>\nReason: {h(why)}\n\n<i>{h(note)}</i>"
                      "\n<i>Retrying the sale every minute.</i>")
    pnl = _close_record(state, pos, t, why)
    price = f"{avg:.2f}" if avg else "-"
    notify(f"{title('CLOSED')}\n"
           f"<b>{h(describe(pos))}</b>\n"
           f"Sold {filled} @ <b>{price}</b>\n"
           f"Reason: {h(why)}\n\n"
           f"<i>P&amp;L follows once prices are confirmed (about 15 min)</i>")


def _results_due(state, t):
    from day_trading_setup.executor import reprice
    return [p for p in state["closed"] if not p.get("result_sent") and p.get("closed_at", "") >= settings.RESULTS_FROM
            and datetime.fromisoformat(p["closed_at"]) <= t - reprice.DELAY]


def _trims_due(state, t):
    """(position, 2R- or 4R-sale event) pairs due a 2R / 4R RESULT message: the sale's prices
    can be confirmed and the trade's own RESULT is not about to cover it."""
    from day_trading_setup.executor import reprice
    cutoff = t - reprice.DELAY
    held = list(state["positions"].values()) + [
        p for p in state["closed"] if not p.get("result_sent") and datetime.fromisoformat(p["closed_at"]) > cutoff]
    return [(p, ev) for p in held for ev in p["events"]
            if _TRIM.search(ev["action"]) and not ev.get("result_sent")
            and ev["t"] >= settings.TRIM_RESULTS_FROM and datetime.fromisoformat(ev["t"]) <= cutoff]


_TRIM = re.compile(r"\((\d+(?:\.\d+)?R) trim\)")


def _entries_due(state, t):
    """Open positions (dry run) whose entry can be priced from 1-minute history but isn't yet, so
    the 2-hour check can use the real entry price (bug fix 2026-12-05). Each is fetched once: a
    fill the candles can't price is not retried here (reprice.run's own rules)."""
    from day_trading_setup.executor import reprice
    if settings.EXECUTE or not state["positions"]:
        return []
    try:
        done = json.loads(reprice.reprice_path("dry").read_text())
    except (OSError, ValueError):
        done = {}
    return [p for p in state["positions"].values() if p.get("events")
            and reprice.event_key(p, p["events"][0]) not in done
            and datetime.fromisoformat(p["events"][0]["t"]) <= t - reprice.READY]


def prefetch_results(t):
    """Fetch 1-minute prices for trades due a RESULT message. Network, up to a
    minute, so it runs before the lock: alerts are never held up by it."""
    from day_trading_setup.executor import reprice
    try:
        state = load_state()
        if _results_due(state, t) or _trims_due(state, t) or _entries_due(state, t):
            reprice.run("paper" if settings.EXECUTE else "dry")
    except Exception as e:
        log.warning("reprice failed, results retried next minute: %s: %s", type(e).__name__, e)


_USER_DECISION = re.compile(r"\s*\(user decision[^)]*\)|;\s*user decision[^);]*", re.I)


def plain_note(note):
    """A journal note as Telegram shows it: without "user decision, <date>" references (user, 2026-12-04)."""
    return _USER_DECISION.sub("", note)


def confirm_results(state, t):
    """Send each closed trade's P&L once its fills can be priced from 1-minute
    option history (the live quotes are ~15 minutes delayed): the CLOSED message
    carries no P&L; this RESULT message follows about 16 minutes after the exit
    (user, 2026-10-19). Realistic P&L, as in the journal: true price, buys plus and
    sells minus half the spread."""
    from day_trading_setup.executor import journal, reprice
    due, trims = _results_due(state, t), _trims_due(state, t)
    if not due and not trims:
        return False
    rp = reprice.reprice_path("paper" if settings.EXECUTE else "dry")
    repriced = json.loads(rp.read_text()) if rp.exists() else {}
    lines = journal._log_lines()
    px = lambda leg: leg.get("true") if leg.get("true") is not None else leg.get("price")
    for p, ev in trims:
        if not (reprice.event_key(p, p["events"][0]) in repriced and reprice.event_key(p, ev) in repriced):
            continue                          # prices not fetched yet: next minute
        e = journal.trade_entry(p, datetime.fromisoformat(ev["t"]).astimezone(NY).date(), lines, repriced)
        sale = next((s for s in e["sells"] if s["t"] == ev["t"]), None)
        if sale is None:
            continue
        pnl = round(sale["qty"] * (px(sale) - px(e["buy"])) * 100)
        left = p.get("open_qty", 0) if p in state["positions"].values() else 0
        k = _TRIM.search(ev["action"]).group(1)
        notify(f"{title(f'{k} RESULT')}\n<b>{h(describe(p))}</b>\n"
               f"Bought {e['buy']['qty']} @ <b>{px(e['buy']):.2f}</b> · sold {sale['qty']} @ <b>{px(sale):.2f}</b> ({k})\n\n"
               f"{k} sale P&amp;L: <b>{money(pnl)}</b>"
               + (f" · {left} still open" if left else "") +
               "\n<i>confirmed at market prices (1-minute option prices)</i>")
        ev["result_sent"] = True
        ev["pnl_confirmed"] = pnl
    for p in due:
        if not all(reprice.event_key(p, ev) in repriced for ev in reprice.fills(p)):
            continue                          # prices not fetched yet: next minute
        e = journal.trade_entry(p, datetime.fromisoformat(p["closed_at"]).astimezone(NY).date(), lines, repriced)
        fills = f"Bought {e['buy']['qty']} @ <b>{px(e['buy']):.2f}</b> · " + ", ".join(
            f"sold {s['qty']} @ <b>{px(s):.2f}</b> ({h(s['kind'])})" for s in e["sells"])
        note = plain_note("; ".join(e["notes"])) if e["notes"] else "confirmed at market prices (1-minute option prices)"
        notify(f"{title('RESULT')}\n<b>{h(describe(p))}</b>\n{fills}\n\n"
               f"Trade P&amp;L: <b>{money(e['pnl_real'])}</b>\n<i>{h(note)}</i>")
        p["result_sent"] = True
        p["pnl_confirmed"] = e["pnl_real"]
    return True


EXIT_AFTER_ENTRY_MIN_S = 60    # a TradingView exit this soon after our entry belongs to its previous trade


def stale_exit(pos, sig, t):
    """Why a TradingView exit alert is not for this position, else None (fixed 2026-12-03).
    TradingView can close yesterday's runner and open a new trade in the same bar; the old
    trade's EXIT then arrives seconds after the new entry (Dec 1 PANW: EXIT LONG on our short;
    Dec 2 AMD and PLTR: the Dec 1 runners' exits). TradingView checks a new trade's exits only
    from the next bar, so a real exit can't come within a minute of the entry."""
    if sig.side and pos.get("side") and sig.side != pos["side"]:
        return f"it is for a {sig.side.lower()} and this position is a {pos['side'].lower()}"
    try:
        age = (t - datetime.fromisoformat(pos["opened_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None
    if 0 <= age < EXIT_AFTER_ENTRY_MIN_S:
        return f"it came {age:.0f} s after this entry, so it belongs to TradingView's previous {pos['ticker']} trade"
    return None


def on_exit(broker, state, sig, t):
    pos = state["positions"].get(sig.ticker)
    if not pos:
        return log.info("exit alert for %s with no open position - ignored", sig.ticker)
    stale = stale_exit(pos, sig, t)
    if stale:
        pos.setdefault("events", []).append({"t": t.isoformat(), "alert": sig.raw, "action": f"IGNORED exit: {stale}"})
        return log.info("exit alert for %s ignored: %s", sig.ticker, stale)
    why = f"TradingView {sig.reason} @ {sig.price}"
    if sig.reason == "WEAK":                   # DTS Entry v17.0: runner sold early, at 3R
        why += " (QQQ against the trade)"
    close_position(broker, state, pos, t, why, sig.raw)


ALERT_ATTEMPTS = 3
ALERT_RETRY_PAUSE = 5          # seconds between attempts
PENDING_GIVE_UP = 60           # sweep retries (about an hour) before telling the user


def retry_pending(state, t):
    """Retry exits / 2R sales that failed: called every minute by the sweep job.
    Returns True if anything changed."""
    pending = state.get("pending") or []
    if not pending:
        return False
    n0 = len(pending)          # items queue_close adds during this pass are kept at the end
    keep = []
    for item in pending[:n0]:
        if item.get("close"):  # a close that sold nothing or only part (bug fix 2026-12-05)
            if not _retry_close(state, item, t):
                keep.append(item)
            continue
        sig = signals.parse(item["raw"])
        if sig.kind == "ENTRY":
            # an entry that failed on a timeout (2026-12-03, ANT Dec 2): retried each minute until
            # BACKFILL_ENTRY_MAX_MIN after its alert, like the missed-alert backup
            age_min = (t - datetime.fromisoformat(item["t"])).total_seconds() / 60
            if sig.ticker in state["positions"]:
                log.info("pending entry %s dropped: %s is already held", item["raw"], sig.ticker)
                continue
            if age_min > settings.BACKFILL_ENTRY_MAX_MIN:
                notify(f"{title('NOT BOUGHT')}\n{signal_line(sig)}\n\nThe entry kept failing for "
                       f"{settings.BACKFILL_ENTRY_MAX_MIN} minutes after its alert ({h(item['t'][11:16])} ET), so it is dropped.")
                log.info("pending entry %s dropped after %.1f min", item["raw"], age_min)
                continue
            broker = Broker()
            try:
                broker.connect()
                broker.stock_now = sig.price
                on_entry(broker, state, sig, t)
                log.info("pending entry %s handled on retry %d", item["raw"], item["tries"] + 1)
            except Exception as e:
                item["tries"] += 1
                log.warning("pending entry %s still failing (%s: %s)", item["raw"], type(e).__name__, e)
                keep.append(item)
            finally:
                broker.close()
            continue
        if sig.ticker not in state["positions"]:
            log.info("pending %s dropped: no open position any more", item["raw"])
            continue
        broker = Broker()
        try:
            broker.connect()
            broker.stock_now = sig.price
            {"TARGET": on_target, "EXIT": on_exit, "CHECK": on_check}[sig.kind](broker, state, sig, t)
            log.info("pending %s handled on retry %d", item["raw"], item["tries"] + 1)
        except Exception as e:
            item["tries"] += 1
            log.warning("pending %s still failing (%s: %s)", item["raw"], type(e).__name__, e)
            if item["tries"] == PENDING_GIVE_UP:
                notify(f"{title('⚠️ EXIT STILL FAILING')}\n<code>{h(item['raw'][:120])}</code>\n\n"
                       f"Tried {item['tries']} times since {h(item['t'][11:16])} ET - check the position by hand.")
            keep.append(item)
        finally:
            broker.close()
    state["pending"] = keep + pending[n0:]
    return True


def _retry_close(state, item, t):
    """One retry of a queued close. True when it is done (sold, or the position is gone)."""
    same = lambda: (state["positions"].get(item["close"]) or {}).get("opened_at") == item.get("opened_at")
    pos = state["positions"].get(item["close"])
    if not pos or not same() or pos.get("open_qty", 0) <= 0:
        log.info("pending close of %s dropped: no open position any more", item["close"])
        return True
    if not contracts.in_session(t):     # only while the market is open (no sales on overnight quotes)
        return False
    broker = Broker()
    try:
        broker.connect()
        broker.stock_now = contracts.mark_price(pos, state.get("marks"))
        close_position(broker, state, pos, t, item["why"], item.get("raw") or "retry")
    except Exception as e:
        log.warning("pending close of %s still failing (%s: %s)", item["close"], type(e).__name__, e)
    finally:
        broker.close()
    if not same():
        log.info("pending close of %s done on retry %d", item["close"], item["tries"] + 1)
        return True
    item["tries"] += 1
    if item["tries"] == PENDING_GIVE_UP:
        notify(f"{title('⚠️ EXIT STILL FAILING')}\n<b>{h(describe(pos))}</b>: {pos['open_qty']} still open\n"
               f"Reason: {h(item['why'])}\n\nTried {item['tries']} times since {h(item['t'][11:16])} ET - check the position by hand.")
    return False


def sweep(broker, state, t):
    """Every minute in the session: the 0DTE time stop (no 2R within
    ZERO_DTE_TIME_STOP_MIN minutes). At 15:56 ET (12:56 on a half day): anything expiring
    today; anything past the max hold if TradingView's TIME alert never arrived; and anything
    that has not reached 2R (only runners past 2R are held overnight)."""
    if not contracts.in_session(t):
        return
    for pos in list(state["positions"].values()):
        if contracts.time_stop_due(pos, t):
            close_position(broker, state, pos, t,
                           f"0DTE time stop: no 2R within {settings.ZERO_DTE_TIME_STOP_MIN} min", "time stop")
    due_at = contracts.sweep_at(t.date())
    if (t.hour, t.minute) < due_at:
        return
    at = f"{due_at[0]}:{due_at[1]:02d}"
    earn = {}
    if settings.NO_OVERNIGHT_INTO_EARNINGS and state["positions"]:
        try:
            earn = broker.earnings({p["ticker"] for p in state["positions"].values()})
        except Exception as e:
            log.warning("earnings dates unavailable, overnight holds not checked for earnings: %s: %s", type(e).__name__, e)
    for pos in list(state["positions"].values()):
        exp = date.fromisoformat(pos["expiry"])
        held = contracts.sessions_held(datetime.fromisoformat(pos["opened_at"]).date(), t.date())
        if exp <= t.date():
            close_position(broker, state, pos, t, f"expiry day, closed by the {at} sweep", "sweep")
        elif held >= settings.MAX_HOLD_SESSIONS:
            close_position(broker, state, pos, t, f"held {held} sessions, closed by the {at} sweep", "sweep")
        elif contracts.earnings_before_next_session(*earn.get(pos["ticker"], (None, None)), t.date()):
            rd, tod = earn[pos["ticker"]]
            close_position(broker, state, pos, t, f"earnings {rd:%a %d %b} {tod or '(time not set)'}: no overnight hold, closed by the {at} sweep", "sweep")
        elif contracts.close_before_overnight(pos):
            strong = (state.get("strong_close") or {}).get(pos["ticker"])
            if not contracts.strong_close_holds(pos, strong, t):
                close_position(broker, state, pos, t, f"no overnight hold before 2R: closed by the {at} sweep", "sweep")
            elif pos.get("held_strong") != t.date().isoformat():
                pos["held_strong"] = t.date().isoformat()
                pos["events"].append({"t": t.isoformat(), "alert": strong["raw"], "action": "HOLD overnight (strong close)"})
                notify(f"{title('HELD OVERNIGHT')}\n<b>{pos['open_qty']} × {h(describe(pos))}</b>\n"
                       f"Not yet 2R, but closing strong: held overnight (stop and trail as usual)\n\n"
                       f"<i>{h(strong['raw'][len('DTS: '):])}</i>")


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--message")
    ap.add_argument("--received", help="ISO time the alert was received (default: now)")
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)

    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(settings.LOG_DIR / "dts_executor.log"), logging.StreamHandler()])
    for noisy in ("tastytrade", "websockets", "httpx", "httpcore", "ib_insync", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings.STATE_DIR.mkdir(parents=True, exist_ok=True)

    if a.sweep:
        try:                                       # missed-alert backup (2026-11-11), before the lock:
            from day_trading_setup.executor import backfill   # a re-sent alert queues behind this sweep
            backfill.run(now_ny(), notify)
        except Exception as e:
            log.warning("missed-alert backup failed: %s: %s", type(e).__name__, e)
        prefetch_results(datetime.fromisoformat(a.received).astimezone(NY) if a.received else now_ny())
    with fsio.open_lock() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)          # one alert at a time, in arrival order
        state = load_state()
        if a.status:
            print(json.dumps({"mode": mode_tag(), "open": state["positions"], "closed": state["closed"][-10:]}, indent=2))
            return 0
        t = datetime.fromisoformat(a.received).astimezone(NY) if a.received else now_ny()

        if a.sweep:
            check_tws_port(t)
            if retry_pending(state, t):
                save_state(state)
            if confirm_results(state, t):
                save_state(state)
            due = [p for p in state["positions"].values()
                   if contracts.time_stop_due(p, t) or (t.hour, t.minute) >= contracts.sweep_at(t.date())]
            if not due or not contracts.in_session(t):      # connect to the brokers only when something is due
                return 0
            broker = Broker()
            try:
                broker.connect()
                sweep(broker, state, t)
            finally:
                broker.close()
                save_state(state)
            return 0

        sig = signals.parse(a.message or "")
        if sig.kind in ("IGNORED", "APLUS"):
            log.info("%s alert, no action: %s", sig.kind, sig.raw)
            return 0
        if sig.kind == "STRONG":                   # read by the 15:56 sweep (rule C)
            state.setdefault("strong_close", {})[sig.ticker] = {"side": sig.side, "t": t.isoformat(), "raw": sig.raw}
            log.info("strong close recorded: %s", sig.raw)
            save_state(state)
            return 0
        key = hashlib.sha1(f"{sig.raw}|{t.strftime('%Y-%m-%d %H')}:{t.minute // 5}".encode()).hexdigest()
        if key in state["processed"]:
            log.info("duplicate alert ignored: %s", sig.raw)
            return 0
        state["processed"][key] = t.isoformat()
        if sig.kind == "MARK":                     # v23.0: live price of an open trade, for the day rules
            if sig.ticker not in state["positions"]:
                return 0                           # TradingView holds a trade the executor skipped: nothing to do
            state.setdefault("marks", {})[sig.ticker] = {"t": t.isoformat(), "price": sig.price}
            if check_day_rules(state, t):
                pass                               # on_day_rule sells (this position too)
            elif loser_exit_due(state, sig, t):
                sig = signals.Signal("LOSER", ticker=sig.ticker, price=sig.price, raw=sig.raw)
            else:
                save_state(state)
                return 0
        if sig.kind == "QQQBAR":                   # every 5-minute close; connect only when it sells something
            state["qqq_bar"] = {"t": t.isoformat(), "close": sig.price, "open": sig.stop}
            # the day's latest QQQ close: the last one of a session is its close (QQQ_UP_ON_DAY)
            qc = state.setdefault("qqq_close", {})
            qc[t.date().isoformat()] = {"t": t.isoformat(), "close": sig.price}
            for old_day in sorted(qc)[:-10]:
                del qc[old_day]
            track_reversal("on_bar", state, sig, t)
            # the day rules run on this bar too: it arrives every 5 minutes even with nothing open
            # (MARK alerts only come while a position is), so a closed-out -4u day is still stopped
            if check_day_rules(state, t):
                sig = signals.Signal("MARK", ticker="QQQ", price=sig.price, raw=sig.raw)
            elif not qqq_exits_due(state, sig, t):
                save_state(state)
                return 0
        if sig.kind in ("TARGET", "EXIT", "CHECK") and sig.ticker not in state["positions"]:
            log.info("%s alert for %s with no open position - ignored", sig.kind, sig.ticker)
            save_state(state)
            return 0

        # Retry a failed alert (2026-10-22: a CRWD trail exit was lost to one ReadTimeout and
        # the runner stayed open a day). Each attempt reconnects. An exit / 2R sale that still
        # fails is queued, and the every-minute sweep keeps retrying it.
        err = None
        for attempt in range(ALERT_ATTEMPTS):
            broker = Broker()
            try:
                broker.connect()
                broker.stock_now = sig.price if sig.kind not in ("QQQBAR", "MARK") else None   # one price for many stocks
                {"ENTRY": on_entry, "TARGET": on_target, "EXIT": on_exit, "CHECK": on_check,
                 "QQQBAR": on_qqq_bar, "MARK": on_day_rule, "LOSER": on_loser_exit}[sig.kind](broker, state, sig, t)
                err = None
                break
            except Exception as e:
                err = e
                log.exception("failed handling %s (attempt %d of %d)", sig.raw, attempt + 1, ALERT_ATTEMPTS)
            finally:
                broker.close()
                save_state(state)
            time.sleep(ALERT_RETRY_PAUSE)
        if err is not None:
            queued = sig.kind in ("TARGET", "EXIT", "CHECK") and sig.ticker in state["positions"]
            entry_queued = sig.kind == "ENTRY" and sig.ticker not in state["positions"]
            if queued or entry_queued:
                state.setdefault("pending", []).append({"raw": sig.raw, "t": t.isoformat(), "tries": ALERT_ATTEMPTS})
                save_state(state)
            notify(f"{title('ERROR')}\nAlert: <code>{h(sig.raw[:120])}</code>\n\n<b>{type(err).__name__}</b> {h(err)}"
                   + ("\n\n<i>Failed after %d tries; retrying every minute until it goes through.</i>" % ALERT_ATTEMPTS if queued
                      else "\n\n<i>Failed after %d tries; retrying every minute for up to %d minutes after the alert.</i>"
                      % (ALERT_ATTEMPTS, settings.BACKFILL_ENTRY_MAX_MIN) if entry_queued
                      else "\n\n<i>Failed after %d tries.</i>" % ALERT_ATTEMPTS))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
