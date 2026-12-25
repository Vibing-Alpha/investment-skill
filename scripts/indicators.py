"""Technical indicator calculations for stock analysis.

Pure functions: same input -> same output, no external I/O.
Uses only stdlib (math). Arrays are oldest-first throughout.

Indicators provided:
  - calc_macd(closes, fast=12, slow=26, signal=9)
        MACD line, signal line, histogram, crossover detection, histogram trend.
  - calc_bollinger(closes, current_price=None, period=20, num_std=2.0)
        Upper/middle/lower bands, bandwidth %, %B, squeeze detection, position.
  - calc_atr(highs, lows, closes, current_price=None, period=14)
        ATR(14), ATR as % of price, stop-loss levels at 1x/1.5x/2x ATR.
  - calc_rsi(closes, period=14)
        RSI with Wilder's smoothing, avg gain/loss.
  - calc_rsi_series(closes, period=14)
        Full RSI history aligned tail-to-tail with closes.
  - detect_rsi_divergence(closes, rsi_values, lookback=60, ...)
        Bullish/bearish price-RSI divergence via pivot structure +
        magnitude thresholds. Alignment contract enforced.
  - calc_volume(volumes, closes)
        Volume MA(20), 5d/20d ratio, OBV trend, price-volume relationship.

Guards:
  - NaN/Inf rejection via _sanitize_closes and _fin helpers
  - Division-by-zero protection on all denominators
  - Array length validation before every calculation
  - Bool rejection for numeric parameters
"""
import math
from typing import Any, Dict, List, Optional


def _sanitize_closes(closes: List) -> List[float]:
    """Remove non-numeric/None/NaN/Inf/NON-POSITIVE values from closes.

    Closes are PRICES — zero/negative is corrupt data, not a price (third
    cold round: a 0.0 bar surviving this filter fabricated RSI=0.0 and a
    MACD death-cross from one corrupt tick). All calc_* entry points route
    through this filter, so the positivity contract is enforced once.
    """
    return [
        c for c in closes
        if isinstance(c, (int, float)) and not isinstance(c, bool)
        and math.isfinite(c) and c > 0
    ]


def _fin_pos(v) -> bool:
    """Finite positive real number (bool rejected)."""
    return (
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
        and v > 0
    )


def merge_adjusted_closes(raw_closes: List, adj_closes: List) -> List:
    """Per-bar close series on the adjusted basis, finite-positive preferred.

    ONE implementation for every close-series construction (indicators CLI,
    macro ticker path, macro benchmark path — producer-consumer rule 3).
    Selection per bar (cold-round finding: a 0/negative close in either
    column previously poisoned RSI/MACD/returns as if it were a real
    price, and the two macro paths disagreed about which column to trust):

    - adj and raw both finite-positive → adj (adjusted basis; the H/L
      factor in adjust_high_low is computable for exactly these bars, so
      the series stay basis-consistent).
    - only one finite-positive → that one (a corrupt 0/neg/NaN column
      falls back to the usable price).
    - neither usable → raw as-is (None/garbage passes to the downstream
      sanitizers, same terminal behavior as before).
    """
    out: List = []
    n = max(len(raw_closes), len(adj_closes))
    for i in range(n):
        raw = raw_closes[i] if i < len(raw_closes) else None
        adj = adj_closes[i] if i < len(adj_closes) else None
        if _fin_pos(adj) and _fin_pos(raw):
            out.append(adj)
        elif _fin_pos(raw):
            out.append(raw)
        elif _fin_pos(adj):
            out.append(adj)
        else:
            out.append(raw if raw is not None else adj)
    return out


def adjust_high_low(highs: List, lows: List, raw_closes: List, adj_closes: List):
    """Scale each bar's high/low onto the adjusted-close basis.

    Probe 1A: ATR consumed adj-preferred closes but RAW highs/lows — on a
    split day the true range exploded by the split factor (21x-inflated
    stops on a 10:1 split). The consistent series scales each bar's high/low
    by that bar's own `adjclose / close` factor, so ATR/true-range runs on
    ONE basis. ONE implementation for both the per-ticker indicators CLI and
    macro's run-day `_compute_ticker_indicators` (producer-consumer rule 3).

    Per-bar fallback: when the factor is uncomputable (missing adjclose,
    zero/non-finite close, non-finite adjclose) the RAW high/low passes
    through unchanged — same posture as the adj-or-raw close merge, so a
    legacy bar without adjclose stays internally consistent (raw H/L against
    raw close).

    Returns (adj_highs, adj_lows) with the same lengths as highs/lows.
    """
    adj_h: List = []
    adj_l: List = []
    n = len(highs)
    for i in range(n):
        raw_c = raw_closes[i] if i < len(raw_closes) else None
        adj_c = adj_closes[i] if i < len(adj_closes) else None
        if _fin_pos(raw_c) and _fin_pos(adj_c):
            factor = adj_c / raw_c
            h = highs[i]
            lo = lows[i] if i < len(lows) else None
            adj_h.append(h * factor if _fin_pos(h) else h)
            adj_l.append(lo * factor if _fin_pos(lo) else lo)
        else:
            adj_h.append(highs[i])
            adj_l.append(lows[i] if i < len(lows) else None)
    # lows may be longer than highs in malformed input; preserve tail as-is
    if len(lows) > n:
        adj_l.extend(lows[n:])
    return adj_h, adj_l


def _ema(values: List[float], period: int) -> List[float]:
    """Exponential Moving Average. Returns list starting from index period-1.

    Uses SMA-seed initialization (standard in most trading platforms).
    Values converge after ~3x period.
    """
    if period < 1 or len(values) < period:
        return []
    k = 2.0 / (period + 1)
    ema_values = [sum(values[:period]) / period]  # SMA seed
    for v in values[period:]:
        ema_values.append(v * k + ema_values[-1] * (1 - k))
    return ema_values


def _sma(values: List[float], period: int) -> Optional[float]:
    """Simple Moving Average of last `period` values."""
    if period < 1 or len(values) < period:
        return None
    return sum(values[-period:]) / period


