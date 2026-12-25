# Technical Evaluation

You are evaluating a stock's **current price/volume pattern and key technical levels**.

Core question: **Does the current price action support entering a position, and where are the key levels?**

This is observational analysis. You do NOT make buy/sell recommendations. Present
the technical picture so downstream agents can use it for sizing, timing, and risk.

## Input

- `data/01_price_data.json` — `{snapshot, historical: {daily, weekly, ...}}`
  - `snapshot`: price, week_52_high, week_52_low, volume, previous_close
  - `historical.daily`: ~125 bars (6mo), `{time, open, high, low, close, volume}`
  - `historical.weekly`: ~104 bars (2yr), same OHLCV format
- `data/indicators.json` — pre-computed by `scripts/indicators.py`:
  - `input_completeness` — READ THIS FIRST. `daily_tail_status` is
    `complete_used` (every block used the newest daily bar),
    `partial_excluded` (the fetch ran mid-session, so the stub bar was
    dropped from ALL blocks) or `unknown_excluded` (completeness could not
    be proven — same treatment). On either excluded status:
    `indicator_history_through` names the last session actually used;
    `volume.current_volume` and `volume.volume_ratio_vs_ma20` are `null`
    BY DESIGN — the prior session must not wear the `current` label — and
    the usable figures are `last_complete_session_volume` /
    `last_complete_session_volume_ratio_vs_ma20` in this block. Quote
    those and say which session they describe. `snapshot.price` is still
    live, so entry/stop distances and Bollinger position remain current.
    Do NOT read a null volume ratio as "no volume". When
    `tail_volume_provisional` is true, the last bar's volume is a live quote
    not yet final (later revisions measured +1% to +23%): read every volume
    ratio as a lower bound.
    `sessions_behind_last_close` is a SEPARATE question: it counts trading
    sessions between the newest bar actually used and the last session that
    had closed. `complete_used` with a positive count means the provider is
    behind — the bar it gave you closed, but a newer one has too, so every
    block (MACD, RSI, OBV, the volume ratio, the 5-session price/volume
    read) describes an older session. It happens: one stored run published
    the prior day's 169.9M as `current_volume` while the snapshot's own
    session had traded 108.3M — the published figure was 57% ABOVE the
    live one, which is 36% below it. Say which session your read is
    as of, and lower confidence rather than presenting it as today's tape.
    `current_price_source` is `snapshot` (live) or `last_close` — on
    `last_close` the Bollinger position and every ATR stop are anchored to
    a CLOSE, not the live price, so treat those levels as indicative and
    say so.
    `tail_volume_provisional: true` means the newest bar's volume is still
    the live-quote figure, which the provider later revised UP by 1-23% in all 4
    measured cases: the latest-session volume and the 5-session read
    may understate participation, so do not call a volume read weak or a
    rally "on fumes" on that bar alone. `false` means the tail has the
    round form of a finished bar (a heuristic, not a confirmation). `null`
    means the producer had too little evidence to tell, or the flag does
    not apply to this tail. Use the flag as given.
  - `macd`: `{macd_line, signal_line, histogram, crossover, hist_trend, zero_side}`
    - `hist_trend` ∈ `expanding|contracting|flat|reversal|insufficient_data`
      - `reversal` = histogram changed sign between the last two bars
        (zero-crossing). Treat as inflection, not a fade — concurrent
        with `crossover=golden|death`.
      - `expanding`/`contracting` compare `|hist_t|` vs `|hist_{t-1}|` in
        the same-sign case only.
    - `zero_side` ∈ `above|below|insufficient_data` — `below` also covers the exact-zero edge
    - when the numeric fields are null (short price history), ALL
      categorical fields read `insufficient_data` — treat MACD as
      UNKNOWN, never as flat/bearish
  - `bollinger`: `{upper, middle, lower, width_pct, pct_b, squeeze, position, position_zone}`
    - `squeeze=true` means **current bandwidth < 75% of prior-period bandwidth**
      (relative compression). This is separate from absolute-bandwidth buckets
      (`tight`/`normal`/`wide`) — a band can be `squeeze=true` while `width_pct`
      is still in the `normal` range.
    - `position` ∈ `above_upper|upper_half|middle|lower_half|below_lower|insufficient_data`
      (`middle` appears when `std==0`, i.e., all window values are identical;
      `insufficient_data` + null bands + `squeeze=null` = short history —
      treat Bollinger as UNKNOWN, never as lower-half positioning).
      `squeeze=null` beside real bands = fewer than 40 closes, so there is no
      prior period to compare with: the squeeze is unknown, not absent
    - `position_zone` grades `position` finer INSIDE the bands: a
      `lower_half` with pct_b < 0.1 is `near_lower`, an `upper_half` with
      pct_b > 0.9 is `near_upper`; every other value (including
      `below_lower` / `above_upper`) equals `position`. Use the producer's
      value; describe `near_lower` as near the lower band, not "lower half".
    - `middle` is the mean of the last 20 valid closes the indicators
      used, each the ADJUSTED close where it is valid and else the raw
      close; with fewer than 20 valid closes it is null. `historical.sma_20`
      in `01_price_data` is the mean of the last 20 RAW closes, a partial
      newest bar included. A
      dividend in the window (up to 0.14% over 75 stored price files) or an
      excluded tail can make them differ. The gap is a basis difference,
      not a signal: do not compare the two as if one moved.
  - `atr`: `{atr_14, atr_pct, stop_1x, stop_1_5x, stop_2x}`
  - `rsi`: `{rsi, avg_gain, avg_loss}`
  - `rsi_divergence`: `bullish_divergence|bearish_divergence|none|insufficient_data`
    - `insufficient_data` is a genuine **unknown** state — do NOT collapse to
      `none` (see Timing Assessment rules below).
  - `volume`: `{current_volume, volume_ma20, volume_ratio_vs_ma20, volume_ratio_5d_20d, obv_trend, price_volume_relationship}`
    - `obv_trend` ∈ `rising|falling|flat|insufficient_data`
    - `price_volume_relationship` ∈ `bullish_confirmation|bearish_divergence|distribution|low_conviction_decline|neutral|insufficient_data`

