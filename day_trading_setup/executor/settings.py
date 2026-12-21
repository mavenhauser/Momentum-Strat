"""Day Trading Setup executor settings.

Broker credentials, ports and Telegram come from the repo's .env through
src.config (shared with the Momentum Strategy). Everything DTS-specific lives
here so the two systems never step on each other's state or IBKR client id.
"""
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# State and logs live outside iCloud Drive (2026-11-28): ~/Documents, where the repo is, is
# synced by iCloud, which briefly refused file opens while syncing (EDEADLK) and lost alerts
# (see fsio.py). DTS_DATA_DIR overrides the folder.
DATA_DIR = Path(os.environ.get("DTS_DATA_DIR") or Path.home() / ".dts-executor")
STATE_DIR = DATA_DIR / "state"
STATE_FILE = STATE_DIR / "dts_positions.json"          # paper-order mode
DRY_STATE_FILE = STATE_DIR / "dts_positions_dry.json"  # dry-run mode (simulated fills)
# Outside iCloud Drive (2026-11-28): ~/Documents is synced, and iCloud briefly refused to open
# the lock while syncing it (EDEADLK), losing alerts; see fsio.py.
LOCK_FILE = DATA_DIR / "dts_executor.lock"
INBOX_FILE = STATE_DIR / "dts_alert_inbox.jsonl"       # every alert received, as received
LOG_DIR = DATA_DIR / "logs"

# Orders are only ever placed when this is "1" (set by the user, not by default).
# Anything else = dry run: full contract selection, sizing and quotes, no orders.
EXECUTE = os.getenv("DTS_EXECUTE", "0") == "1"
NOTIFY = os.getenv("DTS_NOTIFY", "1") == "1"      # Telegram messages; set 0 for silent tests

# Receiver (TradingView webhook -> this Mac). The secret path segment is kept
# outside the repo in ~/.dts-executor/secret and is created on first start.
RECEIVER_HOST = "127.0.0.1"
RECEIVER_PORT = 8090
SECRET_FILE = Path.home() / ".dts-executor" / "secret"

# Missed-alert backup (2026-11-11, user decision; see backfill.py): each minute in
# the session the sweep reads TradingView's alert fire log and re-sends any DTS fire
# the receiver never got (Nov 11: AVGO's 14:20 STOP webhook failed on TradingView's
# side and the call was held to the 15:56 sweep). Entries are re-sent only while
# fresh; exits and 2R sales always.
BACKFILL = os.getenv("DTS_BACKFILL", "1") == "1"
BACKFILL_FROM = (9, 30)
BACKFILL_UNTIL = (16, 10)          # a few minutes past the close, for the 15:55 exits
BACKFILL_MIN_AGE_S = 60            # leave a normal delivery time to land first
BACKFILL_ENTRY_MAX_MIN = 5         # older missed entries are reported, not bought
BACKFILL_STATE_FILE = STATE_DIR / "dts_backfill.json"
# The day's list, written by the list job (update_screener_list.mjs) at each refresh
# (2026-11-17, user decision). A ticker held overnight keeps its TradingView alert for its
# exits, but holding it does not put it on the day's list: entries are skipped only for the
# file's "held_only" tickers (held, not on today's list). Nothing else is ever blocked by it,
# and a missing or older file blocks nothing.
DAY_LIST_FILE = STATE_DIR / "dts_today_list.json"

IBKR_CLIENT_ID = 47          # SPX scalp = 1, Momentum Strategy = 45
PAPER_PORTS = (7497, 4002)   # same hard guard as the Momentum trader

# Position sizing: option premium paid per trade, as a fraction of a NOTIONAL
# strategy account (not the IBKR paper account's value, which also holds other
# strategies). 1% of $100k = about $1,000 of premium per trade. Matches the
# starting balance of the DTS Trading Journal (2026-10-15).
SIZING_ACCOUNT = 100_000
# Size by confluence (2026-10-16, was a flat 1%): the entry alert carries DTS
# Entry's setup grade (points for clean trend, VWAP side, beyond the opening
# range, beyond the prior-week level; OUTSIDE = beyond both PDH/PMH or PDL/PML).
# Only the strongest confluence gets the full 5%. With MAX_OPEN_POSITIONS = 12,
# at most 30-60% of the account is in premium at once (2.5-5% each).
SIZE_BY_GRADE = {
    "A+ OUTSIDE": 0.05,    # all 4 confirmations and outside the day + premarket range
    "A OUTSIDE": 0.035,    # 3 of 4, outside
}
SIZE_DEFAULT = 0.025       # everything else, and alerts without a grade
# Choppy market (2026-10-22): when DTS Entry tags an entry "choppy (QQQ crosses N)" -
# QQQ has crossed its VWAP more than 8 times that day - the size is multiplied by this.
CHOP_SIZE_FACTOR = 0.5
MIN_CONTRACTS = 1            # if 1% buys less than one contract, buy one anyway

