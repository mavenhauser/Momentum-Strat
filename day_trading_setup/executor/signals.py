"""Parse DTS Entry alert messages into events.

TradingView decides every entry, stop, target and exit; these messages are the
only input the executor acts on. Formats are produced by
day_trading_setup/pine/dts_3_entry_signals.pine:

  DTS: LONG NVDA @ 177.16 | stop 176.40 | target 178.68 (2R) | ORH breakout + 8 EMA retest | grade A+ OUTSIDE
  DTS: NVDA hit 2R target @ 178.68 - take partial, stop to break-even 177.16
  DTS: NVDA hit 4R target @ 180.20 - take partial, the rest rides the trail      (v17.0)
  DTS: EXIT LONG NVDA (STOP) @ 176.40          (STOP / BE / TRAIL / RUNNER / WEAK / EOD / TIME)
  DTS: A+ OUTSIDE LONG NVDA @ 177.20 - watch for the 8 EMA retest entry
  DTS: STRONG CLOSE LONG NVDA @ 179.10 | daily 8 EMA 175.20 | range 88% | 15:00 178.40   (v14.0)
  DTS: EXTENDED SHORT GEV @ 812.47 - already 4.2R from the open, no entry | grade A+ OUTSIDE   (v18.0; logged, no action)
  DTS: SHORT MU @ 731.20 | stop 738.90 | target 715.80 (2R) | ORL breakout + VWAP band retest | trend day | QQQ ... | grade A+ OUTSIDE   (v19.0 trend-day entry; parsed as ENTRY)
  DTS: CHECK LONG MU @ 795.10 | 2h without 2R | entry 790.00   (v20.0: the time limit's 2-hour check, live price)
  DTS: MARK LONG NVDA @ 180.12                (v23.0: every 5-minute close while the trade is open; day rules)
  DTS: QQQ 5M CLOSE 650.12 | open 640.05 | bar 10:50 | high 650.40 | low 649.10 | VWAP 645.33 | range20 8.12      (DTS QQQ Open alert on QQQ, every 5-minute close; 2026-11-24: the early exit)
"""
import re
from dataclasses import dataclass, field
from typing import Optional

_NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_TICK = r"([A-Z0-9.!_-]+)"

_ENTRY = re.compile(rf"^DTS: (LONG|SHORT) {_TICK} @ {_NUM} \| stop {_NUM} \| target {_NUM} \({_NUM}R\) \| (\w+) breakout")
_TARGET = re.compile(rf"^DTS: {_TICK} hit {_NUM}R target @ {_NUM} - take partial, stop to break-even {_NUM}")
_RUNNER_TARGET = re.compile(rf"^DTS: {_TICK} hit {_NUM}R target @ {_NUM} - take partial, the rest rides the trail")   # since v17.0 (2026-11-04)
_EXIT = re.compile(rf"^DTS: EXIT (LONG|SHORT) {_TICK} \((STOP|BE|TRAIL|RUNNER|WEAK|EOD|TIME)\) @ {_NUM}")
_GRADE = re.compile(r"\| grade (A\+|A|B|C) (OUTSIDE|inside)\s*$")   # since DTS Entry v6.0 (2026-10-16)
_CHOP = re.compile(r"\| choppy \(QQQ crosses (\d+)\)")   # since DTS Entry v13.0 (2026-10-22): half size
_QQQ = re.compile(r"\| QQQ ([+-]?\d+(?:\.\d+)?)% \(1h ([+-]?\d+(?:\.\d+)?)%\) (above|below) VWAP")   # since v15.0 (2026-10-30)
_APLUS = re.compile(rf"^DTS: A\+ OUTSIDE (LONG|SHORT) {_TICK} @ {_NUM}")
_STRONG = re.compile(rf"^DTS: STRONG CLOSE (LONG|SHORT) {_TICK} @ {_NUM}")   # since v14.0 (2026-10-26)
_CHECK = re.compile(rf"^DTS: CHECK (LONG|SHORT) {_TICK} @ {_NUM}")
_MARK = re.compile(rf"^DTS: MARK (LONG|SHORT) {_TICK} @ {_NUM}")   # v23.0 (2026-11-26): live price of an open trade
_QQQMORE = re.compile(rf"\| bar (\d\d:\d\d) \| high {_NUM} \| low {_NUM} \| VWAP {_NUM} \| range20 {_NUM}")   # script v1.1 (2026-12-22): the reversal tracker
_QQQBAR = re.compile(rf"^DTS: QQQ 5M CLOSE {_NUM} \| open {_NUM}")   # 2026-11-24: QQQ back through its open   # since v20.0 (2026-11-14): 2-hour time-limit check