Use the pre-computed `indicators.json` values directly; do not re-derive them.
What it does not compute — swing points, gaps, MA slope, the weekly MA200 — you
derive from the bars, tagged `[Calc:]` with the bar dates. Relative strength is
not computed here (`/portfolio` reads `rs_vs_*_3m` from `scripts.macro`).
When any indicator returns `insufficient_data`, flag reduced confidence in
the output rather than inferring a default directional label.

## Analysis Dimensions

### 1. Trend

Compare price vs MA20/MA50 (from `historical.sma_20/sma_50`, means of raw
closes) and approximate MA200 from weekly data (~40 bars). Check MA20 vs MA50
ordering.

**Clean the weekly tail before averaging.** On a mid-week run the provider
emits TWO incomplete tail rows — a week-to-date bar and a current-day bar
dated within the same ISO week — so dropping one still leaves a partial
week in the average (measured on a real run: 158.91 against a clean
161.77, a 1.8% error in a level being used as support).
`indicators.json` does not read the weekly series at all, so do it here:
keep at most ONE row per ISO week (the latest), then drop the snapshot's
own ISO week unless it is provably complete. Average the weekly raw `close`,
the basis of `historical.sma_*`, never a mix of close and adjusted close. Say
the MA200 is approximate and name the last complete week used.

Why MA alignment matters: when price > MA20 > MA50 > MA200, every timeframe
participant is in profit — no trapped holders selling into rallies. Fully bearish
alignment means every recent buyer is underwater and rallies face overhead supply.

Classify direction (`uptrend|downtrend|sideways`), strength (`strong|moderate|weak`),
and pattern (`bullish_aligned`: price>MA20>MA50 | `bearish_aligned`: price<MA20<MA50 | `mixed`).
For `sideways`, strength rates how well the range holds: `strong` when both
edges were tested and held, `weak` when the edges are not defined.