# Contract selection. Expiry: this week's last listed expiry (normally Friday),
# even on Friday itself (0DTE), per the agreed rule. Strike: nearest to the
# TradingView entry price; if that strike fails the liquidity check, the next
# nearest is tried.
# Never in the money (2026-10-16): the ladder starts at the at-the-money strike.
# A strike in the money by no more than this % of the price still counts as at
# the money (e.g. the 217.5 call with the stock at 217.70).
ATM_TOLERANCE_PCT = 0.10
# Strike ladder (2026-10-15): from the strike nearest the money, step out of the
# money until a strike buys TARGET_CONTRACTS within the budget; failing that,
# MIN_CONTRACTS_TO_TRIM (so half can be sold at 2R and half trailed); never
# below MIN_DELTA. If none qualifies, the entry is skipped: 1 contract can't be split at
# 2R (user decision, 2026-11-03; 3 single-contract trades Oct 23-Nov 2 at market prices: -$1,317, none reached 2R).
TARGET_CONTRACTS = 4
MIN_CONTRACTS_TO_TRIM = 2
MIN_DELTA = 0.15             # weeklies held 1-2 days: further OTM is fine, rides the volatility spike (was 0.25 until 2026-10-16)
# On expiry day (normally Friday) the same-day option is bought only inside this New
# York window: from the open until noon. Afternoon entries (little left to run for)
# buy next week's expiry instead (user decision, 2026-10-18).
ZERO_DTE_WINDOW = ((9, 30), (12, 0))
# 0DTE time stop (2026-10-18): a same-day option that has not reached the 2R target
# within this many minutes of entry is closed. Winners took a median 45 min to 2R;
# a 0DTE that goes nowhere bleeds most of its value by the close (TSLA, Oct 16).
# Removed 2026-11-24 (user decision, Nov 16-20 review): Fridays Oct 16-Nov 20 +16.2R with
# the stop vs +26.8R without it (Nov 20 alone ~$24k). 0 turns it off.
ZERO_DTE_TIME_STOP_MIN = 0
# Journal days from this date use fills re-priced from 1-minute history (reprice.py);
# earlier days keep the executor's recorded figures (user decision, 2026-10-16).
REPRICE_FROM = "2026-10-16"
# Exits at the close (user decision, 2026-11-09, from that day on): any sale from
# 15:50 ET (the 15:55 EOD exit, a trail that fires on the last bar, the 15:56 sweep)
# is booked at the mid if the option is liquid, else at the bid: liquid = it traded
# in at least CLOSE_LIQUID_MINUTES of the 30 minutes up to the sale. Every other
# fill stays at the last traded price.
CLOSE_RULE_FROM = "2026-11-09"
CLOSE_EXIT_FROM = (15, 50)
CLOSE_LIQUID_MINUTES = 15
# Time limit TEST (user decision, 2026-11-11; report only, nothing is sold): two hours
# after entry, a trade that has not reached 2R (no sale yet) and whose option is below
# the entry price would be sold. reprice.py prices that moment from 1-minute candles and
# the journal shows the day's P&L with the rule beside the real one. Replay Oct 14-Nov 11
# (197 trades): +$8.4k vs +$58.6k, positive in both halves (Oct +$5.7k, Nov +$2.7k);
# selling every not-yet-2R trade at 2 h was +$6.9k, at 30-60 min -$11k to -$28k.
# To be reviewed the weekend of Nov 14 on Nov 12-13; if confirmed, live from Nov 16.
TIME_LIMIT_MIN = 120
TIME_LIMIT_TEST_FROM = "2026-11-12"
# Time limit LIVE (user decision, 2026-11-14): from this date the rule sells. DTS Entry
# (v20.0) sends "DTS: CHECK LONG MU @ <live price> | 2h without 2R | entry ..." at the
# first 5-minute close TIME_LIMIT_MIN after the entry bar while the trade has not reached
# 2R; the executor estimates the option's price now (the delayed quote repriced to that
# live stock price, as for sizing) and sells everything if it is below the entry price.
# Evidence: replay Oct 14-Nov 11 +$8.4k (25 cuts); live Nov 11 +$338, Nov 12 +$756;
# 12-week model replay (Aug 25-Nov 13) +$2.2k to +$5.8k, better in 8 of 12 weeks. A
# stock-only version (stock on the wrong side of entry) was about flat (-$0.3k), so the
# option price is what decides. The report-only test stops on this date.
TIME_LIMIT_LIVE_FROM = "2026-11-16"
# A CHECK this many minutes early still counts. TradingView counts the 2 hours from the entry
# bar's open (a 09:35 entry: CHECK at the 11:30 close), the executor from its fill a few seconds
# after 09:35, so at 5 a 09:35 entry was under 115 minutes old and its CHECK was dropped (4 times
# Dec 2-18; Dec 18 LRCX held to -$2,040 instead of about -$1,050). 10 from 2026-12-21 (A1, user
# decision Dec 21, Dec 19 review).
TIME_LIMIT_EARLY_MIN = 10
# Sizing from delayed quotes (user decision, 2026-11-14). This account's option quotes are
# ~15 minutes old, so in a fast market the executor bought 2-3.5x its budget (AMD Nov 13:
# quote 1.98 vs 7.28 traded -> 17 contracts on a $3,500 budget that buys 4). Each delayed
# option quote is now repriced to the alert's live stock price before the strike and size
# are chosen: its implied volatility is read from the delayed mid at the delayed stock
# price (the stock's quote on the same feed, delayed the same), then Black-Scholes at the
# live price. Tested on 171 fills (Oct 16-Nov 13): median price error 6% -> 3%, trades at
# >= 1.25x budget 33 -> 7 (AMD 17 -> 5, GOOGL Nov 12 50 -> 26, AVGO Nov 13 30 -> 15).
# The same estimate prices fills recorded on TradingView alerts and the 2-hour check.
# Turn OFF once the option quotes are real time (they would then need no adjustment).
QUOTE_DELAY_ADJUST = True
# Bug fix 2026-12-04 (user): before OPEN_STALE_QUOTES_UNTIL the delayed feed's option
# quotes are the previous session's closing quotes (options don't trade before 09:30),
# while the delayed stock quote is pre-market, so moving them from it missed overnight
# gaps: Dec 3 PANW gapped +12% and its 460 call still showed Dec 2's 0.00 / 0.20
# (skipped as "no quote"); ANT (1.64 vs a real 3.46) and JPM (4.62 vs 1.20) were sized on
# stale prices. In this window each option is priced at the alert's stock price from the
# feed's own implied volatility (its Greeks event, computed on the pre-market stock
# price; estimate.from_vol), and a quote with an ask but no bid counts. Tested on the 24
# opening entries Nov 30-Dec 3 against real 1-minute prices: median error 18% -> 12%,
# mean 42% -> 16%, more than 50% off 7 -> 0 (moving from the previous close instead:
# mean 26%, 4 still > 50% off). The journal still re-prices every fill after the close.
OPEN_STALE_QUOTES_UNTIL = (9, 47)   # delayed quotes reach 09:32 at 09:47
# Report-only exit tests (user decision, 2026-11-14; nothing is sold, journal notes only,
# priced from real 1-minute option prices; decide at the Nov 17 review):
#  - volume fade: before 2R (no sale yet), sell at a 5-minute close when the last
#    VF_BARS bars all had relative volume < VF_REL (bar volume / average of the same bar
#    time over the previous VF_SESSIONS sessions) and none made a new high (long) / low
#    (short) beyond the best price since entry. 12-week model: +$4.6k to +$9.8k; with
#    the time limit +$9.6k to +$16k.
#  - option break-even stop: once the option has traded at least BE_TRIGGER_PCT above
#    its entry price, everything left is sold the first minute it trades at or below the
#    entry price. Real prices Nov 9-13 +$0.7k on the journal's exits; 12-week model -$40k
#    (it shakes out runners that dip first, e.g. Oct 16).
EXIT_TESTS_FROM = "2026-11-12"
VF_BARS = 3
VF_REL = 0.5
VF_SESSIONS = 5
BE_TRIGGER_PCT = 25
# Friday fallback test (user decision, 2026-11-14, report only): when a Friday-morning
# entry finds no liquid same-day strike, the executor still skips it but records the
# strike and size it would have bought on next week's expiry, so the review can price it
# (Nov 13: 6 such shorts, -2.59R to TradingView's exits, +3.18R with the 90-min stop).
FRIDAY_FALLBACK_TEST = True
# Premium ladder test (user, 2026-11-12, report only, nothing is sold): instead of waiting
# for the stock's 2R, sell the option in steps as its premium rises, e.g. 1/4 of the
# position at +25% over the entry price, another 1/4 at +50%, ... ; the stock exits
# (stop, 2R, trail, close) sell the same share of whatever is left. Each step is a limit
# at that price, filled in the first minute the option trades at or above it.
# Replay Nov 9-12 (35 trades, real 1-minute option prices): as traded -$315,
# 1/4 at +25/50/75/100% +$12,976, 1/3 at +25/50/100% +$13,741.
# {name: [(gain %, share of the starting position sold by then)]}; the last step sells all.
LADDER_TEST_FROM = "2026-11-12"
LADDER_TESTS = {
    "1/4 at +25/+50/+75/+100%": [(25, 0.25), (50, 0.50), (75, 0.75), (100, 1.0)],
    "1/3 at +25/+50/+100%": [(25, 1 / 3), (50, 2 / 3), (100, 1.0)],
}
# Closed trades from this time on get a RESULT message with the confirmed P&L
# (CLOSED messages no longer carry a P&L - the live quotes are delayed).
RESULTS_FROM = "2026-10-19T09:30"
# 2R sales from this time on get their own RESULT message with the confirmed P&L of
# the contracts sold, while the rest of the position is still open (user, 2026-10-26).
TRIM_RESULTS_FROM = "2026-10-26T11:00"
MIN_DELTA_0DTE = 0.15        # expiry day (normally Friday): explicit so a later weekday change doesn't touch it; 0.25 is hard to find out of the money on 0DTE
STRIKES_TO_SCAN = 30          # out-of-the-money strikes examined beyond the nearest one (was 12 until 2026-11-03: only 3.3% out on GEV's $2.50 steps; the delta floor sets the real limit)
MIN_OPEN_INTEREST = 100
MIN_OPTION_VOLUME = 100     # contracts traded today in that strike (2026-10-16); unknown volume fails
MAX_SPREAD_FRACTION = 0.15   # (ask - bid) / mid must be at or below this
MIN_OPTION_PRICE = 0.50      # mid of at least $0.50 (2026-10-18): KO 94C at $0.05 x277 lost 90% on Oct 16
# Opening liquidity (user decision, 2026-11-09). The option quotes are 15 minutes
# delayed (TastyTrade demo feed; IBKR's API options too), so before 10:00 ET the
# executor sees the opening minute: almost no volume yet and wide opening spreads.
# On Nov 9 that skipped 6 of 7 first-hour entries on a trend day, TSLA among them
# (09:45 alert saw the 09:30:53 quotes: 380C volume 34, 385C spread 27%). Until
# EARLY_LIQUIDITY_UNTIL the volume test is dropped and the spread limit is
# EARLY_MAX_SPREAD_FRACTION; open interest (known, >= MIN_OPEN_INTEREST) and the
# $0.50 minimum still apply. The fill is repriced from 1-minute candles later.
EARLY_LIQUIDITY_UNTIL = (10, 0)
EARLY_MAX_SPREAD_FRACTION = 0.30

