# Day Trading Setup

Three **alert-only TradingView indicators** for intraday opening-range
breakout (ORB) trades, LE Trading Academy / Qullamaggie style: wait for a
stock to break a key level, let it pull back to the **8 EMA** (or the broken
level), and enter when a candle **closes right back above the 8 EMA**. They
place no orders and have no Python side. This is a separate project from the
Momentum Strategy Variant H system in the rest of this repo, and shares no
code with it.

TradingView layout name: **Day Trading Set up**

## The layout

| # | Indicator | Source |
|---|---|---|
| 1 | EMA 8 | Built-in *Moving Average Exponential*, length 8 |
| 2 | EMA 21 | Built-in *Moving Average Exponential*, length 21 |
| 3 | EMA 50 | Built-in *Moving Average Exponential*, length 50 |
| 4 | VWAP | Built-in *VWAP* |
| 5 | VRVP | Built-in *Visible Range Volume Profile* |
| 6 | Pivots | Built-in *Pivot Points Standard* (Traditional, daily) |
| – | Volume | Built-in *Volume* (its own pane, as in the reference chart) |
| 7 | **DTS Screener** | [`pine/dts_1_strongest_stocks.pine`](pine/dts_1_strongest_stocks.pine) |
| 8 | **DTS Trend** | [`pine/dts_2_trend_and_breakouts.pine`](pine/dts_2_trend_and_breakouts.pine) |
| 9 | **DTS Entry** | [`pine/dts_3_entry_signals.pine`](pine/dts_3_entry_signals.pine) |

That is 9 indicators on one chart. TradingView's free Basic plan allows only
a few indicators per chart, so this layout needs a paid plan that allows at
least 9.

The DTS scripts draw no EMA, VWAP or pivot lines; the built-ins handle
those. DTS 2 and DTS 3 calculate the 8/21/50 EMAs internally for their
rules, so keep their EMA length inputs equal to your built-in EMAs.

## DTS Screener (screener table)

The table tracks up to 20 tickers. To change the list, open the indicator
settings and go to **Tickers**:

- **Ticker list** has presets:
  - Momentum universe
  - Mega-cap tech (the list from the reference screenshot)
  - Semiconductors
  - High beta / momentum
  - Index ETFs + sectors
- **Custom list** is a text box. Paste or type any tickers, separated by
  commas, spaces or new lines, for example `NVDA, AMD, CRDO, PLTR`.
  - Exchange prefixes are optional; use one (`NYSE:DELL`) only when a ticker
    is ambiguous.
  - Duplicates are ignored, and anything past 20 is dropped.
  - A ticker TradingView can't find shows as `invalid` in its row.
- The default custom list is this repo's momentum universe plus META, AMZN,
  NFLX, ORCL, CRM, QCOM, INTC, ADBE, SPY and QQQ.
- The row for the ticker currently on the chart is highlighted in blue.

Pine can't read your TradingView watchlist, and it can't discover the
market's top gainers by itself. For discovery, use TradingView's Stock
Screener (for example, sorted by premarket % change) and paste the top names
into the custom list, or let the daily updater below do it.

### Daily list (automatic)

[`scripts/update_screener_list.mjs`](scripts/update_screener_list.mjs) builds
the 20 tickers each trading morning and writes them into the Custom list:

| Slots | Source |
|---|---|
| 10 | The Momentum Strategy universe (`MOMENTUM_TICKERS` in `src/config.py`, or the deployed scanner's list), so it follows that list. |
| 2 | The Magnificent 7 names not already in that universe: AMZN and META today. All seven are always in the table. |
| 8 | Mega caps moving the most in premarket, up or down. Changes every trading day. |

The fixed part is the momentum universe plus any Magnificent 7 name it
lacks, so the split between fixed and daily slots adjusts if the momentum
list changes; the total stays at 20. There are no index ETFs in the list.

The daily pick is: US primary common stocks with a market cap of at least
$200B, not already in the list, with at least 20,000 premarket shares
traded, ranked by the size of the premarket % change, up or down (since 2026-10-30; gainers only before that). The data comes from
TradingView's screener feed. If too few qualify (a run outside premarket),
the rest are filled by the size of the last session's % change. On a
quiet morning the last picks can be small moves. The thresholds are
constants at the top of the script.

```bash
node day_trading_setup/scripts/update_screener_list.mjs                   # dry run: print the list
node day_trading_setup/scripts/update_screener_list.mjs --apply           # also write it into TradingView
node day_trading_setup/scripts/update_screener_list.mjs --apply --alerts  # and sync the alerts
node day_trading_setup/scripts/update_screener_list.mjs --alerts-plan     # show what --alerts would change
```

`--apply` needs TradingView Desktop running with the debugging port
(`--remote-debugging-port=9222`) and a tab on the **Day Trading Set Up**
layout. It writes to every tab that has that layout.

**Alerts follow the list.** With `--alerts` the updater keeps 20 TradingView
alerts in step with the 20 tickers: **`DTS Entry · <TICKER>`**, one per
ticker (DTS Entry → *Any alert() function call*, 5-minute, regular session).

What an alert sends is set by DTS Entry's own settings on the chart, and
the alerts copy those settings:

| Message | Setting on DTS Entry | Now |
|---|---|---|
| Entries, with entry / stop / target | always sent | on |
| New A+ OUTSIDE setups | *alert() when an A+ OUTSIDE setup appears* | on |
| 2R / 4R targets hit and exits (STOP / BE / TRAIL / RUNNER / WEAK / EOD) | *alert() on the 2R target and on exits* | on |

Flip a switch on the chart and the next run replaces the alerts to match.

Each run deletes the alerts of tickers that left the list, creates the
missing ones, and replaces any that are stopped or differ from the chart's
script version or settings. The 12 fixed alerts normally stay untouched.
They notify by app push and on-screen pop-up (no sound, webhook or email),
never expire, and run on the `BATS` (Cboe One) real-time feed the charts
use. Only alerts named `DTS Entry · …` or `DTS Screener · flips` are ever
changed.

There is no screener-flip alert: it fired on every ▲ / ▼ flip across 20
tickers and was too noisy. `WITH_SCREENER_ALERT` in the script turns it
back on.

**Schedule.** A launchd job (`com.jameswoo.dts-screener-list`) polls
[`scripts/screener_list_cron_wrapper.sh`](scripts/screener_list_cron_wrapper.sh)
every 5 minutes. The wrapper runs the update, list and alerts, at **08:30
and 09:15 New York time**, Monday to Friday. A slot missed while the Mac was asleep catches up
once, until 12:00. If TradingView isn't running, the wrapper starts it in
the background with the debugging port. It never closes a TradingView that
is already open, so one opened from the Dock (no port) can't be reached:
the wrapper retries on each poll and shows one macOS notification. The
scheduled copy and its log live in
`~/.dts-screener/`; after changing either script, copy it there again:

```bash
cp day_trading_setup/scripts/update_screener_list.mjs day_trading_setup/scripts/screener_list_cron_wrapper.sh ~/.dts-screener/
```

On US market holidays the job still runs and ranks by the last session,
which is harmless.

**Launcher.** Open TradingView with **TradingView Connected**
(`~/Applications/TradingView Connected.app`) instead of the normal icon. It
starts TradingView with the debugging port. If TradingView is already open
without it, the launcher offers to restart it. Source:
[`scripts/tradingview_connected.applescript`](scripts/tradingview_connected.applescript).

```bash
osacompile -o ~/Applications/"TradingView Connected.app" day_trading_setup/scripts/tradingview_connected.applescript
```

| Column | Meaning |
|---|---|
| Price / Volume / % Chg | Last price, today's volume (including premarket), and % change vs the prior regular-session close |
| PDH Break / PMH Break | **●** when price is above the level. Otherwise a green bar shows how far price has travelled from the low toward the high. |
| PDL Break / PML Break | **●** when price is below the level. Otherwise a red bar shows how far price has fallen from the high toward the low. |
| Trend | **▲** above PDH **and** PMH · **▼** below PDL **and** PML · **⚠** mixed or inside the range |

Rows are sorted strongest first: ▲ rows, then ⚠, then ▼, with % change as
the tie-break. The best long candidates sit at the top and the best shorts
at the bottom. An `alert()` fires when any ticker flips to ▲ or ▼, so a
single chart alert covers all 20 tickers.

## DTS Trend

- **Trend ribbon:** the band between the 8 and 21 EMAs is **green** in a
  clean uptrend, **red** in a clean downtrend and **purple** in chop. It
  sits underneath your built-in EMA lines.
- **Bar colors:** **off by default**, so candles keep their normal red /
  green. "Trend colors" paints every candle by the trend instead (green in
  a clean uptrend even on a down candle, red in a clean downtrend, gray in
  chop); "Dim chop only" keeps normal candles and grays out chop.
- **Clean trend** means 8 > 21 > 50, the 8 and 21 EMAs are at least 0.10
  ATR apart, and the 21 EMA has risen at least 0.05 ATR over 3 bars. A
  clean downtrend is the mirror image.
- **Levels:**
  - PDH / PDL: prior regular-session high and low, solid lines.
  - PMH / PML: premarket high and low, dotted lines. These work even with
    extended hours hidden.
  - ORH / ORL: opening-range high and low, yellow lines. The range is the
    first 5 minutes by default.
  - PWH / PWL: prior-week high and low, thick teal/red lines.
  - Each level gets a filled flag tag at the right edge (`PDH`, `PMH`,
    `PWH`…). Hover a tag to see its price, or switch the tag setting to
    "Name + price".
- **Market structure:** confirmed swings are labelled **HH / LH / HL / LL**.
  When a close breaks the last swing high (or low), a dotted line marks it
  with **BOS** (break of structure). Swing strength is 3 bars by default.
- **Breakout markers:** ▲ `ORH` / `PMH` / `PDH` / `PWH` and ▼ `ORL` / `PML` / `PDL` / `PWL`.
  They're **bright in a clean trend and gray in chop**, which tells you to
  skip the break. The option "Only mark breakouts in a clean trend" hides
  the gray ones.
- **Alerts:** *Clean-trend breakout up*, *Clean-trend breakdown*,
  *Trend turns clean*, *BOS up* and *BOS down*.

## DTS Entry (EMA + level retest)

Long rules (shorts are the mirror image):

1. **Breakout (arm).** In the regular session, a candle closes above
   **ORH** (after the opening range is done), **PMH**, **PDH** or **PWH**, with
   close > 8 EMA > 21 EMA. If several levels break on the same bar, the
   highest is used.
2. **Disarm.** The setup is cancelled by a close below the 21 EMA, or a
   close more than 0.25 ATR back below the broken level (a failed breakout).
3. **Retest.** On a later bar, the low tags the 8 EMA **or** the broken
   level (within 0.35 ATR since v24.0, 0.15 before). A ◆ diamond appears to say "get ready".
4. **ENTRY.** The setup triggers when a bar **closes** with all of these
   true:
   - close > 8 EMA, and it's a green candle
   - close is no more than **0.75 ATR** above the 8 EMA (no chasing)
   - close is still above the broken level
   - the trend is clean
   - price is above VWAP
   - it's between **09:35 and 12:00 New York time**
   - there's no open trade, and fewer than 3 entries today

   The retest and the trigger can happen on the same candle, for example a
   hammer that wicks into the 8 EMA and closes back above it.
5. **Stop and target.**
   - **Stop** = the lowest low since the retest − 0.05 ATR. The signal is
     skipped if the stop would be wider than 2.5 ATR.
   - **Target** = 2R. When it's hit, the stop moves to break-even and the
     rest exits on a close below the 8 EMA.
   - All trades are flat by 15:55.

**A+ setup banner** (top center), like the "A+ OUTSIDE LONG" bar:

- **Top line:**
  - **OUTSIDE LONG** when price is above both PDH and PMH.
  - **OUTSIDE SHORT** when price is below both PDL and PML.
  - Otherwise **INSIDE RANGE - NO EDGE**.
- **Grade:** one point each for a clean trend, the right side of VWAP,
  being beyond the opening range, and being beyond the prior-week high (or
  low).
  - 4 points = **A+**, 3 = **A**, 2 = **B**, 0–1 = **C**.
  - The banner is green for an A/A+ long, red for an A/A+ short, amber for
    a B/C grade, and gray when price is inside the range.
- **Second line:** a progress bar showing how much of the regular session
  has passed, plus the session phase:
  - OPENING RANGE (9:30–10:00)
  - PRIME TIME (10:00–11:30)
  - MIDDAY - CAUTION (11:30–14:00)
  - AFTERNOON (14:00–15:00)
  - POWER HOUR (15:00–16:00)

  For example: `▰▰▰▰▱▱▱▱▱▱  MIDDAY - CAUTION  36%`.
- **Alert:** fires when a new A+ OUTSIDE setup appears. That's the cue to
  watch for the 8 EMA retest entry.

What it draws:

- a **LONG / SHORT label** showing the exact entry, stop and target, plus
  lines for each;
- exit labels (`2R ✓`, `4R ✓ partial`, `STOP`, `BE`, `TRAIL`, `RUNNER`, `WEAK`, `EOD`);
- a **checklist panel** showing the trend, VWAP side, opening range, and
  where each side stands (`wait for break` → `armed ORH 245.10 → wait
  retest` → `retest ✓ → wait close > 8 EMA` → `IN LONG`).

Signals fire only on **bar close**, so labels never flicker mid-bar. Every
threshold can be changed in the settings.

## Setting up the "Day Trading Set up" layout (one time, about 5 minutes)

TradingView layouts and scripts can only be created inside TradingView, so
these steps have to be done by hand.

1. **New layout:** click the layout name (top right) → **Create new
   layout…** → name it **`Day Trading Set up`**.
2. **Chart:** load a liquid stock on a **5-minute** chart (2-minute also
   works). Turn **extended hours off** under Chart settings → Symbol →
   Session. The DTS scripts still read premarket levels in the background.
   Before the open you'll want it on for a while; see
   [Premarket vs regular hours](#premarket-vs-regular-hours).
3. **Built-ins:** open Indicators and add **Moving Average Exponential**
   three times, setting the lengths to 8, 21 and 50. Then add **VWAP**,
   **Visible Range Volume Profile** and **Pivot Points Standard**.
4. **The three DTS scripts.** For each `.pine` file in `pine/`:
   1. Open the file on GitHub, click **Raw**, and copy all of it.
   2. In TradingView, open the **Pine Editor** (bottom panel) → **New** →
      select all → paste.
   3. Click **Save** and use the name `DTS Screener`, `DTS Trend` or `DTS Entry`
      to match the file.
   4. Click **Add to chart**.

   Once saved, the scripts appear under Indicators → **My scripts** for
   reuse on any chart.
5. **Save** the layout with Ctrl/Cmd+S.

### Premarket vs regular hours

With extended hours off, the newest bar on the chart is the previous
session's last candle until the 09:30 bar prints. The DTS scripts only
update when a new chart bar arrives, so before the open:

- the screener shows **yesterday's close**, not premarket prices;
- PDH / PDL and PMH / PML are **one day behind** (PDH / PDL from two
  sessions ago, PMH / PML from yesterday's premarket);
- the banner reads `CLOSED 100%` instead of `PREMARKET`.

Daily routine:

1. **Before 09:30:** turn extended hours **on** (click **RTH** at the
   bottom right of the chart so it reads **ETH**). The screener and today's
   PMH / PML / PDH / PDL are then live, and you can pick the day's names.
2. **At 09:30:** switch back to **RTH**. With extended hours on, the 8 / 21
   / 50 EMAs, ATR and VWAP (both the built-ins and the copies inside DTS 2
   and DTS 3) include the thin premarket bars, which shifts the trend
   filter, retest tolerance and stops away from the rules above. Entries
   still only fire in the regular session either way.

### Alerts ("tell me when to enter")

Click ⏰ **Alert**, then set:

- **Condition:** `DTS Entry`
- **Trigger:** `Any alert() function call`
- **Frequency:** once per bar close
- **Notifications:** turn on app push

This one alert covers entries, new A+ setups, the 2R target and exits on
that symbol. The A+ messages and the 2R / exit messages each have a switch
in the indicator's settings. A message looks like this:

`DTS: LONG NVDA @ 177.16 | stop 176.40 | target 178.68 (2R) | ORH breakout + 8 EMA retest | grade A+ OUTSIDE` (the grade was added in DTS Entry v6.0, 2026-10-16)

Add a second alert with **Condition** `DTS Screener` →
`Any alert() function call` to get ▲/▼ flips across all 20 tickers.

Each TradingView alert is tied to one symbol. To get entry alerts on several
tickers, create a DTS 3 alert on each one, or use watchlist alerts if your
plan supports them.

## Trading it: entry guide

How the three indicators fit together during the day. Longs are shown;
shorts are the mirror image (▼ rows, ORL / PML / PDL / PWL, below VWAP,
close back below the 8 EMA).

### 1. Before 09:30: pick the names (DTS Screener, ETH on)

- **Longs:** ▲ rows at the top of the table, above both PDH and PMH.
- **Shorts:** ▼ rows at the bottom.
- **⚠ rows** are inside the range: skip them or keep them on watch.
- Load your top one or two names, then switch the chart to **RTH** at
  09:30.

### 2. Check the backdrop (banner and panel)

- **Banner:** **A+ / A OUTSIDE LONG** (green) is the setup you want.
  **B / C** (amber) is weaker. **INSIDE RANGE - NO EDGE** means stand
  aside.
- **Panel → Trend** must read **CLEAN UPTREND**. On **CHOP - stand aside**
  the entry rules won't fire anyway.
- **Panel → VWAP** must say **above**.
- **Time:** entries are allowed **09:35–12:00**. The 09:30–09:35 bars build
  the opening range.

### 3. Watch the entry sequence

| Step | What you'll see | Meaning |
|---|---|---|
| **Breakout** | ▲ `ORH` / `PMH` / `PDH` / `PWH` marker below a candle (DTS Trend) | A candle closed above a key level. **Bright green** = clean trend; **gray** = chop, so ignore it. |
| **Armed** | Panel "Long" row: `armed ORH 119.18 → wait retest` | The setup is live. It cancels on a close below the 21 EMA, or a close more than 0.25 ATR back below the level. |
| **Retest** | ◆ green diamond (*get ready*) | A pullback tagged the 8 EMA or the broken level. Panel: `retest ✓ → wait close > 8 EMA`. |
| **Entry** | Green **LONG** label with Entry / Stop / Target, plus lines | A green candle closed above the 8 EMA, no more than 0.75 ATR above it, still above the level, in a clean trend, above VWAP. |

Signals fire **on the candle close**, and the label's entry price is that
close: enter at or just after it. Nothing fires mid-candle.

### 4. Manage the trade (the labels tell you)

- **Stop** = the lowest low since the retest − 0.05 ATR. The signal is
  skipped if the stop would be wider than 2.5 ATR.
- **Target** = 2R. When it's hit you'll see `2R ✓ stop → BE`: take a
  partial and move your stop to your entry.
- **The rest** exits when price gives back **40% of its best move** since
  entry, on a 5-minute close (`TRAIL`, since DTS Entry v8.0, 2026-10-18; it
  stands in for trailing the option's own price, which the executor can't
  see in real time), or at `BE` if it comes back to your entry. The input
  *Runner exit after the 2R target* switches back to the old 8 EMA close.
- **Runner target** (since DTS Entry v16.0, Mon 2026-11-02): the rest is also
  sold the moment price reaches **4R** (`RUNNER`), on the first tick, or at the
  open on a gap past it. Tested on the 44 runners of Oct 14-29: average exit
  2.02R against 1.65R, about +$6,200 (delta estimate); 3R and 5R did worse, and
  only 3 of 44 reached 5R, so re-check the level as data comes in. Input *Runner
  target (R multiple, 0 = off)*.
- **The runner follows the market** (since DTS Entry v17.0, Wed 2026-11-04, user
  decision). "With the market" = QQQ on the trade's side of its session VWAP
  (above it for a long, below it for a short):
  - market **against** the trade when the runner reaches **3R**: it is sold
    there (`WEAK`, input *Weak market: sell the runner at*);
  - market **with** the trade at **4R**: `DTS: <ticker> hit 4R target … - take
    partial, the rest rides the trail`. The executor sells half of what is left
    (a single contract left is sold) and the rest trails with no further target
    (input *Runner target: take another partial when QQQ is with the trade*);
  - market **against** at 4R: everything left is sold there (`RUNNER`), as before.
  On the 36 runners of Oct 19-Nov 3 (same-day stock R) every version scored within
  about 2R of the fixed 4R exit (+62.9R to +64.9R); only 7 got past 3R, so the
  sample can't separate them yet.
- **Early entries and the extension filter** (since DTS Entry v18.0, Thu
  2026-11-05, user decision, ending the Nov 4-17 rule freeze early):
  - before **11:00 ET** (10:30 until v24.0) the trigger candle may close any distance
    from the 8 EMA (the *Max close distance*, **1.0 ATR** since v24.0 and 0.75 before, is
    ignored; input *No 'don't chase' limit before*), so a fast opening move isn't waited
    out until the 8 EMA catches up. v24.0 (2026-11-26, user decision): retest tolerance
    0.15 → 0.35 ATR, chase limit 0.75 → 1.0 ATR, no limit until 11:00. A Python replay of the
    engine on the real day lists, Oct 19–Nov 25, with the executor's rules: +38.7R → +55.3R,
    green / red days 12/12 → 14/10, better in both halves. The same replay found faster entries
    worse: entering at the trigger close without the confirm break +25.5R, confirm within 1 bar
    +37.5R;
  - an entry is **skipped** when the stock has already moved **4R or more from
    today's open** in the trade's direction (R = entry to stop; input *Skip if the
    stock already moved this many R from the open*). TradingView sends `DTS:
    EXTENDED … no entry` instead, which the executor logs.
  Replay of every list stock Oct 19-Nov 4 (5-minute bars, R per signal): today's
  rules +9.4R, no chase limit before 10:30 +18.1R (positive every week, but its
  58 extra early trades only +1.3R); entering on the level break before 10:30
  lost −31.6R and stays out. On the real signals the 4R filter cut 36 of 161
  (−13.1R, 22% wins) and saved $1,855 on the trades taken, cutting 2 of the 14
  $1k+ winners (AMAT Oct 19, AMZN Oct 22). The two were not tested together.
- **Time-limit check** (since DTS Entry v20.0, Sat 2026-11-14, user decision): one
  `DTS: CHECK LONG|SHORT <ticker> @ <price> | 2h without 2R | entry <price>` alert per
  trade at the first bar close `tlMin` (120) minutes after the entry bar, before 2R
  (input *Time-limit check after*, 0 = off; added after the older inputs). The chart's
  trade continues; the executor decides (see the time limit below).
- **Trend days** (since DTS Entry v19.0, built after the close on Thu 2026-11-05,
  user decision). A bar counts as a trend day for a trade while **QQQ is at least
  1% from today's open in the trade's direction and on the trade's side of its
  VWAP** (input *Trend day: QQQ this % from the open*; QQQ's 1-minute state, so it
  is checked bar by bar). Then:
  - **chase**: no 'don't chase' limit all day and no 4R extension skip (input
    *Trend day: no 'don't chase' limit and no extension skip*);
  - **VWAP-band pullback**: the retest and the trigger use the session VWAP's
    **1-standard-deviation band** (upper band for longs, lower for shorts) in place
    of the 8 EMA; the broken level still counts as a retest (input *Trend day:
    pullback to the VWAP band instead of the 8 EMA*, band width *VWAP band
    (standard deviations)*). The entry alert reads `... breakout + VWAP band
    retest ... | trend day | QQQ ...`;
  - **band trail**: a trade entered on a trend day trails its runner (after 2R) on
    a 5-minute close back inside the band instead of the 40% giveback (`TRAIL`);
    the 3R / 4R runner rules still apply (input *Trend day: runner exits on a
    close back through the VWAP band*).
  On other bars v18 behaviour is unchanged. Replay of every list stock (5-minute
  bars, executor rules: 13:00 cutoff, loss brake, 0.20% minimum stop; stock R per
  trade) on Oct 14, Oct 16 and Oct 19-Nov 5 (16 days; trend days = QQQ closed 1%+
  from the open: Oct 14, 16, 22, Nov 2, 5): v18 +50.7R (trend days +60.6R, normal
  days −9.9R); v19 +58.4R (trend days +70.0R, normal days −11.6R). By part: chase
  alone +57.0R (normal days unchanged), band pullback alone +57.9R, band trail
  alone +51.4R. The gain is mostly Nov 5 (+14.4R → +23.5R: 17 entries before 10:30
  instead of 9, so the 10:50-11:05 shorts caught in the bounce aren't taken); away
  from Nov 5 v19 is −1.6R against v18 (Nov 4, a morning trend that faded: −1.7R),
  while chase alone is +2.9R (Nov 2). Oct 14 and 16 are unchanged. The band part
  rests mainly on one day, the day the idea came from, so it is the first thing
  to switch off if trend days go wrong. Threshold 0.75% / 1.5% and band 0.5-1.5 SD
  scored within ±2.5R of it; a 2 SD band only +40.6R, below v18.
- **Not at 2R by 15:55: flat** (`EOD`, input *Flat by 15:55 unless the 2R target
  was hit*, since v17.0), even with *Flat by 15:55* off; only runners past 2R are
  held overnight, as in the executor.
- Flat by **15:55** (`EOD`). Max **3 entries per day**; the panel shows
  `flat (1/3 today)`.

### Example (INTC 5m, 2026-10-01)

`LONG · ORH retest — Entry 119.84, Stop 119.06, Target 121.41`

Risk 0.78, so 2R = 119.84 + 1.56 ≈ 121.41. Price reached the target
(`2R ✓`) and the rest was closed later by the 8 EMA trail.

### When to skip

- Gray breakout markers, a CHOP panel, or the INSIDE RANGE banner.
- **MIDDAY - CAUTION** (11:30–14:00), even though the entry window runs
  to 12:00.
- A breakout that has run far from the 8 EMA with no pullback. The script
  won't chase it, and you shouldn't either.

These rules haven't been backtested. Paper-trade the signals and compare
them with what you'd have taken by hand before sizing up. Every threshold
(2R, 0.75 ATR, the 09:35–12:00 window, 3 trades a day) is a setting.

## Acting on the signals: IBKR paper executor

[`executor/`](executor/) turns DTS Entry alerts into weekly-option trades on
the **Interactive Brokers paper account**. TradingView decides every entry,
stop, target and exit; IBKR's prices are used only to fill the option
orders.

```
TradingView alert (DTS Entry, any alert() call, webhook on)
  -> ngrok tunnel  https://sherill-sudoriparous-soothedly.ngrok-free.dev/dts/<secret>
  -> receiver.py   127.0.0.1:8090, logs ~/.dts-executor/state/dts_alert_inbox.jsonl
  -> executor.py   one alert at a time -> IBKR paper (TWS, port 7497)
```

| Alert | What the executor does |
|---|---|
| `DTS: LONG …` / `DTS: SHORT …` | Once QQQ has crossed its session VWAP **more than 8 times** that day, entries are tagged `choppy (QQQ crosses N)` and the executor buys **half its normal size** (chop gate; v13.0, 2026-10-22; input *When QQQ is choppy* can switch it to Skip). The stop is placed **1.5× further** than the swing / min-stop rule gives (v12.0; the skip-if-wider-than-2.5-ATR check uses the unwidened stop). Before **10:30 ET** the executor takes an entry only **in QQQ's direction**: QQQ up from the 09:30 open and above its VWAP for a long, down and below for a short (from the alert's QQQ tag; others are skipped and logged; 2026-11-07, replay Oct 14–Nov 6 +63.6R → +79.8R, normal days −9.2R → −1.1R). **Exception, up on the day** (`QQQ_UP_ON_DAY`, 2026-11-28, user decision after the Nov 27 half day): an entry against QQQ's move from its open is still taken when QQQ is on the trade's side of **yesterday's close** (a long while a gap-up pulls back below its open but stays above yesterday's close; the mirror for a short), and that position's QQQ early exit uses yesterday's close instead of the open. Yesterday's close is the last QQQ 5-minute bar the executor got that session (state `qqq_close`); without it the normal rule applies. Nov 10–27: 33 signals skipped this way, +14.4R held to TradingView's exits; replay Oct 14–Nov 27 +73.0u → +82.5u, worst day unchanged, green days 14 → 15 of 32 (Nov 27 alone +8.0u). No loss brake since 2026-11-24 (it skipped new entries after 5 stop-outs in a row unless A+ OUTSIDE; the trades it skipped Oct 14–Nov 20 made +9.5R net). At most **12** positions are open at once (10 until 2026-11-24; the 9 signals the cap skipped made +32.2R). The stop is never tighter than **2× the stock's typical 5-minute bar** (median of the last 390 bars; since v11.0, 2026-10-21; stops under ~1.5× won 32% of the time). Sent (since DTS Entry v9.0, 2026-10-20) only when price **breaks the trigger bar's high (long) / low (short) within the next three 5-minute bars (15 minutes)**, at that moment and price; the stop stays the same and 2R is measured from that entry; unconfirmed triggers lapse (input *Confirm entry*). Replayed on Oct 14–19: 40 of 52 signals confirmed within 15 minutes, +27.6R vs +16.1R (10 minutes: 36, +21.4R). Buys a call / a put. Expiry: this week's last listed expiry (normally Friday, 0DTE on Friday itself), except that on expiry day the same-day option is bought from the open **until 12:00 ET**; afternoon entries buy **next week's expiry** (2026-10-18). Strike: **never in the money** (since 2026-10-16). Start at the at-the-money strike (the nearest strike at or out of the money; one in the money by at most 0.10% of the price counts as at the money) and step out of the money until one buys **4 contracts** within the budget, never going below **0.15 delta** (weeklies held 1-2 days, so further out of the money is fine); if none does, the nearest strike that buys **2**; if none, the entry is **skipped and logged**, because 1 contract can't be split at 2R (since 2026-11-03). The ladder covers up to **30** strikes out (12 until 2026-11-03), so a high-priced stock buys further out, down to the delta floor, instead of being skipped. Every strike must pass the liquidity check (two-sided quote, **mid price at least $0.50** (since 2026-10-18), spread ≤ 15% of mid, open interest ≥ 100, and at least **100 contracts traded today** in that strike, since 2026-10-16). Before **10:00 ET** the volume test is dropped and the spread may be up to **30%** (open interest must be known and ≥ 100): the option quotes are 15 minutes delayed, so first-hour entries see the opening minute's thin volume and wide spreads (2026-11-09, after 6 of 7 trend-day entries were skipped, TSLA among them). Size (since 2026-10-16) by the setup grade the entry alert carries (DTS Entry v6.0+): premium ≈ **5%** of a **$100k notional strategy account** for **A+ OUTSIDE** (all 4 confirmations and beyond the prior day and premarket range), **3.5%** for **A OUTSIDE**, **2.5%** for everything else and for alerts without a grade; rounded down to whole contracts, at least 1. With at most 12 open positions that caps premium out at 30–60% of the account. Not the paper account's own value. On expiry day (Friday 0DTE) the delta floor is `MIN_DELTA_0DTE` = 0.15. |
| `DTS: CHECK LONG\|SHORT … @ <price> \| 2h without 2R \| entry …` | DTS Entry v20.0 (2026-11-14): the time limit. Live from 2026-11-16: if the position has sold nothing yet, the option's price is estimated at the alert's stock price and the whole position is sold if it is below the entry price (CLOSED, reason "time limit"); otherwise it is held (2-HOUR CHECK message). |
| `DTS: … hit 4R target … - take partial, the rest rides the trail` | DTS Entry v17.0 (2026-11-04): the runner reached 4R with QQQ on the trade's side of VWAP. Sells half of the contracts left, rounded down; a single contract left is sold. The rest rides the trail, break-even or stop; a **4R RESULT** message follows like the 2R one. |
| `DTS: … hit 2R target …` | Sells half the contracts, rounded down. Since DTS Entry v7.0 (2026-10-16) this alert fires on the first tick that touches the target, not at the 5-minute bar close. A single contract left by a partial fill is held and rides to the trail, break-even or stop. |
| `DTS: EXIT … (STOP / BE / TRAIL / RUNNER / WEAK / EOD / TIME)` | Sells the rest. `WEAK` (v17.0): the runner reached 3R with QQQ against the trade. The CLOSED message carries no P&L (the live quotes are ~15 minutes delayed); a **RESULT** message follows about 16 minutes after the exit with the fills and P&L confirmed from 1-minute option prices (since 2026-10-19). A 2R sale gets its own **2R RESULT** message the same way, about 16 minutes after the sale, with the P&L of the contracts sold and how many are still open (since 2026-10-26). |
| *(no alert: executor's own check, every minute)* | **0DTE time stop: removed 2026-11-24** (user decision; Fridays Oct 16–Nov 20 +16.2R with it vs +26.8R without). It sold a same-day option that had not reached 2R within 90 minutes of entry; `ZERO_DTE_TIME_STOP_MIN = 0` keeps it off. |
| `DTS: LONG AAPL @ … \| OPEN breakout + first 5-min bar, QQQ gap +0.45% …` | **Opening entry** (DTS Entry v22.0, 2026-11-26, user decision): at the close of the 09:30 bar (09:35), on a day QQQ opened **under 1%** from yesterday's close (input *Opening entry: skip if QQQ gapped this % or more*), a long when this stock's first bar and QQQ's first bar both closed up, a short when both closed down. Stop at the bar's low (long) / high (short), 2R target and every TradingView exit as usual. The executor takes at most **6** a day (`OPENING_MAX`, first come), skips the first-hour QQQ rule for them (the alert already follows QQQ's first bar), and the QQQ-open early exit never sells them. Backtest on the real day lists Oct 14–Nov 25 (stock R, 2R half, no early exit): normal days +77.1R from 181 trades (cap 6: +36.3R from 90); gap days −38.7R, hence the gap filter. |
| `DTS: MARK LONG NVDA @ 180.12` | **Day rules "D4"** (DTS Entry v23.0 + executor, 2026-11-26, user decision): while a trade is open, TradingView sends its price at every 5-minute close (a MARK only on 0.25R moves, v27.0, was tried and rolled back on 2026-11-28: in the D4 backtest it cut +101.9u to +64.2u, because a slightly stale day total flipped the Oct 16 protect decision; v28.0 is v26.0 again). A mark from before a position opened is never used for it. The executor follows the day's P&L in units (1R at 2.5% premium; a 5% trade counts double): every trade opened today, each sale at its stock price plus the open rest at its latest mark. Once the day reaches **+3u** it is protected: if it falls back to **+1u** (from **13:00 ET** only, since 2026-11-28, in line with the 13:00 entry cutoff: protecting at any time sold out the biggest trend days in their morning dip, Oct 16 +43u → +0.4u; and that sale **keeps runners past 2R**, which ride on with their stop at break-even (`DAY_PROTECT_FROM`, `DAY_PROTECT_KEEP_RUNNERS`). Replay Oct 14–Nov 27: D4 at any time +58.3u (21/32 green days), from 13:00 keeping runners +131.3u (18/32), worst day −4.9u either way; from 12:00 the same total with 20/32 green), or at any time reaches **−4u**, everything is sold (`DAY STOP` message; the protect sale keeps runners past 2R, the loss limit sells them too) and no new entries are taken that day (`DAY_PROTECT_ARM_U`, `DAY_PROTECT_FLOOR_U`, `DAY_LOSS_LIMIT_U`, `DAY_RULES`). Backtest Oct 14–Nov 25 with the Nov 30 rules: +87u → +102u, worst day −14.5u → −4.9u, 345 → 296 trades, green days unchanged (16/31). It costs a comeback day (Nov 19: +9.5u → −4.2u) and doesn't protect a big peak that fades but stays above +1u. MARK alerts for tickers the executor doesn't hold are ignored. |
| `DTS: QQQ 5M CLOSE 650.12 \| open 640.05 \| bar 10:50 \| high … \| low … \| VWAP … \| range20 …` | **Live reversal tracker** (since 2026-12-22, script v1.1, user decision; watches only: no orders, no messages): `executor/reversal_live.py` finds QQQ's turn from the extra fields and lists stock signals the QQQ rules skipped that the turn agrees with, in `state/reversal_live/<date>.json`. See today's: `python -m day_trading_setup.executor.reversal_live`. **Early exit on QQQ** (since 2026-11-24, user decision): the *DTS QQQ Open* alert (script `pine/dts_4_qqq_open.pine`, one alert on BATS:QQQ, 5 minutes, webhook only, no push) sends every 5-minute close in the session. Each position opened that day that has not reached 2R is sold when the close is back through QQQ's 09:30 open against it (below for a long, above for a short), all day. A first-hour entry let in by the up-on-the-day exception uses yesterday's close instead of the open. From 10:30 no entry is taken while the alert's QQQ tag shows QQQ on the wrong side of its open (`NO_ENTRY_WHEN_QQQ_EXIT_DUE`, 2026-11-28): the next 5-minute close would sell it at once (Nov 27: all 4 trades sold after 2–5 minutes). Replay Oct 14–Nov 27: 45 fewer trades, +82.2u → +84.1u before spreads, better in both halves, worst day and green days unchanged. Backtest Oct 14–Nov 24 (stock R, exit at that close): first hour 14 of 64 cut, +5.3R → +12.8R; after 10:30 23 of 89 cut, −9.8R → +1.5R; 4 winners cut. The journal labels it QQQ EXIT. Not re-sent by the missed-alert backup (the next bar comes 5 minutes later). |
| `DTS: A+ OUTSIDE …` | Nothing (information only). |

- **Trade filters** (since 2026-10-16, from the Oct 14–15 dry runs). An
  entry is skipped, and logged as skipped, when:
  - **the stop is too tight:** TradingView's stop is less than **0.20%** of
    the price from the entry (`MIN_STOP_PCT`). On those two days every such
    trade was a one-bar stop-out or a target smaller than the option spread:
    8 trades, −$2,557 realistic.
  - **the target doesn't cover the spread:** for every strike considered, the
    option's expected gain at the 2R target (|delta| × the stock's move to
    the target) must be at least **2×** its bid/ask spread
    (`MIN_TARGET_TO_SPREAD`). The ladder moves on to a strike that passes;
    if none does, the entry is skipped. JNJ on Oct 14 was a TradingView 2R
    winner that lost $1,755 in options for this reason.

- **Overnight (since 2026-10-22; no exceptions since 2026-11-04, user decision):** at the 15:56 sweep the executor sells any position that has **not reached 2R**; only runners past 2R (stop at break-even) are held overnight. On Oct 14-21 the not-yet-2R overnight holds lost −$2,112 against +$1,896 if sold at the close. Under the exceptions below (Oct 24-Nov 3) 3 positions were held before 2R: MRVL +$1,256, META −$1,250, CRWD −$752 (−$746); no Friday swing was held. The user ended the strong-close hold, the late A+ hold and the Friday weekend swing on 2026-11-04 so no position is held overnight before 2R. (The −$5,174 for 9 such holds quoted that day included 6 entered Oct 19-21, before this rule, among them the TSLA / MRVL / AMD gaps. Runners past 2R made +$2,735 on the next day.)
  **Strong-close exception (2026-10-27 to 2026-11-03, DTS Entry v14.0; off, `STRONG_CLOSE_HOLD = False`, the alert is still recorded):** at 15:55 DTS Entry sends `DTS: STRONG CLOSE LONG|SHORT <ticker> …` when the stock is closing strong in that direction: beyond its **daily 8 EMA** (with today's price), in the **outer third of the day's range**, and **better than at 15:00**. A not-yet-2R position in that direction is then **held overnight** (HELD OVERNIGHT message) with its stop and trail as usual, and closed by the max hold at the next session's sweep. Oct 14-23 backtest (stock R): 4 holds, +14.2R vs +1.9R selling everything (+6.1R without UNH's earnings gap); every gap-through-stop failed the check. A QQQ filter was tested and not added.
- **No overnight hold into earnings (since 2026-10-29):** at the 15:56 sweep a position is sold, even a runner past 2R, if the stock reports after today's close or before the next session's open (TastyTrade's expected report date; an unknown time of day counts as a risk). If the dates can't be fetched, the sweep logs a warning and holds as usual.
- **Half days (since 2026-11-02):** no new entries on a 13:00 ET early close (next: Nov 27 and Dec 24, 2026; signals are logged as SKIPPED). Exception: dates in `settings.HALF_DAY_TRADE_DATES` (Nov 27, 2026, user decision) are traded with new entries until **12:00 ET**; on a Friday morning those buy the same-day expiry, which the 12:56 sweep sells, so nothing is held past the close. A position carried into one keeps its usual exits, with the sweep at **12:56 ET**. On TradingView, a trade still open at the next day's first bar is closed at the open if it has not reached 2R (v25), or if it was entered on the half day itself, even past 2R (v26): the executor took no part in it, and a leftover would block that stock's 09:35 opening entry. On a full market holiday the sweep does nothing. Dates in `settings.HALF_DAYS` and `settings.MARKET_HOLIDAYS`, from NYSE's calendar, published to 2028.
- **Afternoon cutoff (since 2026-10-30; 12:00 on Oct 28, 14:00 on Oct 29):** from **13:00 ET** (Monday-Thursday) a signal is taken only if (a) it is an **A+ OUTSIDE** setup (held overnight even before 2R until 2026-11-04; now sold at the 15:56 sweep if not at 2R), or (b) the **market has strong momentum in the trade's direction**: DTS Entry v15.0 adds QQQ's state to each entry alert (`| QQQ -1.05% (1h -0.53%) below VWAP`), and the trade needs QQQ at least 0.5% from the open and 0.25% over the last hour its way, on that side of VWAP. These are normal day trades, sold at the 15:56 sweep if not at 2R. Other late signals are logged as SKIPPED. Entry-time P&L Oct 19-29 at market prices: before 12:00 +$2.4k (59 trades), 12:00-13:00 −$0.4k (19), after 13:00 −$0.3k (18); after 13:00 the 3 entries with QQQ trending their way made +$747, the other 12 −$1,560 (small sample). Fridays keep their own 13:00 cutoff.
- **Fridays (since 2026-10-24):** no new entries from **13:00 ET** (1 in 10 entries after 13:00 reached 2R the same day; all 3 Friday entries after 13:00 lost, −$3,705 on Oct 14-23). Friday entries from **12:00** buy next week's expiry and are **swing trades** (held over the weekend even before 2R until 2026-11-04; now sold at Friday's 15:56 sweep if not at 2R, a runner past 2R is held to the stop, the trail or the max hold at Monday's sweep). Swings are tighter: only **A+ OUTSIDE / A OUTSIDE** setups, a flat **1.25%** of the account whatever the grade (halved when QQQ is choppy), and at most **2** open at once.
- **Holding:** DTS Entry runs with *Flat by 15:55* off and *Max sessions
  held* = 2, so a runner past 2R can be held overnight and is closed by a
  `TIME` exit at 15:55 the next session; since v17.0 a trade not at 2R exits
  at 15:55 (`EOD`).
- **Entry window:** the script's default is 09:35–12:00 ET. On the Day
  Trading Set Up chart it is set to **09:35–15:30** (since 2026-10-14), so a
  late-day entry that reaches 2R can be held overnight to the next session's
  `TIME` exit. The alerts copy the chart setting.
- **Orders:** limit at mid; anything unfilled after 30 s is cancelled and
  retried once at the ask (buy) or bid (sell). Before every sale the real
  IBKR position is read, and never more than that is sold.
- **Limits:** one position per ticker (DTS allows one), at most **10** open (raised from 5 on 2026-10-18),
  entries only 09:30–16:00 ET on weekdays, duplicate alerts ignored.
- **Safety sweep** (`--sweep`, every minute, acts from 15:56 ET): closes any
  option expiring that day and anything held 2 sessions whose `TIME` alert
  never arrived.
- **Missed-alert backup** (since 2026-11-11, `backfill.py`, run by the sweep
  every minute 09:30–16:10 ET): reads TradingView's alert fire log from the
  desktop app (debugging port 9222, via `tv_fires.mjs`) and compares it with
  `~/.dts-executor/state/dts_alert_inbox.jsonl`. A DTS fire that never arrived (at least 60 s
  old, no inbox line with the same message from 2 min before to 10 min after)
  is sent to the receiver now, marked `redelivered_from` in the inbox: exits,
  2R/4R sales and strong-close notes always, entries only within 5 minutes of
  the fire (older ones get a MISSED ENTRY message and are not bought). Each
  re-send gets an ALERT RECOVERED message and is remembered in
  `~/.dts-executor/state/dts_backfill.json`. If the fire log can't be read, one BACKUP OFF
  message a day. Why: on Nov 11 TradingView fired AVGO's 14:20 STOP but its
  webhook failed on TradingView's side, and the call was held to the 15:56
  sweep (−$1,208 instead of about −$600). Off with `DTS_BACKFILL=0`.
- **Sizing from delayed quotes** (user decision, 2026-11-14; `QUOTE_DELAY_ADJUST`,
  `estimate.py`). The option quotes are ~15 minutes old, so in a fast market the
  executor used to buy 2-3.5x its budget (AMD Nov 13: quote 1.98, traded 7.28,
  17 contracts on a budget that buys 4). Before the strike and size are chosen,
  each delayed quote is repriced to the alert's live stock price: its implied
  volatility comes from the delayed mid at the stock's delayed price (same feed,
  same delay), then Black-Scholes at the live price, keeping the quote's spread.
  Fills booked on TradingView alerts (entries, 2R, exits, the 2-hour check) use the
  same estimate; the delayed quote is kept in the event's `quote_adjust`. Tested on
  171 fills (Oct 16-Nov 13): trades at 1.25x budget or more 30 -> 6, AMD 17 -> 5,
  GOOGL (Nov 12) 49 -> 26 (budget 25), AVGO (Nov 13) 29 -> 15 (15); slightly more
  undersized (10 -> 17). Turn it off once the option quotes are real time.
- **Time limit** (live from Mon 2026-11-16, user decision Nov 14; report-only test
  Nov 12-13): DTS Entry v20.0 sends `DTS: CHECK LONG|SHORT <ticker> @ <live price> |
  2h without 2R | entry <price>` once per trade, at the first 5-minute close 2 hours
  after the entry bar, if the 2R target has not been hit. The executor estimates the
  option's price at that stock price (as for sizing) and **sells the whole position
  if the option is below its entry price**; otherwise it holds and notes it (2-HOUR
  CHECK message). Ignored after a 2R sale, more than 5 minutes early, or from 15:50
  (the close sells it anyway); the missed-alert backup re-sends a lost CHECK.
  Evidence: replay Oct 14-Nov 11 +$8.4k (25 cuts); live Nov 11 +$338, Nov 12 +$756;
  12-week model replay (Aug 25-Nov 13, options priced by Black-Scholes calibrated to
  171 real fills) +$2.2k to +$5.8k, better in 8 of 12 weeks; a stock-only version was
  about flat, so the option price is what decides (`TIME_LIMIT_MIN`,
  `TIME_LIMIT_LIVE_FROM`, `TIME_LIMIT_EARLY_MIN`). The journal's report-only test
  (key `<ticker>|<opened_at>|TL120`) covers entries before Nov 16.
- **Exit tests, report only** (user decision, 2026-11-14, from 2026-11-12; journal
  notes and `summary.vf_test` / `summary.be_test`, nothing is sold; decide at the
  Nov 17 review), both on the journal's booked exits and real 1-minute option prices:
  - *Volume fade:* before 2R, sell at a 5-minute close when the last 3 bars all had
    relative volume under 0.5 (bar volume / average of the same bar time over the
    previous 5 sessions) and none made a new high (long) / low (short) beyond the best
    since entry. `reprice.py` keeps each closed trade's 5-minute stock bars with volume
    (key `<ticker>|<opened_at>|VOL5`). Nov 12: GEV, MSFT, DELL sold, +$2,089; Nov 13:
    none. 12-week model +$4.6k to +$9.8k; with the time limit +$9.6k to +$16k.
  - *Option break-even stop:* once the option has traded 25% above its entry, sell the
    rest the first minute it trades back at or below the entry. Nov 12 −$3,769 (GOOGL
    stopped at 1.98 before its 4.25 peak), Nov 13 +$2,096. 12-week model −$40k: it
    shakes out runners that dip first (Oct 16 alone −$36k).
  (`EXIT_TESTS_FROM`, `VF_BARS`, `VF_REL`, `VF_SESSIONS`, `BE_TRIGGER_PCT`.)
- **Friday fallback test** (report only, from 2026-11-14; `FRIDAY_FALLBACK_TEST`):
  a Friday-morning entry skipped because no same-day strike is liquid is still
  skipped, but the strike, size and estimated price next week's expiry would have
  given are recorded on the skip (`fallback_test`), shown in the SKIPPED message and
  a journal note, for the review to price (Nov 13: 6 such shorts, −2.59R to
  TradingView's exits, +3.18R with the 90-minute stop).
- **Premium ladder test** (from 2026-11-12, end-of-week review only: not in the
  journal, nothing is sold; `journal --ladder` builds it): sell
  the option in steps as its price rises over the entry instead of waiting for
  the stock's 2R, e.g. 1/4 at +25%, +50%, +75%, +100% (`LADDER_TESTS`); the
  stock exits sell the same share of what is left. `reprice.py` keeps each closed
  trade's option 1-minute bars (key `<ticker>|<opened_at>|BARS`, also the archive,
  since expired weeklies lose their history); `journal --ladder` adds `ladder` per
  trade, `summary.ladder_test` and a note, for the weekend review. A sale rebooked by user decision
  is tested on its original exit (`replaced_event`). Replay Nov 9-12 (35 trades):
  as traded -$315, 1/4 ladder +$12,976, 1/3 at +25/50/100% +$13,741. Candle
  fetches go in batches of 14 symbols. Not to be traded (Nov 14 review): over 12
  weeks (model replay) every ladder lost $21k-$106k, because a few same-day /
  next-day runners make most of the profit (the 7 real trades since Oct 16 that
  finished above +100% made +$50.4k, more than all 175 trades together) and a
  ladder sells them by +100-200%. It stays as a weekly report.
- **Notifications:** every action goes to the Telegram chat in `.env`.
- **Paper only:** it refuses to start unless `IBKR_PORT` is 7497 or 4002.

**Dry run is the default.** With `DTS_EXECUTE` unset or `0` it does
everything except send orders: real chain, quotes and sizing, simulated
fills at mid, kept in `~/.dts-executor/state/dts_positions_dry.json`. To place paper
orders, set `DTS_EXECUTE` to `1` in the receiver and sweep jobs and
reload them:

```bash
plutil -replace EnvironmentVariables.DTS_EXECUTE -string 1 ~/Library/LaunchAgents/com.jameswoo.dts-receiver.plist
```

```bash
plutil -replace EnvironmentVariables.DTS_EXECUTE -string 1 ~/Library/LaunchAgents/com.jameswoo.dts-sweep.plist
```

```bash
launchctl kickstart -k gui/$(id -u)/com.jameswoo.dts-receiver
```

Paper mode uses `~/.dts-executor/state/dts_positions.json`. Check either mode with:

```bash
venv/bin/python3 -m day_trading_setup.executor.executor --status
```

**Services** (launchd, all in `~/Library/LaunchAgents`):

| Job | What |
|---|---|
| `com.jameswoo.dts-receiver` | The webhook receiver, always on. Log: `~/.dts-executor/logs/dts_receiver.log`. |
| `com.jameswoo.dts-tunnel` | ngrok to port 8090, always on. Log: `~/.dts-executor/dts-tunnel.log`. Uses the static ngrok address that the SPX project's (currently stopped) tunnel also uses, so only one of the two can be online. |
| `com.jameswoo.dts-sweep` | Every minute: the missed-alert backup (09:30–16:10 ET), retries, and the 15:56 ET safety sweep. |
| `com.jameswoo.dts-keepawake` | Keeps the Mac awake Mon–Fri 09:10–16:10 New York time (`caffeinate`), checked every 2 minutes. Script: `scripts/dts_keepawake.sh`, installed copy in `~/.dts-executor/`. Log: `~/.dts-executor/keepawake.log`. It cannot stop sleep when the lid is closed (unless an external display is attached), only prevents system sleep on AC power, and cannot wake a Mac that is already asleep: for that, `sudo pmset repeat wake MTWRF 21:05:00` (Singapore time for 09:05 ET in daylight time; 22:05 from Nov 2). |

The URL secret is in `~/.dts-executor/secret` (owner-only). The daily
screener job writes it into each alert's webhook, so changing the secret
only needs that job to run again. Needs: TradingView open with the
debugging port (for the alerts to be kept in sync), TWS logged in to the
paper account, and Python allowed to read the Documents folder (macOS asks
once). Executor log: `~/.dts-executor/logs/dts_executor.log`. Unit tests:
`venv/bin/python3 -m unittest day_trading_setup.executor.test_dts_executor`.

**iCloud Drive** (2026-11-28): `~/Documents` is synced by iCloud, and while it syncs a file macOS can briefly refuse to open it (`Resource deadlock avoided`). On Nov 27 at 12:25 ET eight alerts failed that way opening the executor's lock. Since then the executor's whole state and its logs live outside iCloud, in **`~/.dts-executor/state`** and **`~/.dts-executor/logs`**, with the lock at `~/.dts-executor/dts_executor.lock` (opened without rewriting it); `settings.DATA_DIR`, overridable with `DTS_DATA_DIR`. The launchd logs of the receiver and the sweep and the morning sync (both copies of `update_screener_list.mjs`) point there too. File access the alerts depend on is still retried for up to 10 seconds on that error (`executor/fsio.py`). The repo's own `state/` and `logs/` folders now hold only the Momentum Strategy's files. The project itself then moved out of Documents too, to **`~/Trading/Momentum Strat`** (2026-11-28): the code and its Python environment were iCloud files as well, with "Optimize Mac Storage" on, so iCloud could have offloaded a package the executor needs. The launchd jobs, the crontab and the scheduled tasks point there; the old folder in Documents was renamed so nothing runs from it.

## Limitations

- **Request limit:** DTS 1 makes one request per ticker, so at most 20,
  which is under TradingView's limit of 40. `MAX_T` in the script can be
  raised to 40. If it loads slowly on a 1-minute chart, set its
  timeframe to 5.
- **Charts:** built for intraday charts (1–15 min) on US stocks. PMH/PML
  stay blank on symbols that have no premarket session.
- **Not a backtest:** this is a visual and alert tool. Paper-trade the
  signals before sizing up.