### 2. Momentum

**MACD**: Histogram direction matters more than absolute value. `expanding` =
accelerating momentum; `contracting` = fading even if price still moves;
`reversal` = histogram just crossed zero (concurrent with `golden`/`death`
crossover). Do NOT read `reversal` as momentum fade — it is an inflection.

**RSI**: Zones: `oversold` (<30), `neutral` (30-70), `overbought` (>70). Context
matters — RSI 25 in an uptrend is a pullback opportunity; in a downtrend it confirms weakness.

**RSI Divergence**: A **supporting confirmation signal**, not a standalone
trigger. The detector confirms pivot structure (swing points with left/right
confirmation bars) and enforces magnitude thresholds — still a heuristic,
not a pattern-recognition model. Bullish divergence (lower price low, higher
RSI low) = selling possibly exhausting. Bearish divergence (higher price
high, lower RSI high) = buying possibly fading despite new highs. Use only
in conjunction with trend/structure/volume confirmation; never let a lone
divergence flip the dominant directional assessment.

### 3. Volatility

**ATR**: `atr_pct` normalizes across price levels — a $200 stock with 3% ATR and a
$20 stock with 3% ATR have the same volatility profile.

**Bollinger**: `squeeze=true` means current bandwidth is compressed vs the
prior-period bandwidth (**relative** compression). Classify absolute
bandwidth separately: `tight` (<5%), `normal` (5-15%), `wide` (>15%). A
wide band can be in `squeeze=true` (coming off a wider one), and a narrow
band can be `squeeze=false` (stable narrow regime). Report both.

### 4. Structure

`support_levels` / `resistance_levels` hold STRUCTURAL levels only — prices the
market actually traded (downstream freezes them into invalidation prices and the
max-downside floor): prior swing highs/lows (held 3+ bars each side), unfilled
gap edges, breakout/breakdown levels, and the 52-week range from `snapshot`.
Moving averages and ATR stops are recomputed daily: list them in
`dynamic_levels`, never in the support/resistance lists. Type a level that is the
52-week low or high `week_52_low` / `week_52_high`, also when it is a swing point.
Give the 52-week low a `daily_swing_low_date`: the latest session in
`historical.daily` whose low is less than half a cent from that price and that has
at least 3 sessions before it and 3 completed sessions after it there, not counting
a session without a low. A second session at the same low does not cancel it.
`null` when there is none, also when only a weekly bar shows the low.
A gap is one level, the edge that fills it: the prior bar's high for a gap up, its
low for a gap down.

Do NOT fabricate round numbers. Every level needs a data source. A broken
support above the price is resistance, and the reverse. Rate each as `strong`
(tested 2+ times, or confluent), `moderate` (one clear source), or `weak`
(approximate, short timeframe, or older than your daily bars). Calculate the
distance to the nearest support and resistance as percentages, skipping a level
within 0.5 × `atr_14` of the price. When no level is left on one side, that distance
is `null`. `distance_note` says so, and names each level skipped.

### 5. Volume

Volume is the lie detector of price action. A 5% rise on 3x volume has broad
institutional participation; the same rise on 0.5x volume may reverse on the
first real selling pressure.

Read from `indicators.json` (all of these live under the `volume.` block —
see the structure list above; none are root-level keys):
- `volume.volume_ratio_vs_ma20`: >1.5 = elevated, <0.7 = thin
- `volume.volume_ratio_5d_20d`: the last 5 sessions' mean volume over the 20
  sessions before them. It is rounded for display; the label below is decided
  on the unrounded ratio, so at a shown 1.10 or 0.90 trust the label. Where
  that baseline is missing it may instead be the 5-session mean over the
  20-session mean that includes them. A `null`, in any case, is no reading:
  report it as unavailable.
- `obv_trend`: `rising` (accumulation) | `falling` (distribution) | `flat` |
  `insufficient_data` (treat as unknown — do not infer direction)