# Trade filters (2026-10-16, from the Oct 14-15 dry runs).
# Skip entries whose TradingView stop is closer than this to the entry, as a %
# of price: on those days every such stop was a one-bar stop-out or a target
# smaller than the option spread (8 trades, -$2,557 realistic).
MIN_STOP_PCT = 0.20
# The option's expected gain at the 2R target (|delta| x the stock move to the
# target) must be at least this multiple of the strike's bid/ask spread, or the
# spread eats the win (JNJ on Oct 14: TradingView 2R winner, options -$1,755).
MIN_TARGET_TO_SPREAD = 2.0

# At the 2R alert: sell half (rounded down). A single contract left after a partial fill
# is held through 2R and exits on the trail, break-even, stop or time exit.
TRIM_FRACTION = 0.5

# Hard limits.
# Losing-streak brake (2026-10-22): after this many stop-outs in a row in one day, new
# entries are skipped for the rest of the day - except setups graded in
# BRAKE_OVERRIDE_GRADES (the strongest conviction, full 5% size). A trade that reached
# 2R, or exited at break-even / trail / time, resets the streak; a 0DTE time stop counts
# as a loss only if it lost money.
# Loosened from 3 to 5 on 2026-11-07 (user decision). Replay Oct 14-Nov 6 with the
# first-hour QQQ rule below: brake 3 +81.9R, 4 +80.8R, 5 +79.8R, none +79.8R; without that
# rule brake 3 +46.8R vs none +63.6R (it skipped 14 live signals in Nov). At 5 it never
# fired in the sample: a backstop for a disaster day only. 0 turns it off.
# Removed 2026-11-24 (user decision, Nov 16-20 review): the trades it skipped Oct 14-Nov 20
# made +9.5R net (Nov 19 alone +5.8R).
LOSS_BRAKE = 0
BRAKE_OVERRIDE_GRADES = {"A+ OUTSIDE"}
MAX_OPEN_POSITIONS = 12      # raised from 5 (2026-10-18): on Oct 16 all 5 signals the cap blocked reached 2R; 10 would have taken them all
                             # raised from 10 (2026-11-24, user decision): the 9 signals the cap skipped Oct 14-Nov 20 made +32.2R