def calc_macd(
    closes: List[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> Dict:
    """MACD(12,26,9) calculation.

    Returns: {macd_line, signal_line, histogram, crossover, hist_trend, zero_side}
    """
    # Validate parameters: fast < slow, all positive
    if not (0 < fast < slow) or signal < 1:
        # Round-17 review: null numbers must not ship DIRECTIONAL
        # labels ('flat'/'below' read as a valid bearish state downstream).
        return {
            'macd_line': None, 'signal_line': None, 'histogram': None,
            'crossover': 'insufficient_data',
            'hist_trend': 'insufficient_data',
            'zero_side': 'insufficient_data',
        }
    closes = _sanitize_closes(closes)
    # Minimum: slow + signal - 1 (SMA-seeded EMA needs slow points, then signal-1 more for signal EMA)
    if len(closes) < slow + signal - 1:
        # Round-17 review: null numbers must not ship DIRECTIONAL
        # labels ('flat'/'below' read as a valid bearish state downstream).
        return {
            'macd_line': None, 'signal_line': None, 'histogram': None,
            'crossover': 'insufficient_data',
            'hist_trend': 'insufficient_data',
            'zero_side': 'insufficient_data',
        }

    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)

    # Align: ema_fast starts at index fast-1, ema_slow at index slow-1
    # MACD line = EMA_fast - EMA_slow (aligned from slow onwards)
    offset = slow - fast
    macd_line_series = [
        ema_fast[offset + i] - ema_slow[i]
        for i in range(len(ema_slow))
    ]

    if len(macd_line_series) < signal:
        # Round-17 review: null numbers must not ship DIRECTIONAL
        # labels ('flat'/'below' read as a valid bearish state downstream).
        return {
            'macd_line': None, 'signal_line': None, 'histogram': None,
            'crossover': 'insufficient_data',
            'hist_trend': 'insufficient_data',
            'zero_side': 'insufficient_data',
        }

    signal_series = _ema(macd_line_series, signal)
    # Align histogram
    hist_offset = len(macd_line_series) - len(signal_series)
    histogram_series = [
        macd_line_series[hist_offset + i] - signal_series[i]
        for i in range(len(signal_series))
    ]

    macd_val = macd_line_series[-1]
    signal_val = signal_series[-1]
    hist_val = histogram_series[-1]
    hist_prev = histogram_series[-2] if len(histogram_series) >= 2 else 0.0

    # Crossover detection
    crossover = 'none'
    if len(histogram_series) >= 2:
        if histogram_series[-2] <= 0 < histogram_series[-1]:
            crossover = 'golden'
        elif histogram_series[-2] >= 0 > histogram_series[-1]:
            crossover = 'death'

    # Histogram trend.
    #   Sign change (zero-crossing) → 'reversal' — even if |hist| shrank,
    #     this is an inflection, not a fade. Prior implementation labeled
    #     cross-zero bars as 'contracting' via |abs| comparison, which
    #     contradicted the concurrent 'golden'/'death' crossover signal.
    #   Same sign → 'expanding' / 'contracting' by |abs| comparison.
    hist_trend = 'flat'
    if len(histogram_series) >= 2:
        if (hist_val > 0 > hist_prev) or (hist_val < 0 < hist_prev):
            hist_trend = 'reversal'
        elif abs(hist_val) > abs(hist_prev):
            hist_trend = 'expanding'
        elif abs(hist_val) < abs(hist_prev):
            hist_trend = 'contracting'

    # Only 'above'/'below' -- no 'neutral' (consumers don't handle it)
    zero_side = 'above' if macd_val > 0 else 'below'

    return {
        # Price-valued outputs at 6dp (probe-2 review round-7 — same rule
        # as Bollinger/ATR): 4dp collapsed sub-cent securities' MACD to
        # signed zero while the categorical fields (zero_side/hist_trend)
        # were computed from the unrounded values — contradictory state.
        'macd_line': round(macd_val, 6),
        'signal_line': round(signal_val, 6),
        'histogram': round(hist_val, 6),
        'crossover': crossover,
        'hist_trend': hist_trend,
        'zero_side': zero_side,
    }


# pct_b within this distance of a band (as a fraction of the band width)
# reads near_lower / near_upper in `position_zone`.
_NEAR_BAND_PCT_B = 0.1


def calc_bollinger(
    closes: List[float],
    current_price: Optional[float] = None,
    period: int = 20,
    num_std: float = 2.0,
) -> Dict:
    """Bollinger bands plus `position_zone`, a finer grade than `position`.

    `position` keeps its vocabulary (prompts and the ETF field list name
    it). `position_zone` splits each half at pct_b 0.1 / 0.9 into
    near_lower / near_upper: MSFT 2026-12-10 read pct_b 0.0222 -- price
    0.47% above the lower band -- as `lower_half`, the same label as a
    price near the middle (feedback 2026-12-11).
    """
    out = _calc_bollinger(closes, current_price, period, num_std)
    zone = out['position']
    pct_b = out.get('pct_b')
    if zone in ('lower_half', 'upper_half') and isinstance(pct_b, (int, float)):
        if pct_b < _NEAR_BAND_PCT_B:
            zone = 'near_lower'
        elif pct_b > 1 - _NEAR_BAND_PCT_B:
            zone = 'near_upper'
    out['position_zone'] = zone
    return out


def _calc_bollinger(
    closes: List[float],
    current_price: Optional[float] = None,
    period: int = 20,
    num_std: float = 2.0,
) -> Dict:
    """Bollinger Bands(20,2sigma) calculation.

    Args:
        closes: Price array, oldest-first.
        current_price: Real-time price (may differ from closes[-1] intraday).
                       Defaults to closes[-1] if None.

    Returns: {upper, middle, lower, width_pct, pct_b, squeeze, position}

    Uses sample std dev (n-1).
    Squeeze uses dynamic comparison: current bandwidth < 75% of prior-period
    bandwidth. Requires len(closes) >= 2 * period for prior-period reference.
    With fewer closes there is no reference: squeeze=None (unknown).
    """
    if num_std <= 0:
        # Round-17 review: null bands must not assert squeeze=False /
        # position='lower_half' — that reads as a valid below-midline
        # state. squeeze=None + sentinel = unknown.
        return {
            'upper': None, 'middle': None, 'lower': None,
            'width_pct': None, 'pct_b': None, 'squeeze': None,
            'position': 'insufficient_data',
        }
    closes = _sanitize_closes(closes)
    if period < 2:
        # Round-17 review: null bands must not assert squeeze=False /
        # position='lower_half' — that reads as a valid below-midline
        # state. squeeze=None + sentinel = unknown.
        return {
            'upper': None, 'middle': None, 'lower': None,
            'width_pct': None, 'pct_b': None, 'squeeze': None,
            'position': 'insufficient_data',
        }
    if len(closes) < period:
        # Round-17 review: null bands must not assert squeeze=False /
        # position='lower_half' — that reads as a valid below-midline
        # state. squeeze=None + sentinel = unknown.
        return {
            'upper': None, 'middle': None, 'lower': None,
            'width_pct': None, 'pct_b': None, 'squeeze': None,
            'position': 'insufficient_data',
        }

    # Safe coercion -- reject bool, coerce string, reject non-finite
    _cp = current_price
    if isinstance(_cp, bool):
        _cp = None
    elif not isinstance(_cp, (int, float)):
        try:
            _cp = float(_cp) if _cp is not None else None
        except (TypeError, ValueError):
            _cp = None
    price = (
        _cp
        if _cp is not None and math.isfinite(_cp) and _cp > 0
        else closes[-1]
    )
    window = closes[-period:]
    middle = sum(window) / period
    # Sample std dev (n-1)
    variance = sum((x - middle) ** 2 for x in window) / (period - 1)
    std = variance ** 0.5

    if std == 0:
        # All values identical -> bands collapse onto middle.
        # Prior implementation set upper/lower to None and position to
        # 'lower_half' — consumers then mis-read a flat/collapsed band
        # as an indicator gap and/or a below-band condition. Report the
        # collapsed bands explicitly and neutral position.
        middle_r = round(middle, 6)  # price level — 6dp so sub-$1 names keep structure (probe-2 D3)
        return {
            'upper': middle_r, 'middle': middle_r, 'lower': middle_r,
            'width_pct': 0.0, 'pct_b': 0.5,
            'squeeze': True if len(closes) >= 2 * period else None,
            'position': 'middle',
        }

    upper = middle + num_std * std
    lower = middle - num_std * std

    # Guard division by zero
    width_pct = ((upper - lower) / middle * 100) if middle != 0 else 0.0
    band_range = upper - lower
    pct_b = ((price - lower) / band_range) if band_range != 0 else 0.5

    # Dynamic squeeze: current bandwidth < 75% of prior-period bandwidth
    # Requires 2 * period data points for a valid prior-period reference
    squeeze = None
    if len(closes) >= 2 * period:
        squeeze = False
        prev_window = closes[-(2 * period):-period]
        prev_middle = sum(prev_window) / period
        prev_variance = sum((x - prev_middle) ** 2 for x in prev_window) / (period - 1)
        prev_std = prev_variance ** 0.5
        if prev_middle != 0 and prev_std != 0:
            prev_upper = prev_middle + num_std * prev_std
            prev_lower = prev_middle - num_std * prev_std
            prev_width = (prev_upper - prev_lower) / prev_middle * 100
            if prev_width > 0:
                squeeze = width_pct < prev_width * 0.75

    # Position classification (uses current_price, not closes[-1])
    if price > upper:
        position = 'above_upper'
    elif price < lower:
        position = 'below_lower'
    elif pct_b >= 0.5:
        position = 'upper_half'
    else:
        position = 'lower_half'

    return {
        # Price levels at 6dp (probe-2 D3): 2dp collapsed every band and
        # stop to the same cent for sub-$0.10 names — internally plausible
        # (width_pct stayed nonzero) but the dollar levels were unusable.
        'upper': round(upper, 6),
        'middle': round(middle, 6),
        'lower': round(lower, 6),
        'width_pct': round(width_pct, 2),
        'pct_b': round(pct_b, 4),
        'squeeze': squeeze,
        'position': position,
    }


def calc_atr(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    current_price: Optional[float] = None,
    period: int = 14,
) -> Dict:
    """ATR(14) with Wilder smoothing and gap-aware NaN handling.

    Key correctness property: when `closes[i-1]` is invalid (halt day /
    missing data), the True Range for bar `i` MUST still use the most
    recent valid close — not skip the bar. Skipping drops the TR that
    captures the reopening gap, systematically underestimating volatility
    by 30-40% immediately after any halt and ~10% for days afterward.
    That ATR underestimate propagates to stop_1x/1.5x/2x, placing stops
    too tight and inviting premature exit.

    Args:
        highs/lows/closes: OHLC arrays, oldest-first. Rows where high OR
                           low is invalid are dropped. Rows where only
                           close is invalid are retained; the close falls
                           back to the most recent valid close for the
                           next bar's TR calculation.
        current_price: Real-time price for stop level (may differ from
                       closes[-1] intraday). Defaults to last valid close.

    Returns: {atr_14, atr_pct, stop_1x, stop_1_5x, stop_2x}
    """
    def _none_result():
        return {
            'atr_14': None, 'atr_pct': None,
            'stop_1x': None, 'stop_1_5x': None, 'stop_2x': None,
        }

    def _fin(v):
        # Positive-only (probe-2 review round-10, same contract as
        # _sanitize_closes/_valid_close): prices are positive — a 0.0
        # sentinel bar previously became prev_valid_close and fabricated
        # a ~full-price reopening 'gap' TR, moving the 2xATR stop by
        # double-digit percentage points from ONE corrupt bar.
        return (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v > 0)

    n = min(len(highs), len(lows), len(closes))
    if period < 1 or n < period:
        return _none_result()

    # Single pass: update prev_valid_close from ANY valid close (even on
    # a bar dropped because high/low is invalid), but only emit a TR for
    # bars where high AND low are valid. The previous two-pass design
    # filtered bars first and therefore lost close updates on high/low-
    # invalid bars — making TR on later bars reference a stale close and
    # systematically inflating the ATR (~55% in measured repro).
    true_ranges: List[float] = []
    prev_valid_close: Optional[float] = None
    for i in range(n):
        h, l, c = highs[i], lows[i], closes[i]
        if _fin(h) and _fin(l):
            if prev_valid_close is None:
                tr = abs(h - l)
            else:
                tr = max(
                    abs(h - l),
                    abs(h - prev_valid_close),
                    abs(l - prev_valid_close),
                )
            true_ranges.append(tr)
        # ALWAYS update the close-state machine regardless of high/low
        # validity — a valid close on a no-TR bar is still the correct
        # gap reference for the next TR-eligible bar.
        if _fin(c):
            prev_valid_close = c

    if len(true_ranges) < period:
        return _none_result()

    # Initial ATR = SMA of first `period` true ranges; then Wilder smoothing.
    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period

    # Anchor price for pct + stops: prefer current_price (live), else last valid close.
    price = current_price if _fin(current_price) else None
    if price is None:
        price = next((c for c in reversed(closes) if _fin(c)), None)
    if price is None or price <= 0:
        return {
            'atr_14': round(atr, 6), 'atr_pct': None,
            'stop_1x': None, 'stop_1_5x': None, 'stop_2x': None,
        }
    atr_pct = atr / price * 100

    return {
        'atr_14': round(atr, 6),
        'atr_pct': round(atr_pct, 2),
        # Price levels at 6dp (probe-2 D3) — see the Bollinger note.
        'stop_1x': round(price - atr, 6),
        'stop_1_5x': round(price - 1.5 * atr, 6),
        'stop_2x': round(price - 2.0 * atr, 6),
    }


def calc_rsi(
    closes: List[float],
    period: int = 14,
) -> Dict:
    """RSI(14) calculation with Wilder's smoothing.

    Returns: {rsi, avg_gain, avg_loss}
    """
    if period < 1:
        return {'rsi': None, 'avg_gain': None, 'avg_loss': None}
    closes = _sanitize_closes(closes)
    if len(closes) < period + 1:
        return {'rsi': None, 'avg_gain': None, 'avg_loss': None}

    # Calculate price changes (oldest-first)
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]

    # Initial averages (first `period` changes)
    gains = [max(c, 0) for c in changes[:period]]
    losses = [abs(min(c, 0)) for c in changes[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    # Smoothed averages (Wilder's method)
    for c in changes[period:]:
        avg_gain = (avg_gain * (period - 1) + max(c, 0)) / period
        avg_loss = (avg_loss * (period - 1) + abs(min(c, 0))) / period

    # Guard division by zero
    if avg_loss == 0:
        rsi = 100.0 if avg_gain > 0 else 50.0
    else:
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

    return {
        'rsi': round(rsi, 2),
        'avg_gain': round(avg_gain, 6),
        'avg_loss': round(avg_loss, 6),
    }


def calc_rsi_series(
    closes: List[float],
    period: int = 14,
) -> List[float]:
    """Full RSI history using Wilder's smoothed average.

    Returns one RSI value per close starting from index `period`.
    Output is oldest-first, aligned so rsi_series[-k] corresponds to closes[-k].
    Empty list if insufficient data (< period + 1 closes).

    Uses the SAME Wilder smoothing as calc_rsi -- the last element of the
    returned series will match calc_rsi(closes, period)['rsi'].
    """
    if period < 1:
        return []
    closes = _sanitize_closes(closes)
    if len(closes) < period + 1:
        return []

    # Calculate price changes (oldest-first)
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]

    # Initial averages from first `period` changes
    gains = [max(c, 0) for c in changes[:period]]
    losses = [abs(min(c, 0)) for c in changes[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    # First RSI value (at index `period` in closes)
    def _rsi_from_avgs(ag: float, al: float) -> float:
        if al == 0:
            return 100.0 if ag > 0 else 50.0
        rs = ag / al
        return 100 - (100 / (1 + rs))

    series = [round(_rsi_from_avgs(avg_gain, avg_loss), 2)]

    # Smoothed averages for remaining changes (Wilder's method)
    for c in changes[period:]:
        avg_gain = (avg_gain * (period - 1) + max(c, 0)) / period
        avg_loss = (avg_loss * (period - 1) + abs(min(c, 0))) / period
        series.append(round(_rsi_from_avgs(avg_gain, avg_loss), 2))

    return series


def detect_rsi_divergence(
    closes: List[float],
    rsi_values: List[float],
    lookback: int = 60,
    pivot_left: int = 2,
    pivot_right: int = 2,
    min_separation: int = 5,
    min_price_move_frac: float = 0.015,
    min_rsi_delta: float = 4.0,
) -> str:
    """Detect price-RSI divergence using a pivot-structure heuristic.

    Replaces the earlier half-window-min/max heuristic, which had:
    - ~54% trigger rate on random walks (measured in Phase 2 Monte Carlo) —
      effectively "high-sensitivity, low-specificity" and not fit to carry
      a "most powerful signal" label
    - Single-bar spike contamination (one noisy close could dictate a half
      window's extremum)
    - Fixed directional bias on conflicting windows

    This pivot-based version requires:
    1. A confirmed swing point: a price low/high with `pivot_left` bars
       strictly above/below on the left AND `pivot_right` bars on the right.
    2. Two pivots of the same type with at least `min_separation` bars
       between them.
    3. Minimum magnitude thresholds on BOTH the price and the RSI delta to
       suppress micro-wiggle false positives.
    4. Mutual exclusion: bullish and bearish conditions can both be
       searched but a conflict resolves to 'none'.

    Alignment contract: `rsi_values[-k]` MUST correspond to `closes[-k]`.
    `calc_rsi_series` satisfies this upstream. Any NaN in the lookback
    window is fail-closed — independent sanitizing would drift the
    positional anchor silently.

    Args:
        closes: Price series (oldest-first). Finite values required in lookback.
        rsi_values: RSI series tail-aligned with closes.
        lookback: Bars considered for pivot search (recent tail).
        pivot_left / pivot_right: Bars required strictly above (low) or
            below (high) the candidate on each side for confirmation.
        min_separation: Minimum bar gap between the two pivots compared.
        min_price_move_frac: Minimum fractional price move between the two
            pivots, expressed as a decimal fraction (e.g. 0.015 = 1.5%).
            Renamed from `_pct` per rules/units.md: `_pct` is reserved for
            raw-percent integer form (e.g. 35 for 35%), `_frac` /
            `_decimal` for fractional form.
        min_rsi_delta: Minimum RSI point delta in the opposing direction.

    Returns: 'bullish_divergence' | 'bearish_divergence' | 'none' | 'insufficient_data'
    """
    # Parameter validation: fail-closed on invalid knobs rather than
    # crashing inside pivot-detection with an IndexError.
    if pivot_left < 0 or pivot_right < 0 or min_separation < 1:
        return 'insufficient_data'
    if lookback < pivot_left + pivot_right + 3:
        return 'insufficient_data'
    if len(closes) < lookback or len(rsi_values) < lookback:
        return 'insufficient_data'

    price = closes[-lookback:]
    rsi = rsi_values[-lookback:]

    def _fin(v):
        return (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v))

    if not all(_fin(p) and _fin(r) for p, r in zip(price, rsi)):
        return 'insufficient_data'

    def _pivot_indices(arr: List[float], left: int, right: int, is_low: bool) -> List[int]:
        """Strict pivot detection: neighbors must be strictly ABOVE (for a
        low) or strictly BELOW (for a high). Equal-value neighbors
        disqualify — flat plateaus are not pivots."""
        out: List[int] = []
        n = len(arr)
        for i in range(left, n - right):
            v = arr[i]
            confirmed = True
            for j in range(i - left, i + right + 1):
                if j == i:
                    continue
                if is_low and arr[j] <= v:
                    confirmed = False
                    break
                if (not is_low) and arr[j] >= v:
                    confirmed = False
                    break
            if confirmed:
                out.append(i)
        return out

    def _last_two_with_gap(idxs: List[int], min_sep: int):
        # Iterate from newest toward oldest; pair the newest pivot with
        # the nearest older pivot that respects min_sep.
        for b in range(len(idxs) - 1, 0, -1):
            i2 = idxs[b]
            for a in range(b - 1, -1, -1):
                i1 = idxs[a]
                if i2 - i1 >= min_sep:
                    return i1, i2
        return None

    low_idxs = _pivot_indices(price, pivot_left, pivot_right, is_low=True)
    high_idxs = _pivot_indices(price, pivot_left, pivot_right, is_low=False)

    is_bullish = False
    pair = _last_two_with_gap(low_idxs, min_separation)
    if pair is not None:
        i1, i2 = pair
        price_drop_pct = (price[i1] - price[i2]) / max(abs(price[i1]), 1e-9)
        rsi_rise = rsi[i2] - rsi[i1]
        if (price[i2] < price[i1]
                and price_drop_pct >= min_price_move_frac
                and rsi_rise >= min_rsi_delta):
            is_bullish = True

    is_bearish = False
    pair = _last_two_with_gap(high_idxs, min_separation)
    if pair is not None:
        i1, i2 = pair
        price_rise_pct = (price[i2] - price[i1]) / max(abs(price[i1]), 1e-9)
        rsi_drop = rsi[i1] - rsi[i2]
        if (price[i2] > price[i1]
                and price_rise_pct >= min_price_move_frac
                and rsi_drop >= min_rsi_delta):
            is_bearish = True

    if is_bullish and is_bearish:
        return 'none'  # ambiguous — never prefer one side by ordering
    if is_bullish:
        return 'bullish_divergence'
    if is_bearish:
        return 'bearish_divergence'
    return 'none'


def _valid_volume(v) -> bool:
    """Volume validity: numeric (non-bool), finite, non-negative.

    An int too large for a float is invalid, not a crash: `math.isfinite`
    raises OverflowError on it, and a JSON integer can be any size."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v) and v >= 0
    except OverflowError:
        return False


def _valid_close(c) -> bool:
    """Close validity: numeric (non-bool), finite, POSITIVE (closes are
    prices — fourth cold round: a 0/negative corrupt bar flipped the
    price_volume_relationship classification; same contract as
    _sanitize_closes)."""
    return (isinstance(c, (int, float)) and not isinstance(c, bool)
            and math.isfinite(c) and c > 0)


def _empty_volume_result() -> Dict:
    return {
        'current_volume': None, 'volume_ma20': None,
        'volume_ratio_vs_ma20': None, 'volume_ratio_5d_20d': None,
        'obv_trend': 'insufficient_data',
        'price_volume_relationship': 'insufficient_data',
    }


def calc_volume(
    volumes: List[float],
    closes: List[float],
    *,
    latest_session_excluded: bool = False,
) -> Dict:
    """Volume analysis with paired-bar alignment.

    Keys: current_volume, volume_ma20, volume_ratio_vs_ma20,
    volume_ratio_5d_20d, obv_trend, price_volume_relationship.

    Input contract: volumes[i] and closes[i] describe the SAME bar.
    Mismatched lengths are fail-closed (no silent tail-align) because
    there is no timestamp to anchor the join. Within matched-length
    input, bars where EITHER volume or close is invalid are dropped as
    a pair so the OBV / price-volume relationship never compares
    misaligned dates.
    """
    # Length mismatch: no timestamps → cannot safely align.
    if len(volumes) != len(closes):
        return _empty_volume_result()

    # Probe-2 review round-15 F3: a NEWEST bar whose volume is missing
    # (Yahoo preserves unknown volume as None) must not silently promote
    # the PRIOR session's volume to "current" — the pair-filter below
    # compresses the tail, so volumes[-1] of the filtered list is a stale
    # bar wearing the current label (repro: [100]*25+[None] with the real
    # final volume 10000 → current_volume=100, ratio 1.0, 'neutral'
    # instead of 16.8x 'bullish_confirmation'). Current-labeled fields
    # fail closed; historical aggregates over valid bars remain.
    # Cold review 2026-08-29: the original predicate required a VALID
    # close, so the mirror case walked straight past it — a bar with a fine
    # volume and an unusable CLOSE is dropped by the same pair-filter, and
    # the prior session's volume wears the `current` label just the same
    # (repro: [100]*25+[9999] with closes ending None -> current_volume=100,
    # ratio 1.0, for a session that traded 9,999). Either leg unusable ->
    # the current-labelled fields fail closed.
    latest_bar_unusable = bool(
        volumes and closes
        and not (_valid_volume(volumes[-1]) and _valid_close(closes[-1]))
    )
    latest_volume_missing = bool(
        volumes and _valid_close(closes[-1]) and not _valid_volume(volumes[-1])
    )

    # Pair-filter: keep bars where BOTH sides are valid.
    pairs = [
        (float(v), float(c))
        for v, c in zip(volumes, closes)
        if _valid_volume(v) and _valid_close(c)
    ]
    n = len(pairs)
    if n < 2:
        return _empty_volume_result()

    volumes = [p[0] for p in pairs]
    closes = [p[1] for p in pairs]

    current_vol = volumes[-1]
    vol_ma20 = _sma(volumes, 20)
    vol_ratio_vs_ma20 = (
        round(current_vol / vol_ma20, 2)
        if vol_ma20 and vol_ma20 > 0 else None
    )
    # Without the label's baseline (below) the ratio stays the pre-PR
    # MA5/MA20: /etf-thesis requires a finite value (code review PR #19).
    vol_ma5 = _sma(volumes, 5)
    vol_ratio_5d_20d = (
        round(vol_ma5 / vol_ma20, 2)
        if vol_ma5 and vol_ma20 and vol_ma20 > 0 else None
    )

    # OBV (cumulative, starting from 0 on the oldest bar we have).
    obv = [0.0]
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            obv.append(obv[-1] + volumes[i])
        elif closes[i] < closes[i - 1]:
            obv.append(obv[-1] - volumes[i])
        else:
            obv.append(obv[-1])

    obv_trend = _obv_trend(obv)

    # Price-volume relationship over the last 5 sessions.
    # Requires a full 20-day prior window as baseline — the degraded
    # "use whatever prior you have" fallback produced misleading labels
    # when the baseline and current window sizes differed materially.
    price_volume_rel = 'insufficient_data'
    if n >= 25:  # 20 prior + 5 recent
        price_change = closes[-1] - closes[-6]
        vol_recent_avg = sum(volumes[-5:]) / 5
        prior = volumes[:-5]
        vol_prior_avg = _sma(prior, 20)
        if vol_prior_avg and vol_prior_avg > 0:
            # The published ratio is THIS ratio — the one the label
            # thresholds. It used to divide by a 20-day MA that included the
            # 5 days, so CRWD 2026-12-09 read 1.07 beside
            # `bullish_confirmation` (feedback 2026-12-10).
            vol_ratio_5d_20d = round(vol_recent_avg / vol_prior_avg, 2)
            vol_expanding = vol_recent_avg > vol_prior_avg * 1.1
            vol_contracting = vol_recent_avg < vol_prior_avg * 0.9
            # Under half of the average daily move the sign is noise: BKNG
            # -0.10% read `distribution`, and +0.10% would have read
            # `bullish_confirmation` (feedback 2026-12-22; 11 of 74 labels).
            daily = [abs(closes[i] - closes[i - 1]) for i in range(n - 20, n)]
            if abs(price_change) < 0.5 * sum(daily) / 20:
                price_volume_rel = 'neutral'
            elif price_change > 0 and vol_expanding:
                price_volume_rel = 'bullish_confirmation'
            elif price_change > 0 and vol_contracting:
                price_volume_rel = 'bearish_divergence'
            elif price_change < 0 and vol_expanding:
                price_volume_rel = 'distribution'
            elif price_change < 0 and vol_contracting:
                price_volume_rel = 'low_conviction_decline'
            else:
                price_volume_rel = 'neutral'

    if latest_bar_unusable or latest_session_excluded:
        # obv_trend / volume_ma20 are statements about known history and
        # stay; everything claiming to describe the CURRENT session fails
        # closed (producer-consumer rule #4: unknown ≠ last-known-good).
        # `latest_session_excluded` is the same hazard from the other
        # direction: the caller dropped an incomplete trailing bar, so the
        # newest bar left is the PRIOR session and must not wear the
        # `current` label either.
        return {
            'current_volume': None,
            'volume_ma20': (int(round(vol_ma20))
                            if vol_ma20 is not None else None),
            'volume_ratio_vs_ma20': None,
            'volume_ratio_5d_20d': None,
            'obv_trend': obv_trend,
            'price_volume_relationship': 'insufficient_data',
            'volume_note': (
                'latest_session_volume_missing' if latest_volume_missing
                else 'latest_session_bar_unusable' if latest_bar_unusable
                else 'latest_session_excluded_incomplete'
            ),
        }

    return {
        'current_volume': int(round(current_vol)),
        'volume_ma20': int(round(vol_ma20)) if vol_ma20 is not None else None,
        'volume_ratio_vs_ma20': vol_ratio_vs_ma20,
        'volume_ratio_5d_20d': vol_ratio_5d_20d,
        'obv_trend': obv_trend,
        'price_volume_relationship': price_volume_rel,
    }


def _obv_trend(obv: List[float]) -> str:
    """Classify OBV trend via MA5 vs MA20 with scale-normalized threshold.

    Ratio-to-MA20 thresholds fail when MA20 is near zero or negative
    (OBV is cumulative and can cross zero). Normalize the MA5-MA20
    delta by the MA5/MA20 scale, not a multiplicative ±2% band.
    """
    if len(obv) < 20:
        return 'insufficient_data'
    obv_ma5 = sum(obv[-5:]) / 5
    obv_ma20 = sum(obv[-20:]) / 20
    scale = max(abs(obv_ma5), abs(obv_ma20), 1.0)
    delta = (obv_ma5 - obv_ma20) / scale
    if delta > 0.02:
        return 'rising'
    if delta < -0.02:
        return 'falling'
    return 'flat'


# Backwards-compat alias: prior _sanitize_volumes was documented.
# Keep a thin wrapper for any external caller that might exist.
def _sanitize_volumes(volumes: List) -> List[float]:
    """Deprecated: used only by tests that predate pair-filtering.
    Prefer calc_volume itself for any alignment-sensitive computation.
    """
    return [float(v) for v in volumes if _valid_volume(v)]


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def _parse_args():
    """Parse CLI arguments for technical indicator calculations."""
    import argparse
    parser = argparse.ArgumentParser(
        description="Calculate technical indicators (MACD/Bollinger/ATR/RSI/RSI-divergence) from price data JSON."
    )
    parser.add_argument(
        "--price-json", required=True,
        help="Path to price data JSON file (structure: {snapshot, historical: {daily: [...], weekly: [...]}})"
    )
    parser.add_argument(
        "--current-price", type=float, default=None,
        help="Override current price (defaults to snapshot.price)"
    )
    parser.add_argument(
        "--output", default=None,
        help="Output file path (atomic write via temp+rename). Default: stdout"
    )
    return parser.parse_args()



def _parse_bar_date(raw: str):
    """`datetime.date` from a bar's `time`, else None.

    A bare `2026-08-14` and a full ISO timestamp (`2026-08-14T00:00:00Z`,
    `2026-08-14 00:00:00`) are both legitimate provider forms; junk with a
    date-shaped prefix (`2026-08-14JUNK`) is not. Slicing `[:10]` accepted
    the junk; requiring exactly 10 characters rejected the timestamps.
    Parse the WHOLE string (cold review 2026-08-29).
    """
    import datetime as _dt
    s = raw.strip()
    try:
        return _dt.date.fromisoformat(s)
    except ValueError:
        pass
    try:
        norm = s[:-1] + '+00:00' if s.endswith('Z') else s
        return _dt.datetime.fromisoformat(norm).date()
    except ValueError:  # fail-open-ok: an unparseable bar date is reported as unknown_excluded and the bar is DROPPED — the caller never assumes a value from it
        return None


def _tail_volume_provisional(daily: List, snapshot: Any) -> Optional[bool]:
    """Whether a post-close tail bar's volume is still the live-quote figure.

    The provider rounds every FINISHED daily bar's volume to a multiple of
    100; the current-day bar is built from the live quote and is not. A
    snapshot stamped at the close passes the timestamp rule while that bar's
    volume is still being revised (feedback 2026-12-10 TXG / CRWD). Measured
    2026-12-11 on 75 stored price files: 8,942/8,942 non-tail bars round;
    19 non-round tails, every one equal to snapshot.volume, revised
    +1.38..+23.22% when re-observed (n=4); 31 round tails moved 0..+1.21%.

    The contrast is the evidence, so it needs history to contrast against:
    None unless >= 20 prior bars carry a volume and ALL of them are round
    (a provider that does not round gives no signal). This is NOT the
    rejected volume-SIZE heuristic: it reads the figure's provenance, not
    whether the session was quiet.

    True also needs the measured evidence of provenance: the non-round tail
    EQUALS snapshot.volume. A non-round tail without that match, or any
    volume the volume block would reject (_valid_volume), is None. False
    (finished) is a round tail that is NOT the live-quote figure; a round
    tail equal to snapshot.volume can be either, so it is None too.
    """
    def _vol(b):
        v = b.get('volume') if isinstance(b, dict) else None
        return v if _valid_volume(v) else None

    if not daily:
        return None
    tail = _vol(daily[-1])
    prior = [v for v in (_vol(b) for b in daily[:-1]) if v is not None]
    if tail is None or len(prior) < 20 or any(v % 100 for v in prior):
        return None
    live = _vol(snapshot) == tail
    if not tail % 100:
        # Round = the provider's finished figure, unless it is also the live
        # quote's figure: then it can be either.
        return None if live else False
    return True if live else None


def classify_daily_tail(daily: List[Dict], snapshot: Any) -> Dict:
    """Decide whether the newest daily bar is a COMPLETED session.

    Named failure mode: a fetch that runs while the market is open gets a
    mid-session stub as `daily[-1]`, and every block here computed on it.
    `reports/INTC/20260813` was fetched at 10:50 ET and published
    `volume_ratio_vs_ma20: 0.27` — it is 0.96 without the stub — while
    `atr_14` came out 3.7% low, tightening every ATR stop.

    The anchor is `snapshot.time`, which is DATA, so this stays
    deterministic (tests/test_determinism.py forbids reading the clock).
    A bar whose date is later than the last session that had closed at
    the snapshot instant cannot be complete.

    Deliberately NOT a volume heuristic. Over the 42 stored price
    artifacts, "tail date == snapshot date AND volume < 0.5 * MA20" fires
    3 times and 2 are false — BE 2026-08-11 at 0.491 is a genuinely quiet
    session, MRAAY 2026-08-05 at 0.12 is genuinely thin OTC trading. The
    timestamp predicate fires twice, both real.

    Deliberately NO clock-skew grace either. MRAAY's snapshot is stamped
    19:59:37Z — 23 seconds before the close — and its bar carried 95,973
    shares against a ~740k MA20; excluding it moves the ratio 0.13 -> 1.02.
    A 60-second grace would have passed that through.

    Anything that cannot be PROVEN complete is excluded: losing one
    session is cheap, keeping a stub was not.

    Returns the `input_completeness` block; `daily_tail_status` is one of
    `complete_used` / `partial_excluded` / `unknown_excluded`.
    """
    import datetime as _dt

    block: Dict[str, Any] = {
        'daily_tail_status': 'unknown_excluded',
        'snapshot_time': None,
        'tail_bar_time': None,
        'session_close_et': None,
        'reason': None,
        'indicator_history_through': None,
        # Whether the SERIES is current, which `daily_tail_status` does not
        # answer — that only says the newest bar had closed. A provider can
        # be a session behind: SPCX 2026-08-11 (post-close snapshot) had a
        # 2026-08-10 tail, so every block described the PRIOR session while
        # reading `complete_used`. 7 of 42 stored artifacts are behind.
        'last_closed_session': None,
        'sessions_behind_last_close': None,
        # Which price the current-relative fields (Bollinger position,
        # the ATR stops) are anchored to. Absent `snapshot.price`, calc_*
        # falls back to `closes[-1]` — after a partial bar is trimmed that
        # is the PRIOR close, so a fully-populated stop can be a session
        # stale with nothing saying so.
        'current_price_source': None,
        'last_complete_session_volume': None,
        'last_complete_session_volume_ratio_vs_ma20': None,
        # Is the USED tail bar's volume the provider's final figure? See
        # _tail_volume_provisional. None = not applicable / cannot tell.
        'tail_volume_provisional': None,
    }

    tail_raw = daily[-1].get('time') if (daily and isinstance(daily[-1], dict)) else None
    if isinstance(tail_raw, str) and tail_raw:
        # The FULL string must be a date. Taking `[:10]` accepted
        # `2026-08-14JUNK` as a clean 2026-08-14 and blessed a malformed
        # provider row `complete_used` (cold review 2026-08-28).
        block['tail_bar_time'] = tail_raw.strip()

    snap_raw = snapshot.get('time') if isinstance(snapshot, dict) else None
    if isinstance(snap_raw, str) and snap_raw:
        block['snapshot_time'] = snap_raw

    if not isinstance(snap_raw, str) or not snap_raw:
        block['reason'] = 'snapshot_time_absent'
        return block
    if not block['tail_bar_time']:
        block['reason'] = 'tail_bar_time_absent'
        return block

    try:
        norm = snap_raw.strip()
        if norm.endswith('Z'):
            norm = norm[:-1] + '+00:00'
        snap_dt = _dt.datetime.fromisoformat(norm)
    except (TypeError, ValueError):
        block['reason'] = 'snapshot_time_unparseable'
        return block
    if snap_dt.tzinfo is None:
        # A naive stamp would be read in the HOST timezone and could
        # mis-anchor the session on a non-ET machine — the same trap
        # `delta.calendar.last_closed_trading_day` refuses loudly.
        block['reason'] = 'snapshot_time_not_timezone_aware'
        return block

    tail_date = _parse_bar_date(block['tail_bar_time'])
    if tail_date is None:
        block['reason'] = 'tail_bar_time_unparseable'
        return block

    from scripts.delta.calendar import (
        session_close_et, last_closed_trading_day, is_trading_day,
    )
    # Determinable from the snapshot alone, so record it even when the tail
    # itself is unusable — withholding a known fact is its own defect.
    block['last_closed_session'] = last_closed_trading_day(snap_dt).isoformat()
    try:
        close_dt = session_close_et(tail_date)
    except ValueError:
        # The bar is dated on a weekend or a market holiday: there is no
        # scheduled close to compare against, and calling it complete
        # would bless a bar we cannot account for.
        block['reason'] = 'tail_bar_not_on_a_trading_day'
        return block

    block['session_close_et'] = close_dt.isoformat()
    if snap_dt < close_dt:
        block['daily_tail_status'] = 'partial_excluded'
        block['reason'] = 'snapshot_precedes_session_close'
        return block

    block['daily_tail_status'] = 'complete_used'
    block['reason'] = 'snapshot_at_or_after_session_close'
    # The snapshot is evidence about the tail only while it still quotes the
    # tail's session: no later trading day may have begun by snap time
    # (a weekend snapshot still quotes Friday; a Monday one does not).
    snap_et_date = snap_dt.astimezone(close_dt.tzinfo).date()
    same_session = not any(
        is_trading_day(tail_date + _dt.timedelta(days=k))
        for k in range(1, (snap_et_date - tail_date).days + 1)
    )
    block['tail_volume_provisional'] = _tail_volume_provisional(
        daily, snapshot if same_session else None)
    # The PARSED date, not the raw field: a provider timestamp
    # (`2026-08-14T00:00:00Z`) left here unnormalized is unparseable to the
    # staleness count below, which then reports null for a known value.
    block['indicator_history_through'] = tail_date.isoformat()
    return block


def _main():
    """CLI main: read price JSON, compute all indicators, output combined JSON."""
    import json
    import sys

    args = _parse_args()

    # --- Read input ---
    from scripts.cli_utils import read_json, write_output
    data = read_json(args.price_json, "--price-json", "indicators")

    # --- Extract arrays from price data ---
    try:
        daily = data["historical"]["daily"]
    except (KeyError, TypeError) as exc:
        print(f"indicators: missing historical.daily in {args.price_json}: {exc}", file=sys.stderr)
        sys.exit(1)

    if not daily:
        print(f"indicators: historical.daily is empty in {args.price_json}", file=sys.stderr)
        sys.exit(1)

    # A mid-session fetch leaves a stub as daily[-1]. Classify it BEFORE
    # any series is built, and drop it from ALL of them — ATR, Bollinger,
    # MACD, RSI and volume every one consumed it. `snapshot.price` still
    # supplies the live price for the current-price-relative fields, which
    # calc_bollinger / calc_atr already accept separately.
    completeness = classify_daily_tail(daily, data.get("snapshot"))
    tail_excluded = completeness["daily_tail_status"] != "complete_used"
    if tail_excluded:
        daily = daily[:-1]
        if daily:
            last = daily[-1]
            _t = last.get("time") if isinstance(last, dict) else None
            _d = _parse_bar_date(_t) if isinstance(_t, str) else None
            completeness["indicator_history_through"] = (
                _d.isoformat() if _d is not None else None
            )

    # How far the SERIES trails the last session that had closed at the
    # snapshot instant. `daily_tail_status` only says whether the newest bar
    # had closed; a provider can be a whole session behind and still satisfy
    # that (SPCX 2026-08-11 published a 2026-08-10 bar's volume as current).
    # Measured on the used tail, so trimming a stub does not read as
    # staleness. None where it cannot be determined — never 0.
    _used_tail = completeness.get("indicator_history_through")
    _last_closed = completeness.get("last_closed_session")
    if _used_tail and _last_closed:
        import datetime as _dt2
        from scripts.delta.calendar import trading_days_between
        try:
            completeness["sessions_behind_last_close"] = trading_days_between(
                _dt2.date.fromisoformat(_used_tail),
                _dt2.date.fromisoformat(_last_closed),
            )
        except ValueError:
            pass

    if not daily:
        print(
            f"indicators: historical.daily has no COMPLETED session in "
            f"{args.price_json} (tail {completeness['tail_bar_time']} "
            f"excluded: {completeness['reason']})",
            file=sys.stderr,
        )
        sys.exit(1)

    # Interior gaps in the window the indicators ACTUALLY use. Every other
    # completeness field reads an END of the series — `daily_tail_status`
    # classifies the newest bar, `sessions_behind_last_close` measures that
    # same edge against the calendar — so a session missing from the MIDDLE
    # passed all of them (feedback 2026-08-31 monitor ①: Yahoo served
    # `close: null` for 2026-08-28 and yahoo_finance.py drops such a row
    # whole; `daily_count` was merely one lower and the status PASSED). The
    # measured cost was NOT cosmetic: NOW's `volume_ratio_5d_20d` read 0.821
    # `bearish_divergence` where the restored bar gives 1.064 `neutral`, and
    # every MA was computed over a window short one session.
    #
    # DIAGNOSTIC ONLY — no number moves and nothing fails closed. Computed
    # AFTER the partial-tail trim so it describes the series that was used,
    # not the file that was read. A market closure the static holiday table
    # does not know (an unscheduled closure) reads as a gap here; that is the
    # same table `sessions_behind_last_close` already trusts, and a false
    # warning is the safe direction for a field that changes nothing.
    #
    # Bounded to the table's COVERED years (`holiday_calendar_covers`).
    # OUTSIDE them every weekday holiday reads as an open session, so the
    # scan invents gaps rather than finding them — measured on the stored MU
    # golden, whose window reaches back into 2025, it named Thanksgiving and
    # Christmas as dropped bars. Where we cannot tell a closure from a drop,
    # we must not claim one.
    completeness["missing_interior_sessions"] = []
    try:
        import datetime as _dt
        from scripts.delta.calendar import holiday_calendar_covers as _covers
        from scripts.delta.calendar import is_trading_day as _is_td
        # `isinstance(b, dict)` FIRST: a non-dict bar reaching `b.get` raised
        # AttributeError, which the except below does not catch — so a line
        # that changes no number took the whole run down, out of a comment
        # promising it could not (cold review). The producer downstream still
        # refuses such input; the diagnostic must not pre-empt it.
        _dates = [d for d in (_parse_bar_date(b.get("time")) for b in daily
                              if isinstance(b, dict)
                              and isinstance(b.get("time"), str))
                  if d is not None]
        if len(_dates) >= 2:
            _have = set(_dates)
            _cur, _end = min(_dates), max(_dates)
            _gaps = []
            while _cur < _end:
                _cur += _dt.timedelta(days=1)
                if (_cur < _end and _cur not in _have and _covers(_cur)
                        and _is_td(_cur)):
                    _gaps.append(_cur.isoformat())
            completeness["missing_interior_sessions"] = _gaps
    except (ImportError, TypeError, ValueError):
        # A diagnostic must never be able to take the run down with it.
        pass

    try:
        # Prefer split/dividend-adjusted close; fall back to raw close for
        # bars emitted by legacy producers that don't carry adjclose.
        # `adj if adj is not None else close` (not `adj or close`) so a
        # legitimate adjclose=0 bar doesn't silently fall through to raw.
        # Probe 1A: highs/lows must live on the SAME (adjusted) basis as the
        # closes, or ATR true-range explodes at any basis break inside the
        # window. Per-bar scaling by adjclose/close; uncomputable factor →
        # raw passthrough (see adjust_high_low). Close selection via the
        # shared merge (finite-positive preferred) so a corrupt 0/negative
        # column can't poison the series or re-mix bases.
        raw_closes = [bar["close"] for bar in daily]
        adj_closes = [bar.get("adjclose") for bar in daily]
        closes = merge_adjusted_closes(raw_closes, adj_closes)
        highs, lows = adjust_high_low(
            [bar["high"] for bar in daily],
            [bar["low"] for bar in daily],
            raw_closes,
            adj_closes,
        )
        # Missing volume → None, not 0. `0` pollutes MA20/MA5/OBV as if it
        # were a real zero-volume day. None is dropped by calc_volume's
        # pair-filter, preserving the "MA20 of last 20 valid paired bars"
        # contract.
        volumes = [bar.get("volume") for bar in daily]
    except KeyError as exc:
        print(f"indicators: malformed daily bar in {args.price_json}: missing key {exc}", file=sys.stderr)
        sys.exit(1)

    # --- Determine current price ---
    current_price = args.current_price
    if current_price is None:
        snapshot = data.get("snapshot")
        if snapshot and isinstance(snapshot.get("price"), (int, float)):
            current_price = snapshot["price"]

    # Must match what calc_bollinger / calc_atr ACCEPT, not merely "is a
    # number": both require finite-positive and fall back to the last close
    # otherwise, so a 0.0 / negative / NaN price was being named as an
    # anchor the maths had rejected (cold review 2026-08-29).
    if args.current_price is not None and _fin_pos(current_price):
        completeness["current_price_source"] = "cli_override"
    elif _fin_pos(current_price):
        completeness["current_price_source"] = "snapshot"
    else:
        completeness["current_price_source"] = "last_close"

    # --- Bool rejection for numeric params ---
    if isinstance(current_price, bool):
        print("indicators: --current-price must be numeric, not bool", file=sys.stderr)
        sys.exit(1)

    # --- Compute all indicators ---
    result = {}
    result["macd"] = calc_macd(closes)
    result["bollinger"] = calc_bollinger(closes, current_price=current_price)
    result["atr"] = calc_atr(highs, lows, closes, current_price=current_price)
    result["rsi"] = calc_rsi(closes)

    # RSI divergence: pass the SAME sanitized close series that calc_rsi_series
    # used, so rsi_series[-k] corresponds to closes_clean[-k] (the positional
    # contract detect_rsi_divergence now enforces).
    closes_clean = _sanitize_closes(closes)
    rsi_series = calc_rsi_series(closes_clean)
    result["rsi_divergence"] = detect_rsi_divergence(closes_clean, rsi_series)

    # Volume indicators (pair-alignment contract enforced inside)
    result["volume"] = calc_volume(
        volumes, closes, latest_session_excluded=tail_excluded,
    )

    # Surface what the completed-session volume actually was. The
    # current-labelled fields are nulled above (a prior session must never
    # wear the `current` label — the same rule the latest_volume_missing
    # branch already enforces), but the agent still needs the usable
    # number, under a name that says which session it describes.
    # Only when the newest REMAINING bar is itself usable on both legs.
    # calc_volume's pair-filter drops a bar whose close is unusable even
    # when its volume is fine, so an unguarded second call could hand back
    # an OLDER bar's volume under this session's label — the same
    # prior-session promotion `latest_volume_missing` exists to prevent.
    if tail_excluded and volumes and closes and _valid_volume(volumes[-1]) \
            and _valid_close(closes[-1]):
        _complete = calc_volume(volumes, closes)
        completeness["last_complete_session_volume"] = (
            _complete.get("current_volume")
        )
        completeness["last_complete_session_volume_ratio_vs_ma20"] = (
            _complete.get("volume_ratio_vs_ma20")
        )
    result["input_completeness"] = completeness

    # --- Output ---
    write_output(result, args.output)


if __name__ == "__main__":
    _main()