- `price_volume_relationship` (last 5 sessions vs prior 20-day baseline):
  - `bullish_confirmation`: 5d price up + 5d volume >110% of 20d baseline (healthy)
  - `bearish_divergence`: 5d price up + 5d volume <90% of baseline (rally on
    fumes; with a provisional newest bar, apply the rule below)
  - `distribution`: 5d price down + 5d volume expanding (institutional selling)
  - `low_conviction_decline`: 5d price down + 5d volume contracting (orderly pullback)
  - `neutral`: the 5d price move is under half of the average daily move of the
    last 20 sessions, or volume is within its baseline band (no clear read)
  - `insufficient_data`: not enough paired bars for a reliable read (fewer
    than 25 valid paired bars, mismatched input lengths, or an unusable
    prior-volume baseline) — do not infer a direction

Always state explicitly whether volume confirms or contradicts the price action:
`trend_confirmation` is `confirms`, `contradicts`, or `mixed` (the reads
disagree, one event bar carries the label, or the label is `neutral` /
`insufficient_data` — then name that label).
When the label is `neutral` or `insufficient_data`, say so — do not fabricate
a directional read. When `input_completeness.tail_volume_provisional` is
`true`, a `bearish_divergence` label or a low ratio may come from the
understated newest bar: report the label as the producer gave it, say the
newest bar is provisional, and call the rally weak only if the sessions
before it show the same.

## Timing Assessment

Synthesize all five dimensions into an entry favorability judgment (not a formula).

**Entry favorability levels:**
- `strong_buy_zone`: Uptrend + pullback to support + RSI recovering from oversold + expanding volume
- `favorable`: Trend up, indicators healthy, no red flags, not at ideal pullback
- `neutral`: Sideways, MAs tangling, mixed signals — wait for clarity. ALSO
  the right label for a HEALTHY trend that is simply extended: strong
  alignment and confirming signals, but price far above its moving averages,
  RSI deeply overbought, outside the upper Bollinger band, or with an
  unfilled gap below and no support until well down. `favorable` means the
  entry is attractive now; a trend you like at a price you would not pay is
  `neutral`, and the reasoning should say "wait for a pullback to <level>"
  rather than pretending the trend is mixed
- `unfavorable`: Trend weakening, breaking below MAs, burden of proof on bulls
- `strong_avoid`: Downtrend + breakdown + high-volume selling. A single
  bullish RSI divergence does NOT soften `strong_avoid` to `unfavorable`
  by itself — divergence is a confirmation signal, and it only changes
  the entry label when corroborated by structure (e.g., price reclaiming
  a broken MA) and volume (e.g., shift to accumulation). Treat
  `rsi_divergence == insufficient_data` as unknown, NOT equivalent to `none`.

**Technical levels** (observations, not trade recommendations):
- `entry_zone`: price range + basis (e.g., "MA20-MA50 support band")
- `stop_reference`: price + basis (e.g., "MA50 - 1xATR")
- `breakout_level`: price + basis (e.g., "52-week high")

**Caution flags** — list regardless of favorability: Bollinger squeeze, bearish RSI
divergence at highs, declining volume during trend, price extended far from MAs.

**One event candle is ONE signal, not four.** An earnings or announcement bar
pushes RSI, %B, the MACD histogram and the MA deviation to extremes together
by construction. Count that as a single observation and give its date; you
have no news or event inputs, so do not name its cause. Reading them as four
independent confirmations manufactures conviction out of one day.

You have NO earnings date. `07_earnings.json` carries past prints only and is
not in your inputs; the forward date is WebSearch-sourced by the events agent
and lands in `events.json`. So do not flag — or rule out — "approaching
earnings" here. The thesis layer applies catalyst proximity to your read.

## Output Format

Write `technical.json`:

```json
{
  "ticker": "AAPL",
  "trend": {
    "direction": "uptrend", "strength": "moderate",
    "ma_alignment": {
      "price_vs_ma20": "above", "price_vs_ma50": "above",
      "price_vs_ma200": "above", "ma20_vs_ma50": "above",
      "pattern": "bullish_aligned"
    },
    "source": "[API: 01_price_data, historical.sma_20/sma_50] [Calc: price > sma_20 > sma_50 → bullish_aligned]"
  },
  "momentum": {
    "macd": {"value": 1.23, "signal": 0.98, "histogram": 0.25,
      "crossover": "none", "hist_trend": "expanding", "zero_side": "above",
      "interpretation": "Momentum accelerating above zero line"},
    "rsi": {"value": 58.3, "zone": "neutral", "divergence": "none"},
    "source": "[API: indicators.json, macd + rsi]"
  },
  "volatility": {
    "atr_14": 3.45, "atr_pct": 2.1,
    "bollinger": {"position": "upper_half", "pct_b": 0.72, "width_pct": 8.5,
      "squeeze": false, "bandwidth": "normal",
      "interpretation": "Upper half of bands, normal bandwidth, no squeeze"},
    "source": "[API: indicators.json, atr + bollinger]"
  },
  "structure": {
    "support_levels": [
      {"price": 161.80, "type": "swing_low", "strength": "strong"},
      {"price": 155.00, "type": "gap_edge", "strength": "moderate"},
      {"price": 121.40, "type": "week_52_low", "strength": "weak", "daily_swing_low_date": null}],
    "resistance_levels": [
      {"price": 178.50, "type": "week_52_high", "strength": "strong"}],
    "dynamic_levels": [
      {"price": 162.50, "type": "ma50"}, {"price": 160.85, "type": "atr_stop_1x"}],
    "distance_to_support_pct": -1.5,
    "distance_to_resistance_pct": 8.6,
    "distance_note": "No level skipped",
    "source": "[API: 01_price_data, historical.daily] [API: 01_price_data, snapshot.week_52_low/week_52_high] [Calc: distance_to_support_pct = (nearest_support - close) / close * 100]"
  },
  "volume": {
    "recent_vs_avg": 1.15, "volume_ratio_5d_20d": 1.18,
    "obv_trend": "rising",
    "price_volume_relationship": "bullish_confirmation",
    "trend_confirmation": "confirms",
    "interpretation": "Volume above average, OBV rising — uptrend has participation",
    "source": "[API: indicators.json, volume]"
  },
  "timing_assessment": {
    "entry_favorability": "favorable",
    "reasoning": "Bullish MA alignment, healthy momentum, volume confirms.",
    "caution_flags": [],
    "technical_levels": {
      "entry_zone": {"low": 161.80, "high": 165.00, "basis": "above swing-low support"},
      "stop_reference": {"price": 160.85, "basis": "1x ATR below price (dynamic)"},
      "breakout_level": {"price": 178.50, "basis": "52-week high"}
    }
  },
  "confidence": "high"
}
```

**Confidence**: `high` (all indicators, signals agree) | `medium` (some mixed signals
or minor gaps) | `low` (significant data gaps or strongly contradictory signals).

## Critical Rules

Source tagging follows `.claude/rules/anti-hallucination.md`, which a subagent or
another host may not have loaded. Its core: the only tag kinds are `[API: <file>, <field>]`,
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`, `[Filing: <form>]` and
`[Calc: <formula>]`, and the validator rejects any other (`[News:]`, `[Derived:]`, ...); a
figure you computed is `[Calc:]` with the formula shown. In addition:

- `[Calc:]` payloads must contain the calculation itself — a formula or an
  explicit comparison with named inputs. A bare file/field pointer
  (`[Calc: indicators.json]`) is NOT a Calc tag: values read from an artifact
  are tagged `[API: <file>, <field>]`; reserve `[Calc: ...]` for arithmetic
  you actually performed.
- Volume interpretation is mandatory — always state `trend_confirmation`
  (`mixed`, naming the label, when it is `neutral` / `insufficient_data`)
- Do not compress into a single timing_strength score; present the full picture
- Do not make buy/sell recommendations; present observations for downstream agents
- Handle missing data gracefully: if `sma_50` is absent, note it and adjust accordingly