# Early exit on QQQ (2026-11-24, user decision, Nov 16-20 review): a position opened today
# that has not reached 2R is sold when a QQQ 5-minute bar closes back through QQQ's 09:30
# open against it (below for a long, above for a short), all day. The bar arrives as
# "DTS: QQQ 5M CLOSE <close> | open <open>" from the DTS QQQ Open alert on QQQ.
# Backtest Oct 14-Nov 24 (stock R, exit at that 5-minute close): first hour 14 of 64 cut,
# +5.3R -> +12.8R; after 10:30 23 of 89 cut, -9.8R -> +1.5R; 4 winners cut (+2.7R -> +0.1R).
QQQ_OPEN_EXIT = True
# No entry the QQQ exit would sell at once (2026-11-28, user: "make sure all possible solutions
# have been implemented"; Nov 27 debrief): from QQQ_DIRECTION_UNTIL, an entry is skipped while the
# alert's QQQ tag shows QQQ on the wrong side of its open (below for a long, above for a short):
# the next 5-minute close would sell it before it could work (Nov 27: all 4 trades, held 2-5 min).
# Replay Oct 14-Nov 27 with the Nov 30 rules: 45 fewer trades, +82.2u -> +84.1u before spreads
# (better in both halves, worst day and green days unchanged), about 45 round-trip spreads saved.
NO_ENTRY_WHEN_QQQ_EXIT_DUE = True
# Opening entry (2026-11-26, user decision): DTS Entry v22.0 sends "... | OPEN breakout +
# first 5-min bar ..." at 09:35 on a day QQQ opened under 1% from yesterday's close, in
# the direction of QQQ's first bar. At most OPENING_MAX are taken a day (first come), they
# skip the first-hour QQQ rule (the alert already follows QQQ's first bar) and are never
# sold by the QQQ-open early exit (it cut them: 15 normal days, cap 6, +36.3R without vs
# +19.4R with it). All other rules apply (stop, 2R half, trail, 2-hour limit, 15:56).
OPENING_MAX = 6
# Day rules "D4" (2026-11-26, user decision, for steadier days): the day's P&L - every trade
# opened today, closed sales plus open positions at their live stock price - is followed in
# units of 1R at DAY_UNIT_SIZE premium (a 5% A+ OUTSIDE trade counts double). It is checked at
# each MARK alert (DTS Entry v23.0, every 5-minute close for each open trade). Once the day
# reaches +DAY_PROTECT_ARM_U it is protected: if it falls back to +DAY_PROTECT_FLOOR_U, or
# at any time reaches -DAY_LOSS_LIMIT_U, everything is sold and no new entries are taken that
# day. Backtest Oct 14-Nov 25 (as live from Nov 30): +87u -> +102u, worst day -14.5u -> -4.9u,
# 345 -> 296 trades, green days unchanged (16/31); costs a comeback day like Nov 19 (+9.5u -> -4.2u).
DAY_RULES = True
DAY_UNIT_SIZE = 0.025
DAY_PROTECT_ARM_U = 3.0
DAY_PROTECT_FLOOR_U = 1.0
DAY_LOSS_LIMIT_U = 4.0
# Protect only from 12:00 (2026-11-28, user decision, scheduled review): the day still arms at
# +DAY_PROTECT_ARM_U at any time and the loss limit works all day, but the +DAY_PROTECT_FLOOR_U sale
# happens only from DAY_PROTECT_FROM. Protect at any time sold out the biggest trend days in their
# morning dip (Oct 16 +43.1u -> +0.4u, Nov 20 +35.9u -> +0.8u: a knife-edge, Oct 16 dipped to +1.3u).
# Replay Oct 14-Nov 27 with the Nov 30 rules and opening entries: D4 at any time +58.3u (21/32 green),
# loss limit only +121.5u (worst -6.0u, 16/32), protect from 12:00 +129.8u (worst -4.9u, 20/32 green;
# better in both halves: Oct 14-Nov 6 +34.1u -> +73.2u, Nov 7-27 +24.2u -> +56.5u).
# 2026-11-28, later the same day (user decision): from 13:00 instead, in line with the 13:00 entry cutoff.
# Replay with runners kept: 12:00 +131.3u (20/32 green), 13:00 +131.3u (18/32 green), worst day -4.9u both.
DAY_PROTECT_FROM = (13, 0)
# Let runners run (2026-11-28, user decision): the protect sale sells only positions that have not
# reached 2R; runners past 2R (half sold, stop at break-even) keep riding to their own exits. The
# loss limit still sells everything. Replay as above: +129.8u -> +131.3u, worst day and green days
# unchanged (-4.9u, 20/32) at 12:00 (10:30 cuts Oct 16 / Nov 20; 11:00-12:00 keep 20 green days,
# 12:30-15:00 18-19).
DAY_PROTECT_KEEP_RUNNERS = True
MAX_HOLD_SESSIONS = 2        # mirrors "Max sessions held" on DTS Entry (backup only)
# Overnight rule (2026-10-22, the user's idea): at the 15:56 sweep, a position that has not
# reached 2R is sold; only runners past 2R (stop at break-even) are held overnight. On
# Oct 14-21 the not-yet-2R overnight holds lost -$2,112 held vs +$1,896 sold at the close
# (TSLA / MRVL / AMD gapped through their stops on Oct 22).
# From 2026-11-04 (user decision) this has no exceptions: the strong-close hold, the late
# A+ OUTSIDE hold and the Friday weekend swing below no longer hold a position that hasn't
# reached 2R. Under those exceptions (Oct 24-Nov 3) 3 positions were held before 2R: MRVL
# +$1,256, META -$1,250, CRWD -$752 (-$746); no Friday swing was held. The -$5,174 quoted on
# Nov 4 for 9 such holds included 6 entered Oct 19-21, before this rule existed (TSLA
# -$2,840, MRVL -$2,040, AMD -$2,020 gapped through their stops). Runners past 2R made
# +$2,735 on the next day.
HOLD_OVERNIGHT_ONLY_PAST_2R = True
# Strong-close exception (rule C, 2026-10-26, user decision): a not-yet-2R position is held
# overnight when DTS Entry's 15:55 STRONG CLOSE alert says the stock is closing strong in
# the trade's direction (beyond its daily 8 EMA, outer third of the day's range, better than
# at 15:00). Oct 14-23: 4 such holds, +14.2R vs +1.9R selling all (+6.1R without UNH's
# earnings gap). Every overnight gap-through-stop (TSLA / AMD / MRVL, Oct 22) failed it.
# Off from 2026-11-04 (user decision, see HOLD_OVERNIGHT_ONLY_PAST_2R): its holds since
# Oct 27 were META -$1,250 and CRWD -$752 against MRVL +$1,256. The 15:55 alert is still
# recorded, so the rule can be studied.
STRONG_CLOSE_HOLD = False
# Earnings (2026-10-29, user decision): nothing is held overnight into an earnings report -
# at the 15:56 sweep a position is sold, even a runner past 2R or a strong-close hold, if
# the stock reports after today's close or before the next session's open (TastyTrade's
# expected report date; an unknown time of day counts as a risk).
NO_OVERNIGHT_INTO_EARNINGS = True
# Friday rules (2026-10-24, user decision). No new entries from FRIDAY_ENTRY_END: with
# under 3 hours to the 15:56 sweep, 1 in 10 entries after 13:00 reached 2R the same day
# and all 3 Friday entries after 13:00 lost (Oct 14-23, -$3,705 at market prices).
# Friday entries from FRIDAY_SWING_FROM buy next week's expiry and are swing trades. They
# were held over the weekend even before 2R until 2026-11-04; now, like every position,
# they are sold at the 15:56 sweep unless they have reached 2R.
FRIDAY_ENTRY_END = (13, 0)
FRIDAY_SWING_FROM = (12, 0)
# Friday swings are tighter (2026-10-24, user decision): only the strongest setups,
# small whatever the grade, and few of them. OUTSIDE setups made +$309 per $1k of
# premium on Oct 14-23 vs +$115 inside; grade B lost (-$2,088).
FRIDAY_SWING_GRADES = {"A+ OUTSIDE", "A OUTSIDE"}
FRIDAY_SWING_SIZE = 0.0125   # premium as a fraction of the account, any grade (halved again when choppy)
FRIDAY_SWING_MAX = 2         # swing positions open at once