def _f(x):
    return float(x.replace(",", ""))


@dataclass
class Signal:
    kind: str                      # ENTRY / TARGET / EXIT / CHECK / MARK / QQQBAR / APLUS / STRONG / IGNORED
    ticker: Optional[str] = None
    side: Optional[str] = None     # LONG / SHORT
    price: Optional[float] = None  # entry, target or exit price on TradingView
    stop: Optional[float] = None
    target: Optional[float] = None
    r_multiple: Optional[float] = None
    level: Optional[str] = None    # ORH / PMH / PDH / PWH / ORL / ...
    reason: Optional[str] = None   # exit reason
    grade: Optional[str] = None    # entry's setup grade: "A+ OUTSIDE", "A inside", ... (None before v6.0)
    chop: Optional[int] = None     # QQQ VWAP crosses when the market was flagged choppy (None = not choppy)
    qqq: Optional[tuple] = None    # (% from the open, % over the last hour, above VWAP?) at the entry (None before v15.0)
    bar: Optional[tuple] = None    # QQQBAR since script v1.1: (close time "HH:MM", high, low, VWAP, 20-day average range)
    raw: str = field(default="", repr=False)


def parse(message: str) -> Signal:
    text = (message or "").strip()
    m = _ENTRY.match(text)
    if m:
        return Signal("ENTRY", ticker=m.group(2), side=m.group(1), price=_f(m.group(3)), stop=_f(m.group(4)),
                      target=_f(m.group(5)), r_multiple=_f(m.group(6)), level=m.group(7),
                      grade=(lambda g: f"{g.group(1)} {g.group(2)}" if g else None)(_GRADE.search(text)),
                      chop=(lambda c: int(c.group(1)) if c else None)(_CHOP.search(text)),
                      qqq=(lambda q: (float(q.group(1)), float(q.group(2)), q.group(3) == "above") if q else None)(_QQQ.search(text)),
                      raw=text)
    m = _TARGET.match(text)
    if m:
        return Signal("TARGET", ticker=m.group(1), r_multiple=_f(m.group(2)), price=_f(m.group(3)),
                      stop=_f(m.group(4)), raw=text)
    m = _RUNNER_TARGET.match(text)
    if m:
        return Signal("TARGET", ticker=m.group(1), r_multiple=_f(m.group(2)), price=_f(m.group(3)), raw=text)
    m = _EXIT.match(text)
    if m:
        return Signal("EXIT", ticker=m.group(2), side=m.group(1), reason=m.group(3), price=_f(m.group(4)), raw=text)
    m = _CHECK.match(text)
    if m:
        return Signal("CHECK", ticker=m.group(2), side=m.group(1), price=_f(m.group(3)), raw=text)
    m = _MARK.match(text)
    if m:
        return Signal("MARK", ticker=m.group(2), side=m.group(1), price=_f(m.group(3)), raw=text)
    m = _QQQBAR.match(text)
    if m:                              # price = QQQ's 5-minute close, stop = QQQ's 09:30 open
        x = _QQQMORE.search(text)
        return Signal("QQQBAR", ticker="QQQ", price=_f(m.group(1)), stop=_f(m.group(2)),
                      bar=(x.group(1), *(_f(x.group(i)) for i in range(2, 6))) if x else None, raw=text)
    m = _APLUS.match(text)
    if m:
        return Signal("APLUS", ticker=m.group(2), side=m.group(1), price=_f(m.group(3)), raw=text)
    m = _STRONG.match(text)
    if m:
        return Signal("STRONG", ticker=m.group(2), side=m.group(1), price=_f(m.group(3)), raw=text)
    return Signal("IGNORED", raw=text)
