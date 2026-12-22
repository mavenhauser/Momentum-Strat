"""End-of-day Telegram message: the day's P&L and the total account size.

User decision 2026-12-22: after the nightly journal is written, send one message with the
day's P&L (as-if, the journal's headline) and the account size. The figures come from the
journal itself, so the message can never disagree with the page:

    account size = starting balance + every day's summary.pnl_real up to that date

    python -m day_trading_setup.executor.day_message --date 2026-12-22 --days-file FILE          # preview
    python -m day_trading_setup.executor.day_message --date 2026-12-22 --days-file FILE --send

FILE holds the journal's "days" documents, one JSON object per line ({"id": ..., "data": ...}),
as the journal's database query saves them. A date is sent once; --again sends it again (after a
correction). A date with no journal document is reported as a day without trades.
"""
import argparse
import datetime as dt
import json
import sys
import time

from day_trading_setup.executor import fsio, settings

START_BALANCE = 100_000
FIRST_DATE = "2026-12-22"              # nothing earlier is ever sent
SENT_FILE = settings.STATE_DIR / "dts_day_message_sent.json"


def load_days(path):
    days = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            row = json.loads(line)
            data = row.get("data")
            if isinstance(data, dict) and "summary" in data:
                days[row["id"]] = data
    if "2026-10-14" not in days:
        raise SystemExit("the days file is incomplete: the journal's first day (2026-10-14) is missing")
    return days


def money(x):
    return f"{'-' if x < 0 else '+'}${abs(round(x)):,}"


def build(days, date, start=START_BALANCE):
    account = start + sum(d["summary"]["pnl_real"] for k, d in days.items() if k <= date)
    label = dt.date.fromisoformat(date).strftime("%a %b %-d")
    lines = [f"<b>DTS · {label}</b>", ""]
    day = days.get(date)
    if day is None:
        lines.append("No trades today.")
    else:
        s = day["summary"]
        n = len(day.get("trades", []))
        lines.append(f"Day's P&amp;L (as-if): <b>{money(s['pnl_real'])}</b> on {n} trade{'' if n == 1 else 's'}")
        if s.get("pnl_actual") is not None:
            lines.append(f"As traded: {money(s['pnl_actual'])}")
        else:
            lines[-1] = lines[-1].replace("(as-if)", "(as traded, as-if to follow)")
    lines.append(f"Account size: <b>${round(account):,}</b>")
    return "\n".join(lines)


def send(text):
    from src import telegram_client
    for attempt in range(4):
        try:
            telegram_client.send_message(text, parse_mode="HTML")
            return
        except Exception as e:            # never print the error text: it holds the bot's address
            print(f"send attempt {attempt + 1} failed ({type(e).__name__})", file=sys.stderr)
            time.sleep(15)
    raise SystemExit("message NOT sent")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--days-file", required=True)
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--again", action="store_true")
    a = ap.parse_args()
    text = build(load_days(a.days_file), a.date)
    print(text)
    if not a.send:
        return
    if a.date < FIRST_DATE:
        raise SystemExit(f"not sent: messages start with {FIRST_DATE}")
    sent = json.loads(fsio.retry(SENT_FILE.read_text)) if SENT_FILE.exists() else {}
    if a.date in sent and not a.again:
        print("already sent, nothing done")
        return
    send(text)
    sent[a.date] = {"at": dt.datetime.now().isoformat(timespec="seconds"), "text": text}
    fsio.retry(SENT_FILE.write_text, json.dumps(sent, indent=1))
    print("sent")


if __name__ == "__main__":
    main()