# Time rules (New York). Entries only inside the regular session; the safety
# sweep runs after TradingView's own 15:55 alerts have had time to arrive.
ENTRY_START = (9, 30)
ENTRY_END = (16, 0)
# Afternoon cutoff (user decision; 12:00 on Oct 28, 14:00 on Oct 29, 13:00 from Oct 30).
# From this New York time (Monday-Thursday) a signal is taken only if
#   - its grade is in LATE_ENTRY_GRADES (held overnight even before 2R until 2026-11-04;
#     now sold at the 15:56 sweep if it hasn't reached 2R), or
#   - the market has strong momentum in the trade's direction (DTS Entry v15's QQQ tag):
#     QQQ at least MOMENTUM_DAY_PCT from the open and MOMENTUM_HOUR_PCT over the last hour
#     that way, on that side of its VWAP. A normal day trade (sold at the sweep before 2R).
# Other late signals are logged as SKIPPED, so their outcome can be studied.
# Entry-time P&L, Oct 19-29 at market prices: before 12:00 +$2.4k (59 trades, 20 reached 2R),
# 12:00-13:00 -$0.4k (19, 4 reached 2R), after 13:00 -$0.3k (18, 3 reached 2R). After 13:00,
# the 3 entries with QQQ trending their way made +$747; the other 12 -$1,560 (small sample).
ENTRY_CUTOFF = (13, 0)
# First hour with the market (2026-11-07, user decision): before this New York time an
# entry is taken only in QQQ's direction - QQQ up from the 09:30 open and above its VWAP
# for a long, down and below for a short (DTS Entry's QQQ tag); others are SKIPPED.
# Replay Oct 14-Nov 6 (17 days, no brake): +63.6R -> +79.8R, normal days -9.2R -> -1.1R,
# better on 11 days, worse on 4; Oct 14-26 +28.5 -> +41.9R, Oct 27-Nov 6 +35.1 -> +37.9R.
# First 30 min only (to 10:00): +71.7R. None = off.
QQQ_DIRECTION_UNTIL = (10, 30)
# First-hour exception, up on the day (2026-11-28, user decision, Nov 27 debrief): before
# QQQ_DIRECTION_UNTIL, an entry against QQQ's move from its open is still taken when QQQ is on the
# trade's side of the PREVIOUS CLOSE (a long with QQQ below its open but above yesterday's close: a
# gap-up pulling back; the mirror for a short). Such a position's QQQ early exit uses yesterday's
# close instead of the open, else the next 5-minute close would sell it at once. The previous close
# is the last "DTS: QQQ 5M CLOSE" bar of the previous session, kept in the state (qqq_close).
# Nov 10-27: 33 first-hour signals skipped this way, +14.4R held to TradingView's exits (22 won).
# Replay Oct 14-Nov 27 (32 days, units, all executor exits): +73.0u -> +82.5u, worst day unchanged
# (-14.5u), green days 14 -> 15; better on 6 days, worse on 5; Nov 27 alone +8.0u (without it +1.5u).
QQQ_UP_ON_DAY = True
# No entry with QQQ flat (2026-12-05, user decision, Dec 5 edge review; overrides the Nov 30-Dec 18
# freeze): an entry is SKIPPED while QQQ is within QQQ_FLAT_PCT of its 09:30 open (the entry alert's
# QQQ tag), in either direction - no market move to ride. Opening entries (09:35) are exempt: QQQ is
# flat then by construction (19 such trades +0.6R, +$2.2k). Evidence (audited Dec 5, journal prices):
# normal entries with QQQ flat Oct 22-Dec 4: 25 trades -9.6R, -$8.3k, 4 winners; 9 of them the
# current rules already skip (QQQ against the trade), so the rule adds 16 skips: -6.5R, -$7.0k,
# 2 winners (-0.40R/trade, t -2.8); under the exact current entry rules (Nov 30-Dec 4) 9 trades
# -0.4R, -$2.0k. Chosen from the same data, so Dec 7-18 is its real test. QQQ_FLAT_PCT None = off.
QQQ_FLAT_PCT = 0.25
QQQ_FLAT_FROM = "2026-12-07"
# Early loser exit (built Dec 5, SWITCHED OFF the same day before going live, after the audit):
# a position not yet at 2R and not partly sold whose stock is below LOSER_EXIT_R (stock R from
# TradingView's entry and stop) at the close of the LOSER_EXIT_BARS-th 5-minute bar after the bar it
# was bought in would be sold at that close (the MARK alert's price), checked once.
# Audit Dec 5: Oct 20-Dec 4 in stock R 46 trades +10.4R (t 2.5), but +7.7R of it Oct 20-Nov 11,
# before the QQQ-open exit and the 2-hour limit; under the current exits (Nov 25-Dec 4) 8 trades
# -1.8R. At real option prices (Nov 12-Dec 4, 24 trades) +$1.2k, 95% range -$8.3k..+$8.7k: no edge
# in dollars. (The +$15.3k first reported came from a research-script bug that counted each trade's
# P&L twice.) Kept in the code for a re-test on more data.
LOSER_EXIT = False
LOSER_EXIT_BARS = 3
LOSER_EXIT_R = -0.3
LOSER_EXIT_FROM = "2026-12-07"
LATE_ENTRY_GRADES = {"A+ OUTSIDE"}
MOMENTUM_DAY_PCT = 0.5
MOMENTUM_HOUR_PCT = 0.25
SWEEP_AT = (15, 56)
# Market calendar, New York dates, from nyse.com/trade/hours-calendars (published to 2028;
# add each new year there). Half days (2026-11-02, user decision): no new entries on a
# 13:00 ET early close, the market is muted. A position carried into one keeps its usual
# exits, with the sweep moved up to HALF_DAY_SWEEP_AT. On a full holiday nothing is swept.
HALF_DAYS = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"}
HALF_DAY_CLOSE = (13, 0)
HALF_DAY_SWEEP_AT = (12, 56)
# Exceptions (user, 2026-11-27): half days traded like a Friday morning anyway, with new entries
# until HALF_DAY_ENTRY_END. Before 12:00 a Friday entry buys the expiry of that day, which the
# 12:56 sweep sells, so nothing from such a day is held past the close.
HALF_DAY_TRADE_DATES = {"2026-11-27"}
HALF_DAY_ENTRY_END = (12, 0)
MARKET_HOLIDAYS = {
    "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19", "2028-07-04",
    "2028-09-04", "2028-11-23", "2028-12-25",
}

ORDER_FILL_TIMEOUT_SECONDS = 30

# IBKR connection watch. Set while TWS isn't accepting API connections, so the
# Telegram warning goes out once per outage, plus once when it comes back.
IBKR_DOWN_FILE = STATE_DIR / "dts_ibkr_down"
HEALTH_START = (9, 25)        # the sweep job checks the TWS port every 5 min from here
HEALTH_END = (16, 0)
