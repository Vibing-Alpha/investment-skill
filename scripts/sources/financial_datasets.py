"""Financial Datasets API adapter.

Provides fetch functions for all Financial Datasets API endpoints used by
comprehensive_fetch.py. Each function delegates HTTP via
``sources.common.make_request``.

Constants are imported from ``scripts.constants``.
"""

import json
import os
import ssl
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Tuple

from scripts.constants import BASE_URL, YAHOO_BASE_URL
from .common import (
    FINNHUB_POLICY,
    HttpPolicy,
    is_bool_like, is_us_country, make_request, safe_urlopen,
    sanitize_dict_numerics,
    safe_num, coerce_known_numeric_fields, emit_with_numeric_coerce,
    normalize_currency, HttpStatusError, derive_surprise_percents,
)
from scripts.sources.adapter_result import (
    AdapterResult,
    AdapterError,
    ErrorCode,
    adapter_error_from_exception,
)
from scripts.sources.api_shapes import (
    validate_api_shape,
    FD_PRICE_SHAPE,
    FD_METRICS_SHAPE,
    FD_FINANCIALS_SHAPE,
    FD_COMPANY_SHAPE,
    FD_NEWS_SHAPE,
    FD_SEGMENTED_SHAPE,
    FD_INSIDER_SHAPE,
    FD_ANALYST_SHAPE,
    FD_EARNINGS_SHAPE,
    FD_INST_SHAPE,
    FD_RATES_SNAPSHOT_SHAPE,
    FD_RATES_HIST_SHAPE,
)


# ---------------------------------------------------------------------------
# Internal HTTP helper
# ---------------------------------------------------------------------------

def _make_request(url: str) -> Dict:
    """Delegate to sources.common.make_request."""
    return make_request(url)


# FDS list endpoints page at 10 rows: `limit` is "the total across all pages,
# not a page size", and the next page is linked by `next_page_url`, "present
# only when more results remain" (docs.financialdatasets.ai/api/insider-
# trades.md, /api/financials/income-statements.md). Reading page one only
# returned exactly 10 insider trades on every run since 2026-08-04 (limit=50)
# and 10 statement quarters (limit=16), all PASSED (feedback 2026-12-10 TXG /
# PANW / S).
_FD_PAGE_SIZE = 10

def _iso_dates(values) -> list:
    """The values that are real ISO calendar dates (YYYY-MM-DD), so a
    coverage bound is never "unknown" or 2026-02-30."""
    import datetime as _dt
    out = []
    for v in values:
        if isinstance(v, str) and len(v) == 10:
            try:
                ok = _dt.date.fromisoformat(v).isoformat() == v
            except ValueError:
                continue
            if ok:
                out.append(v)
    return out


# Quarterly statement rows requested per family (see fetch_financial_statements
# for why 16). Public so fetch.py can record the request beside the counts.
FD_STATEMENT_LIMIT = 16


def _row_content_key(row) -> str:
    return "row:" + json.dumps(row, sort_keys=True, default=str)


def _statement_row_key(row) -> str:
    """A statement row is one report_period (the request is quarterly-only,
    and `period` spelling — `QUARTERLY` / `quarterly` — is the same quarter
    to every consumer): a continuation that
    re-sends a held quarter with OTHER numbers is that quarter again, and
    taking it would put two versions of one quarter in front of consumers
    that take the first (EPS check) or count both (growth detection), while
    extract_fcf strips a null-FCF version before DL4 sees the duplicate
    (pr17-gate3). Serialized, so a drifted list value cannot make it
    unhashable; prefixed, so a non-dict row never shares a key with it."""
    if isinstance(row, dict):
        return "quarter:" + json.dumps(row.get("report_period"),
                                       sort_keys=True, default=str)
    return _row_content_key(row)


def _fd_get_paged(url: str, list_key: str, limit: int, row_key=_row_content_key):
    """GET `url` and follow `next_page_url` until `limit` rows or no link.

    Returns `(response, truncated, page_error)`:
    - `response` is the FIRST page's object with `list_key` replaced by every
      row collected (cut to `limit`). A first page that is not a dict, or
      whose `list_key` is missing / not a list, comes back untouched for the
      caller's shape check. An exception on the first page propagates.
    - A continuation that repeats a row an EARLIER page held (by `row_key`:
      whole-row content by default, the quarter for statements) is not
      taken at all and paging stops there: a cursor serving a page
      again or overlapping pages would otherwise fill `limit` with copies.
      Nothing is dropped from a page that is taken — duplicates inside one
      page are the provider's own, left for the consumer's checks (DL4
      refuses a repeated quarter).
    - `truncated` is None, "confirmed" (fewer than `limit` rows AND a link
      remained when paging stopped — page error, off-host or repeated link,
      an overlapping or empty page, page cap) or "possible" (fewer than
      `limit` rows, no link, and every page a full 10 rows: the shape of a
      provider cap that sends no link, which the docs say cannot happen but
      which no live call here has verified).
    - `page_error` is the exception that stopped paging after page one.
    """
    response = _make_request(url)
    if not isinstance(response, dict) or not isinstance(response.get(list_key), list):
        return response, None, None
    rows = list(response[list_key])
    held = {row_key(r) for r in rows}
    visited = {url}
    next_url = response.get("next_page_url")
    page_error = None
    pages = 1
    all_full = len(rows) == _FD_PAGE_SIZE
    max_pages = -(-limit // _FD_PAGE_SIZE) + 1
    while next_url and len(rows) < limit:
        if (not isinstance(next_url, str)
                or not next_url.startswith(BASE_URL + "/")
                or next_url in visited
                or pages >= max_pages):
            break
        visited.add(next_url)
        try:
            page = _make_request(next_url)
        except Exception as e:
            page_error = e
            break
        chunk = page.get(list_key) if isinstance(page, dict) else None
        if not isinstance(chunk, list) or not chunk:
            break
        keys = [row_key(r) for r in chunk]
        if any(k in held for k in keys):
            break
        held.update(keys)
        all_full = all_full and len(chunk) == _FD_PAGE_SIZE
        rows.extend(chunk)
        pages += 1
        next_url = page.get("next_page_url")
    truncated = None
    if len(rows) < limit:
        if next_url:
            truncated = "confirmed"
        elif rows and all_full:
            truncated = "possible"
    return {**response, list_key: rows[:limit]}, truncated, page_error


# ---------------------------------------------------------------------------
# Numeric finite/bool guard (module-level, used across emit sites)
# ---------------------------------------------------------------------------
# ISS-075/085 (Loop3/6): coerce non-finite (NaN/Inf), bool, non-numeric
# upstream values to None before they land in PASSED envelope.data.
# Used by price (price/market_cap/week_52_*/volume/day_*),
# company (market_cap), analyst (EPS/revenue), earnings, institutional
# (shares/price/market_value).

# ISS-220 SF-D (Loop33 cycle 1): _safe_num promoted to common.safe_num.
# Imported at module top.


# ISS-158 (Loop18 cycle 1 fresh-session-5): known numeric fields per
# response category. _sanitize_dict_numerics is generic and leaves
# strings unchanged; pre-fix `metrics["market_cap"] = "bad"` from
# upstream drift slipped through PASSED. This per-category allowlist
# lets fetch_metrics_data and fetch_analyst_estimates coerce non-
# numeric values at known numeric fields to None before emit.
_METRICS_NUMERIC_FIELDS = frozenset({
    "price_to_earnings_ratio", "price_to_book_ratio",
    "price_to_sales_ratio", "enterprise_value_to_ebitda_ratio",
    "enterprise_value_to_revenue_ratio", "enterprise_value",
    "market_cap", "free_cash_flow", "free_cash_flow_per_share",
    "free_cash_flow_yield", "earnings_per_share", "book_value_per_share",
    "current_ratio", "quick_ratio", "debt_to_equity", "gross_margin",
    "operating_margin", "net_margin", "return_on_equity",
    "return_on_assets", "revenue_growth", "earnings_growth",
    "peg_ratio", "payout_ratio",
    # forty-fifth round: the fundamental scorer's calibration explicitly
    # consumes these two, but they were absent from this coercion set — a
    # string-drifted "not-a-number" ROIC sailed into the scorer's context.
    "return_on_invested_capital", "asset_turnover",
    # interest_coverage is scorer-consumed too and was likewise uncovered.
    "interest_coverage",
})

_ANALYST_NUMERIC_FIELDS = frozenset({
    "earnings_per_share", "revenue", "ebitda", "ebit",
    "operating_income", "net_income", "free_cash_flow",
    "earnings_per_share_high", "earnings_per_share_low",
    "earnings_per_share_mean", "earnings_per_share_median",
    "revenue_high", "revenue_low", "revenue_mean", "revenue_median",
})

# ISS-163 (Loop19 cycle 1 fresh-session-6): institutional holding rows
# carry numeric fields (shares / market_value / price) that the existing
# `_sanitize_dict_numerics` only protects against NaN/Inf/bool. Pre-fix
# a drifted upstream `"shares": "not-a-number"` survived as a string in
# the PASSED envelope.
_INSTITUTIONAL_NUMERIC_FIELDS = frozenset({
    # `/institutional-holdings` column names (2026-07-26 migration) PLUS the
    # retired endpoint's spellings, which are re-emitted as aliases for the
    # LLM consumer. The aliases are copied from the raw row before the emit
    # boundary, so leaving them out of this set let provider string drift
    # ("huge" / "oops") survive in exactly the fields the events prompt reads
    # while their sanitized twins read null.
    "shares", "value_usd", "reported_price",
    "market_value", "price",
})

# 13F `title_of_class` substrings that mark a NON-equity line. `putCall` is
# blank on these, so without the label they would be indistinguishable from
# common stock.
_NON_EQUITY_CLASS_MARKERS = (
    "NOTE", "DBCV", "CONV", "PFD", "PREF", "WT", "WARRANT", "UNIT", "RIGHT",
)

# ISS-184 (Loop25 cycle 1 fresh-session-12): insider trades carry
# numeric fields that _sanitize_dict_numerics doesn't coerce strings on.
# `transaction_shares: "bad"` and `transaction_price: "bad"` slipped
# through PASSED pre-fix.
_INSIDER_NUMERIC_FIELDS = frozenset({
    "transaction_shares", "transaction_price", "transaction_price_per_share",
    "transaction_value",
    "shares_owned_before_transaction", "shares_owned_after_transaction",
})

# ISS-185 (Loop25 cycle 1 fresh-session-12): segmented revenue rows
# have a `revenue` field per segment; non-numeric drift slipped through.
_SEGMENTED_NUMERIC_FIELDS = frozenset({
    "revenue", "amount", "value",
})

# Codex review 2026-06: only these `income_statement.revenue.<dim>` breakdowns
# are emitted into the `segmented_revenues` artifact — they are the axes the
# score-fundamental agent consumes (product / geography / business segment).
# An unknown dimension (e.g. a "total" rollup) is dropped so it cannot make
# the adapter return a hollow PASSED with no consumable revenue mix (which
# would suppress fetch.py's filing-notes fallback).
_SEGMENTED_REVENUE_DIMENSIONS = frozenset({"product", "geography", "segment"})

# ISS-166 (Loop20 cycle 1 fresh-session-7): earnings snapshot returns
# actual/estimate/surprise numerics. Pre-fix _sanitize_dict_numerics
# left strings unchanged; `{"earnings": {"actual_eps": "not-a-number"}}`
# slipped through PASSED.
_EARNINGS_NUMERIC_FIELDS = frozenset({
    "actual_eps", "estimated_eps", "surprise_eps", "surprise_pct",
    "surprise_eps_pct", "surprise_revenue_pct",
    "actual_revenue", "estimated_revenue", "surprise_revenue",
    "eps_actual", "eps_estimated", "eps_surprise",
    "revenue_actual", "revenue_estimated", "revenue_surprise",
})

# ISS-168 (Loop21 cycle 1 fresh-session-8): financial statement rows
# (income / balance / cash flow) carry many numeric fields beyond the
# 2 explicitly listed in FD_FINANCIALS_SHAPE. Pre-fix `total_assets:
# "bad"` and `net_cash_flow_from_operations: "bad"` slipped through
# PASSED. Per-row coercion at emit boundary.
_FINANCIALS_NUMERIC_FIELDS = frozenset({
    # income statement
    "revenue", "cost_of_revenue", "gross_profit",
    "operating_expense", "selling_general_and_administrative_expenses",
    "research_and_development", "operating_income", "interest_expense",
    "ebit", "ebitda", "income_tax_expense", "net_income",
    # net_income_common_stock / consolidated_income are emitted by BOTH the
    # FDS income path and the FMP fallback converter; without them here a
    # drifted string in either slot would survive while sibling `net_income`
    # (same source) coerces — an internal inconsistency the
    # currency_consistency repair reads. (codex 2026-05-29)
    "net_income_common_stock", "consolidated_income",
    "earnings_per_share", "earnings_per_share_diluted",
    "weighted_average_shares", "weighted_average_shares_diluted",
    # balance sheet
    "total_assets", "current_assets", "cash_and_equivalents",
    "inventory", "current_investments", "trade_and_non_trade_receivables",
    "non_current_assets", "property_plant_and_equipment", "goodwill_and_intangible_assets",
    "investments", "non_current_investments", "outstanding_shares",
    "tax_assets", "total_liabilities", "current_liabilities",
    "current_debt", "trade_and_non_trade_payables", "deferred_revenue",
    "deposit_liabilities", "non_current_liabilities", "non_current_debt",
    "tax_liabilities", "shareholders_equity", "retained_earnings",
    "accumulated_other_comprehensive_income", "total_debt",
    # cash flow statement
    "net_cash_flow_from_operations", "depreciation_and_amortization",
    "share_based_compensation", "net_cash_flow_from_investing",
    "capital_expenditure", "business_acquisitions_and_disposals",
    "investment_acquisitions_and_disposals",
    "net_cash_flow_from_financing", "issuance_or_repayment_of_debt_securities",
    "issuance_or_purchase_of_equity_shares", "dividends_and_other_cash_distributions",
    "change_in_cash_and_equivalents", "effect_of_exchange_rate_changes",
})


def _normalize_financials_row_currencies(financials_data: dict) -> dict:
    """Copy-on-write: normalize per-row currency in income/balance/cashflow lists.

    DL3a §2 invariant 3 — producer-emit-boundary currency normalization
    (impl-loop2 F2 fix for ISS-019 defense-in-depth). Pre-fix, the FD
    adapter emitted per-row currency raw; only fetch.py's downstream
    `_reconcile_financials_currency` normalized before save_json. Any
    direct consumer of `fetch_financial_statements` (e.g. test harness,
    snapshot replay, new module bypassing fetch.py) received unnormalized
    currency. This helper closes the producer contract.

    Returns a new dict; original is not mutated. Rows are copied with
    `currency` replaced by `normalize_currency(row.get("currency"))`
    (which collapses lowercase / padded / unsupported ISO to None).

    fetch.py:1401 `_reconcile_financials_currency` becomes belt-and-
    suspenders for the normalization step (no-op for already-normalized
    values) and remains load-bearing for the cross-row consistency
    check (raises on disagreement).
    """
    if not isinstance(financials_data, dict):
        return financials_data
    out = dict(financials_data)
    for key in ("income_statements", "balance_sheets", "cash_flows"):
        rows = out.get(key)
        if isinstance(rows, list):
            out[key] = [
                {**row, "currency": normalize_currency(row.get("currency"))}
                if isinstance(row, dict) else row
                for row in rows
            ]
    return out


# ISS-220 SF-D (Loop33 cycle 1): _coerce_known_numeric_fields and
# _emit_with_numeric_coerce promoted to common.coerce_known_numeric_fields
# and common.emit_with_numeric_coerce respectively. Imported at module top.
# ADR (adr/detect.py) is the 8th P3 emit-boundary site that motivated the
# promotion (was passing string numerics through PASSED data via
# sanitize_dict_numerics-only).


# ---------------------------------------------------------------------------
# Price data
# ---------------------------------------------------------------------------

def fetch_price_data(
    ticker: str,
    prefetched_chart: Dict = None,
) -> AdapterResult:
    """Fetch price snapshot from Yahoo Finance v8 chart API.

    Args:
        prefetched_chart: Optional pre-fetched chart result dict (e.g. from
            a 6mo fetch_yahoo_quote call).  When provided, skips the
            redundant 5d API call.
    """
    src = "financial_datasets.fetch_price_data"
    # ISS-086 (Loop6 backlog): when no prefetched_chart, route through
    # the DL2-aware wrapper `fetch_yahoo_quote_result` so the shape
    # validation happens at the wrapper boundary (consistent with
    # macro.py and any future DL2 caller). Pre-fix called raw
    # `fetch_yahoo_quote` then re-validated locally — duplicated logic
    # that could drift from the wrapper. With prefetched_chart, still
    # validate locally since the cache may be from any source.
    from .yahoo_finance import fetch_yahoo_quote_result

    try:
        if prefetched_chart is not None:
            result = prefetched_chart
            # Local shape validation — prefetched chart could be stale
            # or from a non-DL2 path.
            v = validate_api_shape(result, FD_PRICE_SHAPE)
            if not v.ok:
                return AdapterResult.failed_from_shape(v, source=src)
        else:
            wrapped = fetch_yahoo_quote_result(
                ticker, range_param="5d", interval="1d",
            )
            if not wrapped.ok:
                # Wrapper already produced a structured envelope — re-emit
                # with this entrypoint's source preserved.
                return AdapterResult.failed(
                    code=wrapped.error.code,
                    detail=wrapped.error.detail,
                    source=src,
                    retryable=wrapped.error.retryable,
                    upstream_status=wrapped.error.upstream_status,
                    cause=wrapped.error.cause,
                    shape_errors=wrapped.error.shape_errors,
                )
            result = wrapped.data
        meta = result.get("meta", {})

        price = meta.get("regularMarketPrice")
        if price is None:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="regularMarketPrice missing",
                source=src,
            )

        # Guard epoch-zero: missing/invalid regularMarketTime → 1970 timestamp
        market_time = meta.get("regularMarketTime")
        if market_time is None or market_time <= 0:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="regularMarketTime missing or zero",
                source=src,
            )

        # ISS-052 (Loop3): empty `indicators.quote=[]` (key present but
        # zero-element list) passes the FD_PRICE_SHAPE list-of-dict check
        # (vacuous on empty list) but `quote_list[0]` would raise
        # IndexError → INTERNAL_ERROR instead of SHAPE_MISMATCH. Now: explicit
        # guard surfaces empty quote as SHAPE_MISMATCH at the producer
        # boundary.
        timestamps = result.get("timestamp", [])
        quote_list = result.get("indicators", {}).get("quote", [])
        if not quote_list:
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(
                    "indicators.quote is empty list — chart response "
                    "shape requires at least one quote block"
                ),
                source=src,
                retryable=False,
            )
        quotes = quote_list[0] if isinstance(quote_list[0], dict) else {}
        opens = quotes.get("open", [])
        closes = quotes.get("close", [])
        # ISS-220 4.19 (Loop34 cycle 1): YAHOO_CHART_SHAPE doesn't
        # enforce list-type on `open` / `close` inside `quote[0]`,
        # so a drifted Yahoo response with `open={"foo": "bar"}`
        # would AttributeError on `opens[-1]` → mapper Row 9
        # PARSE_ERROR. Surface as SHAPE_MISMATCH instead. Use the
        # adapter-local ShapeError class (matches Yahoo / FD shape
        # boundary convention).
        if not isinstance(opens, list):
            from scripts.sources.api_shapes import ShapeError as _ShapeError
            raise _ShapeError(
                "yahoo_chart_quote",
                "indicators.quote[0].open",
                f"expected list, got {type(opens).__name__}",
            )
        if not isinstance(closes, list):
            from scripts.sources.api_shapes import ShapeError as _ShapeError
            raise _ShapeError(
                "yahoo_chart_quote",
                "indicators.quote[0].close",
                f"expected list, got {type(closes).__name__}",
            )

        day_open = opens[-1] if opens else None
        previous_close = closes[-2] if len(closes) >= 2 else None

        # Identity binding (thirty-ninth round): the emitted dict stamps the
        # REQUESTED ticker over the response, so a cross-wired chart (Yahoo
        # answering for a different symbol) silently attached another
        # security's price to this name. Only enforced when meta carries a
        # symbol; dot/dash class-share variants are the same symbol.
        _meta_symbol = meta.get("symbol")
        if _identity_mismatch(_meta_symbol, ticker):
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"response identity mismatch: requested {ticker}, "
                        f"chart meta.symbol is {_meta_symbol}"),
                source=src, retryable=False,
            )

        # §3.2 row 1 (DL3a Task 9): capture currency from Yahoo chart meta.
        # meta is already extracted above (line ~223); guard None from
        # prefetched_chart paths where the caller might pass meta={}.
        currency = normalize_currency(meta.get("currency"))

        # ISS-075 (Loop5) + ISS-085 (Loop6 backlog): _safe_num is now
        # module-level and reused by company/analyst/earnings/institutional
        # producers. See definition near top of this file.
        return AdapterResult.passed(
            data={
                "ticker": ticker,
                "price": safe_num(price),
                "time": datetime.fromtimestamp(
                    market_time, tz=timezone.utc,
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "market_cap": safe_num(meta.get("marketCap")),
                "week_52_high": safe_num(meta.get("fiftyTwoWeekHigh")),
                "week_52_low": safe_num(meta.get("fiftyTwoWeekLow")),
                "volume": safe_num(meta.get("regularMarketVolume")),
                "day_high": safe_num(meta.get("regularMarketDayHigh")),
                "day_low": safe_num(meta.get("regularMarketDayLow")),
                "day_open": safe_num(day_open),
                "previous_close": safe_num(previous_close),
                "currency": currency,
            },
            meta={"source_hint": "fd_price"},
        )
    except Exception as e:
        print(f"[ERROR] Yahoo price fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Financial metrics
# ---------------------------------------------------------------------------

def _identity_mismatch(claimed, requested) -> bool:
    """True when a response's identity field is PRESENT and either malformed
    (a non-string — it cannot testify, which is drift: forty-seventh cold
    round, `symbol: 123` walked every string-typed guard) or names a
    different symbol. None and empty string make no claim and pass — the
    enforced-only-where-present contract of rounds 39-41."""
    if claimed is None or claimed == "":
        return False
    if not isinstance(claimed, str):
        return True
    return not _same_symbol(claimed, requested)


def _same_symbol(a, b) -> bool:
    """Case-insensitive symbol equality with '.'/'-' class-share variants
    treated as equal (MOG.A == MOG-A). Thirty-ninth cold round: responses
    were never bound to the REQUESTED ticker, so a cross-wired provider
    answer silently attached another security's numbers to this one — the
    exact plausible-wrong-number failure the degradation gate exists for."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    return a.upper().replace(".", "-") == b.upper().replace(".", "-")


def fetch_metrics_data(ticker: str) -> AdapterResult:
    """Fetch financial metrics via /financial-metrics?period=ttm&limit=1.

    2026-07-26: the window was `quarterly`, which is WRONG for every
    price multiple this row carries. FDS computes `price_to_earnings_ratio`
    / `price_to_sales_ratio` / `enterprise_value_to_*` against the period's
    own denominator, so a quarterly row divides a full market cap by ONE
    quarter of earnings — roughly 4x the true multiple (AAPL on this date:
    quarterly P/E 138.41 vs ttm 33.40, quarterly EPS 2.01 vs ttm 8.35).
    `historical_multiples` copies these into `current_from_api` and the
    valuation prompt cross-checks its own TTM series against them, so the
    error read as "this stock is 4x more expensive than its own history"
    on every name. `ttm` returns the identical 48-field shape.
    """
    src = "financial_datasets.fetch_metrics_data"
    try:
        # ISS-027 (Cycle 4 backlog): use urllib.parse.urlencode for ALL
        # query params so future drift in caller-supplied period/limit
        # values can't inject query semantics. Defense-in-depth even
        # though current callers pass internal constants only.
        url = f"{BASE_URL}/financial-metrics?" + urllib.parse.urlencode({
            "ticker": ticker, "period": "ttm", "limit": 1,
        })
        response = _make_request(url)
        v = validate_api_shape(response, FD_METRICS_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        metrics_list = response.get("financial_metrics", [])
        if not metrics_list:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty financial_metrics list",
                source=src,
            )
        # ISS-105 + ISS-158: sanitize NaN/Inf/bool + coerce string
        # drift in known numeric fields. Single helper chains both
        # (post-Loop22 structural — see _emit_with_numeric_coerce).
        _row = metrics_list[0]
        # Identity binding (thirty-ninth round): a row carrying a DIFFERENT
        # ticker is a cross-wired response — another security's multiples
        # under this name. Only enforced when the field is present.
        _row_ticker = _row.get("ticker")
        if _identity_mismatch(_row_ticker, ticker):
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"response identity mismatch: requested {ticker}, "
                        f"row carries {_row_ticker}"),
                source=src, retryable=False,
            )
        # Window binding (thirty-ninth round): the request asks period=ttm
        # (the 2026-07-26 fix — a quarterly row divides market cap by ONE
        # quarter, ~4x every multiple, internally self-consistent so no
        # self-check catches it). A response whose period is anything else,
        # or missing, is DRIFT back to the named failure mode: reject so
        # the FMP/yfinance fallbacks rescue instead of serving 4x numbers.
        if _row.get("period") != "ttm":
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"requested ttm window, response period is "
                        f"{_row.get('period')!r} — non-TTM denominators "
                        f"inflate every multiple"),
                source=src, retryable=False,
            )
        return AdapterResult.passed(
            data=emit_with_numeric_coerce(
                _row, numeric_fields=_METRICS_NUMERIC_FIELDS,
            ),
            meta={"source_hint": "fd_metrics"},
        )
    except Exception as e:
        print(f"[ERROR] Metrics fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Financial statements
# ---------------------------------------------------------------------------

def fetch_financial_statements(ticker: str) -> AdapterResult:
    """Fetch income, balance sheet, and cash flow statements."""
    result = {
        "income_statements": [],
        "balance_sheets": [],
        "cash_flows": [],
    }

    # ISS-027: switched to urllib.parse.urlencode below (3 sub-fetches).
    # `safe_ticker` no longer needed separately — urlencode handles it.
    #
    # 2026-06 FDS Q4-burial regression (this fix): FDS's `period=quarterly`
    # feed now returns the *standalone fiscal Q4* row ONLY when `limit` is large
    # enough to reach it — at `limit=8` the most-recent 8 rows are the recent
    # Q1/Q2/Q3 quarters and EVERY company's fiscal Q4 is omitted (verified live
    # on 26 tickers, Dec-FYE *and* non-Dec-FYE alike: MU/AMD/AAPL/NVDA/… all
    # returned a Q3→next-year-Q1 gap at limit=8). A missing Q4 makes the trailing
    # window non-consecutive, so the canonical DL4 gate
    # (`quarter_window.aligned_quarters`) raised `non_consecutive` for 100% of
    # tickers — silently routing the ENTIRE financials category to the FMP
    # fallback (and failing outright where FMP doesn't cover the name, e.g. small
    # caps / ADRs). At `limit>=12` FDS interleaves the real Q4 rows back in
    # (revenue/net_income confirmed genuine), so the FDS-direct path passes the
    # gate again. 16 = the proven threshold (12) + one fiscal-year of margin
    # against the threshold drifting. It is ALSO the floor `historical_multiples`
    # needs: its 2Y lens caps to the most-recent 8 trailing-4Q windows
    # (historical_multiples.py:476), which requires >=11 consecutive raw quarters;
    # at the old limit=8 it could only ever form 5 windows, silently
    # under-sampling its own "~2 years" contract. So this fix INTENTIONALLY
    # changes the historical-multiple summary bands (min/median/max/data_points)
    # for new runs from a 5-window to the contract-correct 8-window 2Y sample —
    # the latest trailing TTM (extract_fcf's strict latest-4) is unaffected.
    # Same CLASS of silent FDS API drift as the /financials/segments migration
    # (commit b2a3b323). Regression-locked by
    # tests/test_sources_envelope_contract.py::
    #   test_fetch_financials_limit_captures_fiscal_q4.
    # The limit is the TOTAL across 10-row pages (`_fd_get_paged`); before
    # paging was followed every family stopped at 10 (S 20261209).
    _common_params = {"ticker": ticker, "period": "quarterly",
                      "limit": FD_STATEMENT_LIMIT}
    slot_truncation: dict = {}

    # Per-endpoint missing-key guard — ISS-005 fix.
    # Pre-fix: `response.get("income_statements", [])` masked upstream schema
    # drift (e.g. key renamed) as a vacuously-empty list, hiding SHAPE_MISMATCH.
    # Post-fix: track schema_drift per endpoint; aggregator surfaces
    # SHAPE_MISMATCH explicitly so consumers don't conflate "data missing for
    # ticker" with "upstream schema changed".
    # Per-endpoint outcomes:
    #   schema_drift=True  → upstream response was non-dict OR missing the
    #                       expected key. Surface as SHAPE_MISMATCH.
    #   key present, value present (list/None) → assign verbatim; aggregator
    #                       validate_api_shape catches None or non-list.
    schema_drift = {"income": False, "balance": False, "cashflow": False}
    # ISS-041 (Loop2 backlog): track per-endpoint transport/HTTP exception
    # so the aggregator can surface the highest-severity real cause
    # (HTTP_TRANSPORT / RATE_LIMIT / etc) instead of conflating to NOT_FOUND.
    transport_errors: list[Exception] = []

    # Income statements
    try:
        url = (
            f"{BASE_URL}/financials/income-statements?"
            + urllib.parse.urlencode(_common_params)
        )
        response, _trunc, _page_err = _fd_get_paged(
            url, "income_statements", FD_STATEMENT_LIMIT, row_key=_statement_row_key)
        if _page_err is not None:
            transport_errors.append(_page_err)
        if _trunc:
            slot_truncation["income_statements"] = _trunc
        if not isinstance(response, dict):
            print(f"[ERROR] Income response not dict: {type(response).__name__}", file=sys.stderr)
            schema_drift["income"] = True
        elif "income_statements" not in response:
            print(f"[ERROR] Income response missing 'income_statements' key (schema drift): keys={list(response.keys())[:5]}", file=sys.stderr)
            schema_drift["income"] = True
        else:
            # Drop `or []` — let aggregator validate catch None / non-list as
            # SHAPE_MISMATCH instead of silently coercing to vacuous-empty.
            result["income_statements"] = response["income_statements"]
    except Exception as e:
        print(f"[ERROR] Income statement fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        transport_errors.append(e)

    # Balance sheets
    try:
        url = (
            f"{BASE_URL}/financials/balance-sheets?"
            + urllib.parse.urlencode(_common_params)
        )
        response, _trunc, _page_err = _fd_get_paged(
            url, "balance_sheets", FD_STATEMENT_LIMIT, row_key=_statement_row_key)
        if _page_err is not None:
            transport_errors.append(_page_err)
        if _trunc:
            slot_truncation["balance_sheets"] = _trunc
        if not isinstance(response, dict):
            print(f"[ERROR] Balance response not dict: {type(response).__name__}", file=sys.stderr)
            schema_drift["balance"] = True
        elif "balance_sheets" not in response:
            print(f"[ERROR] Balance response missing 'balance_sheets' key (schema drift): keys={list(response.keys())[:5]}", file=sys.stderr)
            schema_drift["balance"] = True
        else:
            result["balance_sheets"] = response["balance_sheets"]
    except Exception as e:
        print(f"[ERROR] Balance sheet fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        transport_errors.append(e)

    # Cash flow statements
    try:
        url = (
            f"{BASE_URL}/financials/cash-flow-statements?"
            + urllib.parse.urlencode(_common_params)
        )
        response, _trunc, _page_err = _fd_get_paged(
            url, "cash_flow_statements", FD_STATEMENT_LIMIT, row_key=_statement_row_key)
        if _page_err is not None:
            transport_errors.append(_page_err)
        if _trunc:
            slot_truncation["cash_flow_statements"] = _trunc
        if not isinstance(response, dict):
            print(f"[ERROR] Cash flow response not dict: {type(response).__name__}", file=sys.stderr)
            schema_drift["cashflow"] = True
        elif "cash_flow_statements" not in response:
            print(f"[ERROR] Cash flow response missing 'cash_flow_statements' key (schema drift): keys={list(response.keys())[:5]}", file=sys.stderr)
            schema_drift["cashflow"] = True
        else:
            result["cash_flows"] = response["cash_flow_statements"]
    except Exception as e:
        print(f"[ERROR] Cash flow fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        transport_errors.append(e)

    src = "financial_datasets.fetch_financial_statements"
    # One verdict across the three families: any confirmed loss wins.
    if "confirmed" in slot_truncation.values():
        _truncated = "confirmed"
    elif slot_truncation:
        _truncated = "possible"
    else:
        _truncated = None
    _trunc_meta = {"truncated": _truncated} if _truncated else {}

    # Identity binding (fortieth round, extending the thirty-ninth's
    # price/metrics rule) — BEFORE every branch that emits rows: the
    # transport-error PARTIAL (a continuation page failing in one family
    # returned the other families' rows unchecked — pr17-gate) and the
    # per-slot PARTIAL drift path. Any statement row carrying a DIFFERENT
    # ticker is another issuer's fundamentals under this name. Enforced
    # only where the field is present; dot/dash variants are the same symbol.
    for _fam_rows in (result["income_statements"], result["balance_sheets"],
                      result["cash_flows"]):
        # Pre-shape-validation, a slot can be arbitrary drift (int/str) —
        # only lists are scannable; the shape branch below owns the rest.
        for _r in (_fam_rows if isinstance(_fam_rows, list) else ()):
            _rt = _r.get("ticker") if isinstance(_r, dict) else None
            if _identity_mismatch(_rt, ticker):
                return AdapterResult.failed(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=(f"response identity mismatch: requested {ticker}, "
                            f"statement row carries {_rt}"),
                    source=src, retryable=False,
                    meta=_trunc_meta or None,
                )

    # ISS-041 (Loop2 backlog): if any sub-fetch raised a transport/HTTP
    # exception, surface that as the cause — pick the highest-severity
    # exception via canonical mapping. Pre-fix: stderr-log + collapse to
    # NOT_FOUND on emptiness, hiding rate-limit / 5xx / SSRF causes.
    if transport_errors:
        # ISS-050 (Loop3): normalize slot values to [] BEFORE early-return
        # via transport branch. Pre-fix, mixed scenarios (e.g. balance
        # transport-errored + income returned `None` value) early-returned
        # with `data["income_statements"] = None` still leaking through.
        # Consumer's `len(_inc)` then crashed with TypeError. The transport
        # branch is the early-return path, so normalize at its boundary
        # only — don't mask SHAPE_MISMATCH signals on the non-transport
        # path (which has its own per-slot recovery via ISS-040 fix).
        for _slot_key in ("income_statements", "balance_sheets", "cash_flows"):
            if not isinstance(result[_slot_key], list):
                result[_slot_key] = []
        # ISS-074 (Loop5): use centralized severity_of_exception so the
        # ranking matches fetch.py filing pipeline + yahoo historical.
        # Pre-fix had its own _severity that lumped 400/500 HttpStatusError
        # at the same rank as HttpTransportError, losing UPSTREAM_ERROR
        # vs HTTP_STATUS distinction.
        from scripts.sources.adapter_result import severity_of_exception
        chosen = min(transport_errors, key=severity_of_exception)
        # If at least one slot delivered data, return PARTIAL; else FAILED.
        any_data = any(result[k] for k in ("income_statements", "balance_sheets", "cash_flows"))
        envelope = adapter_error_from_exception(chosen, source=src)
        # ISS-192 (Loop27 cycle 1 fresh-session-14): validate retained
        # slots BEFORE building the PARTIAL envelope. Pre-fix the
        # transport-error branch returned `sanitized_transport_data`
        # without per-slot shape validation. A successful income
        # response missing required `report_period` plus balance/cash
        # transport errors → PARTIAL http_transport with the malformed
        # income row in data. The aggregate shape check at L696 only
        # runs in the no-transport-error path, so transport errors
        # leak unvalidated data. Now: per-slot validate each retained
        # list-valued slot; clear malformed slots to [] so PARTIAL
        # data is consumer-safe.
        from scripts.sources.api_shapes import (
            FD_FINANCIALS_SHAPE as _FD_FIN_SHAPE,
        )
        for _slot_key in ("income_statements", "balance_sheets", "cash_flows"):
            _slot_data = result.get(_slot_key)
            if not _slot_data:
                continue
            # Build a single-slot wrapper to reuse FD_FINANCIALS_SHAPE
            # row schemas without aggregating cross-slot drift.
            _slot_wrapper = {_slot_key: _slot_data}
            _slot_schema = {_slot_key: _FD_FIN_SHAPE[_slot_key]}
            _slot_v = validate_api_shape(_slot_wrapper, _slot_schema)
            if not _slot_v.ok:
                # Clear malformed slot; consumer sees [] instead of
                # silently-broken row data with missing report_period.
                result[_slot_key] = []
        # Recompute any_data after potential slot clearing.
        any_data = any(result[k] for k in ("income_statements", "balance_sheets", "cash_flows"))
        # ISS-115 (Loop8 cycle 2): sanitize before transport-PARTIAL /
        # transport-FAILED branches too. Pre-fix only the canonical
        # PASSED/PARTIAL paths ran through `_sanitize_dict_numerics`;
        # transport-error branches passed raw `result` whose
        # successfully-fetched slot data could carry NaN/Inf — and
        # ISS-106's JSON-safety guard now hard-errors at envelope
        # construction on those values. Sanitize first so the partial
        # data we DID fetch survives without crashing the envelope.
        # ISS-214 (Loop31 cycle 1 fresh-session-18): elevate to the
        # full emit boundary helper. Pre-fix this branch ran only
        # NaN/Inf/bool sanitize; the PASSED path additionally coerces
        # known numeric fields via `_emit_with_numeric_coerce` so a
        # PARTIAL envelope with `total_assets="bad"` survived where
        # PASSED would have coerced it to None — silent contract drift
        # between PASSED and PARTIAL.
        sanitized_transport_data = emit_with_numeric_coerce(
            _normalize_financials_row_currencies(result),
            numeric_fields=_FINANCIALS_NUMERIC_FIELDS,
        )
        if any_data:
            return AdapterResult.partial(
                data=sanitized_transport_data,
                error=envelope.error,
                meta={"source_hint": "fd_financials",
                      "transport_error_count": len(transport_errors),
                      **_trunc_meta},
            )
        # All three failed (or some failed + rest empty): re-emit envelope
        # with this entrypoint's source preserved, plus residual data dict.
        return AdapterResult.failed(
            code=envelope.error.code,
            detail=envelope.error.detail,
            source=src,
            retryable=envelope.error.retryable,
            upstream_status=envelope.error.upstream_status,
            cause=envelope.error.cause,
            data=sanitized_transport_data,
            meta={"source_hint": "fd_financials",
                  "transport_error_count": len(transport_errors),
                  **_trunc_meta},
        )

    # ISS-005 strengthen: surface schema drift as SHAPE_MISMATCH explicitly,
    # not as NOT_FOUND. If any sub-fetch saw a missing/wrong-type response,
    # the envelope reflects shape mismatch — distinguishing real drift from
    # "no data for ticker".
    drifted = [k for k, v in schema_drift.items() if v]
    if drifted:
        # ISS-096 (Loop7): per-slot normalize BEFORE early-return on drift.
        # Pre-fix scenario: income missing key (drift) + balance returns
        # `"bad"` (non-list, key present) → drift branch returns PARTIAL
        # at this point with malformed `balance_sheets="bad"` still in
        # data, since the per-slot recovery at the next `validate_api_shape`
        # block runs only on the no-drift path. Now: normalize any non-list
        # slot to [] here too so PARTIAL data is consumer-safe.
        for _slot_key in ("income_statements", "balance_sheets", "cash_flows"):
            if not isinstance(result[_slot_key], list):
                result[_slot_key] = []
        # If ALL three drifted, FAILED. If some drifted but others delivered
        # data, PARTIAL — preserves whatever data we managed to fetch.
        any_data = any(result[k] for k in ("income_statements", "balance_sheets", "cash_flows"))
        detail = f"schema drift on endpoints: {drifted}"
        # ISS-115 (Loop8 cycle 2): sanitize drift-branch data too.
        # ISS-214 (Loop31): full emit-boundary symmetry with PASSED path.
        sanitized_drift_data = emit_with_numeric_coerce(
            _normalize_financials_row_currencies(result),
            numeric_fields=_FINANCIALS_NUMERIC_FIELDS,
        )
        if any_data:
            return AdapterResult.partial(
                data=sanitized_drift_data,
                error=AdapterError(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=detail,
                    source=src,
                    retryable=False,
                ),
                meta={"source_hint": "fd_financials", **_trunc_meta},
            )
        return AdapterResult.failed(
            code=ErrorCode.SHAPE_MISMATCH,
            detail=detail,
            source=src,
            retryable=False,
            data=sanitized_drift_data,
            meta=_trunc_meta or None,
        )

    # Shape validation against canonical FD_FINANCIALS_SHAPE — catches
    # API drift (renamed report_period field, missing revenue/net_income,
    # null/non-list values per ISS-005 fix dropping `or []`) at the boundary.
    # Spec §Adapter migration row 3.
    #
    # ISS-040 (Loop2): when one sub-fetch's value is malformed (e.g.
    # `cash_flow_statements: None`) but the other two delivered valid data,
    # `validate_api_shape` reports SHAPE_MISMATCH for the whole aggregate —
    # `failed_from_shape` then returns FAILED with no data, throwing away
    # the income/balance lists we DID fetch successfully. Better: clear
    # the bad slot back to [] so the populated slots can still emit as
    # PARTIAL+SHAPE_MISMATCH (preserving what we have).
    # Window-date sanity (forty-first round): a family whose rows exist but
    # NONE carries an ISO-parseable report_period can never form the
    # canonical aligned window — and that unformability is DRIFT, not the
    # issuer's steady state, so it must not ride the fill steady-state
    # carve-out to PASSED. Partially-malformed families pass through: the
    # window logic drops bad rows and can still align the rest.
    # ONE implementation with the consumer (forty-second round): the first
    # version prefix-parsed [:10], so "2026-03-31junk" passed the floor
    # while the canonical window validator's FULL-string parse rejected it
    # — the floor was weaker than the consumer it fronts, the exact
    # producer-consumer drift rule 3 forbids. Call the validator's own
    # predicate instead of re-deriving it.
    from scripts.schemas.quarter_window import _is_valid_report_period
    def _rp_parseable(_r):
        _d = _r.get("report_period") if isinstance(_r, dict) else None
        return isinstance(_d, str) and _is_valid_report_period(_d)
    for _fam_key in ("income_statements", "balance_sheets", "cash_flows"):
        _rows = result[_fam_key]
        if isinstance(_rows, list) and _rows and not any(
                _rp_parseable(_r) for _r in _rows):
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"{_fam_key} rows carry no parseable report_period — "
                        f"the aligned window is unformable by drift, not by "
                        f"the issuer"),
                source=src, retryable=False,
                meta=_trunc_meta or None,
            )

    v = validate_api_shape(result, FD_FINANCIALS_SHAPE)
    if not v.ok:
        # Identify which sub-fetch slot(s) caused the failure by re-validating
        # each slot in isolation. Slot keys map: income_statements/balance_sheets
        # /cash_flows. Map back to the FD_FINANCIALS_SHAPE per-list spec.
        per_slot_drift = []
        single_slot_shapes = {
            "income_statements": FD_FINANCIALS_SHAPE["income_statements"],
            "balance_sheets": FD_FINANCIALS_SHAPE["balance_sheets"],
            "cash_flows": FD_FINANCIALS_SHAPE["cash_flows"],
        }
        for slot_key, slot_shape in single_slot_shapes.items():
            slot_v = validate_api_shape(result[slot_key], slot_shape)
            if not slot_v.ok:
                per_slot_drift.append(slot_key)
                # Coerce bad slot to empty list so other slots survive
                result[slot_key] = []
        if any(result[k] for k in single_slot_shapes):
            # Some slots still have valid data → PARTIAL with SHAPE_MISMATCH
            shape_errors = tuple(v.errors)
            # ISS-115 (Loop8 cycle 2): sanitize per-slot drift data.
            # ISS-214 (Loop31): full emit-boundary symmetry with PASSED path.
            sanitized_slot_data = emit_with_numeric_coerce(
                _normalize_financials_row_currencies(result),
                numeric_fields=_FINANCIALS_NUMERIC_FIELDS,
            )
            return AdapterResult.partial(
                data=sanitized_slot_data,
                error=AdapterError(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=(
                        f"shape drift on slots {per_slot_drift}: "
                        f"{shape_errors[0]}"
                    ),
                    source=src,
                    retryable=False,
                    shape_errors=shape_errors,
                ),
                meta={"source_hint": "fd_financials", **_trunc_meta},
            )
        if _trunc_meta:
            return AdapterResult.failed_from_child(
                AdapterResult.failed_from_shape(v, source=src).error,
                source=src, meta=_trunc_meta)
        return AdapterResult.failed_from_shape(v, source=src)

    # Determine status
    if (
        result["income_statements"]
        and result["balance_sheets"]
        and result["cash_flows"]
    ):
        status = "PASSED"
    elif (
        result["income_statements"]
        or result["balance_sheets"]
        or result["cash_flows"]
    ):
        status = "PARTIAL"
    else:
        status = "FAILED"

    # ISS-105/168: bool drift + numeric string drift coerced via
    # _emit_with_numeric_coerce. Helper auto-recurses one level into
    # list-valued keys, so income_statements/balance_sheets/cash_flows
    # get per-row coercion in a single call.
    sanitized_data = emit_with_numeric_coerce(
        _normalize_financials_row_currencies(result),
        numeric_fields=_FINANCIALS_NUMERIC_FIELDS,
    )
    if status == "PASSED" and _truncated == "confirmed":
        # Paging stopped with a link still set (off-host link, page cap,
        # empty page) — a real loss, re-runnable. `possible` stays PASSED:
        # financials is CRITICAL, a PARTIAL is an entry veto, and the
        # whole-page-no-link shape also fits a young listing's genuine
        # 10/20 quarters. It travels as `truncated: possible` instead.
        return AdapterResult.partial(
            data=sanitized_data,
            error=AdapterError(
                code=ErrorCode.UPSTREAM_ERROR,
                detail=(f"statement paging stopped below the {FD_STATEMENT_LIMIT}-row "
                        f"request with next_page_url still set: {sorted(slot_truncation)}"),
                source=src, retryable=True,
            ),
            meta={"source_hint": "fd_financials", **_trunc_meta},
        )
    if status == "PASSED":
        return AdapterResult.passed(
            data=sanitized_data,
            meta={"source_hint": "fd_financials", **_trunc_meta},
        )
    elif status == "PARTIAL":
        return AdapterResult.partial(
            data=sanitized_data,
            error=AdapterError(
                code=ErrorCode.NOT_FOUND,
                detail="one or more financial statement types missing",
                source=src,
                retryable=False,
            ),
            meta={"source_hint": "fd_financials", **_trunc_meta},
        )
    else:
        return AdapterResult.failed(
            code=ErrorCode.NOT_FOUND,
            detail="all financial statement fetches returned empty",
            source=src,
            data=sanitized_data,
            meta=_trunc_meta or None,
        )


# ---------------------------------------------------------------------------
# Company data
# ---------------------------------------------------------------------------

def company_type_from_facts(category, country, exchange) -> dict:
    """ADR / foreign / filing-form classification from company facts.

    ONE implementation for the FDS company fetch and the yfinance company
    fill, which re-derives it once it supplies a country FDS left blank
    (RKLB 20261210: `country_unknown` / `is_foreign: null` beside a filled
    `country: United States`).
    """
    is_adr = "ADR" in category.upper() if category else False
    # Fail-closed: missing country is treated as unknown (not assumed US)
    is_foreign = not is_us_country(country) if country else None
    is_otc = "OTC" in exchange.upper() if exchange else False

    # Unknown country defaults to 10-K but stays flagged via is_foreign=None.
    requires_20f = bool(is_adr or is_foreign)
    detection_source = []
    if is_adr:
        detection_source.append("category_contains_ADR")
    if is_foreign:
        detection_source.append(f"country={country}")
    elif is_foreign is None:
        detection_source.append("country_unknown")
    return {
        "is_foreign": is_foreign,
        "is_adr": is_adr,
        "is_otc": is_otc,
        "home_country": country,
        "exchange": exchange,
        "filing_type_hint": "20-F" if requires_20f else "10-K",
        "requires_20f": requires_20f,
        "currency_warning": False,
        "detection_source": detection_source,
    }


def fetch_company_data(ticker: str) -> AdapterResult:
    """Fetch company facts with ADR/foreign company detection."""
    src = "financial_datasets.fetch_company_data"
    try:
        safe_ticker = urllib.parse.quote(ticker, safe='')
        url = f"{BASE_URL}/company/facts?ticker={safe_ticker}"
        response = _make_request(url)
        v = validate_api_shape(response, FD_COMPANY_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        facts = response.get("company_facts", {})

        if not facts:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty company_facts",
                source=src,
            )

        _facts_ticker = facts.get("ticker")
        if _identity_mismatch(_facts_ticker, ticker):
            # Identity binding (fortieth round): another issuer's profile —
            # description, sector, country, the ADR classification inputs —
            # must not be returned under this name.
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"response identity mismatch: requested {ticker}, "
                        f"company_facts carries {_facts_ticker}"),
                source=src, retryable=False,
            )

        category = facts.get("category", "")
        country = facts.get("country", "")
        city = facts.get("city", "")
        state = facts.get("state", "")
        exchange = facts.get("exchange", "")
        sic_code = facts.get("sic_code")
        sic_description = facts.get("sic_description")

        company_type = company_type_from_facts(category, country, exchange)
        is_adr = company_type["is_adr"]

        # ISS-220 4.23 (Loop35 cycle 1): `facts.get("city", "")` returns
        # the default ONLY when the key is absent. When the key is
        # present with value None, .get() returns None — the f-string
        # then stringifies it to literal "None" → output "None, None, US".
        # Skip empty / None / whitespace-only segments and join the rest.
        location = ", ".join(
            str(x).strip() for x in (city, state, country) if x
        )

        # ISS-085 (Loop6 backlog): finite/bool guard on numeric emit
        # field. employees / market_cap upstream-malformed → coerce None
        # rather than land NaN/Inf/bool in PASSED envelope.
        return AdapterResult.passed(
            data={
                "name": facts.get("name"),
                "ticker": facts.get("ticker"),
                "cik": facts.get("cik"),
                "sector": facts.get("sector"),
                "industry": facts.get("industry"),
                "employees": safe_num(facts.get("employees")),
                "website_url": facts.get("website_url"),
                "description": facts.get("description"),
                "location": location,
                "exchange": exchange,
                "market_cap": safe_num(facts.get("market_cap")),
                "country": country,
                "city": city,
                "state": state,
                "sic_code": str(sic_code) if sic_code else None,
                "sic_description": sic_description,
                "category": category,
                "is_adr": is_adr,
                "company_type": company_type,
            },
            meta={"source_hint": "fd_company"},
        )
    except Exception as e:
        print(f"[ERROR] Company data fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------

def finnhub_rows(ticker: str, start: date, end: date,
                 policy: HttpPolicy = FINNHUB_POLICY) -> Tuple[list, str]:
    """Raw Finnhub company-news rows for UTC days `start`..`end` inclusive.

    Returns (rows, status) where status is one of:
      "ok"             — Finnhub answered (possibly with an empty list)
      "no_api_key"     — FINNHUB_API_KEY missing
      "unauthorized" / "rate_limited" — the provider refused
      "fallback_error" — transport failure or a non-list body

    The provider silently keeps only the newest ~250 rows of a range, so a
    caller that needs the whole range must check the RAW count.
    """
    import os
    api_key = os.environ.get("FINNHUB_API_KEY")
    if not api_key:
        return [], "no_api_key"
    # Finnhub spells share classes with a dot: BRK.B answers, BRKB and BRK-B
    # return an empty list (probe 2026-12-23).
    symbol = ticker.replace("-", ".")
    try:
        params = urllib.parse.urlencode({
            "symbol": symbol, "from": start.isoformat(), "to": end.isoformat(),
            "token": api_key,
        })
        url = f"https://finnhub.io/api/v1/company-news?{params}"
        # ISS-177 (Loop23 cycle 1 fresh-session-10): switch from
        # `safe_urlopen + DEFAULT_POLICY` to `safe_http_get_json +
        # FINNHUB_POLICY`. FINNHUB_POLICY pins finnhub.io + HTTPS-only
        # so cross-origin redirects can't follow. Bonus: status check
        # + JSON parse + typed-exception propagation come for free —
        # the helper raises HttpStatusError on 4xx/5xx, which we map
        # back to the legacy status strings the caller expects.
        from scripts.sources.common import (
            safe_http_get_json, HttpStatusError, RetryExhaustedError,
        )
        try:
            data = safe_http_get_json(url, policy=policy)
        except HttpStatusError as e:
            # ISS-165 contract preserved: caller at fetch_news_data
            # branches on these specific strings.
            # ISS-220 4.17 (Loop34 cycle 1): include 402 (Payment
            # Required) — Finnhub's quota-exhaustion code. Pre-fix it
            # fell through to "fallback_error" → UPSTREAM_ERROR,
            # hiding the actionable "billing/quota" cause from operators.
            # ErrorCode taxonomy treats 401/402/403 uniformly as
            # UNAUTHORIZED.
            if e.status in (401, 402, 403):
                return [], "unauthorized"
            if e.status == 429:
                return [], "rate_limited"
            return [], "fallback_error"
        except RetryExhaustedError as e:  # retry-exhausted-classification-ok: legacy string-status contract for fetch_news_data caller; out-of-AdapterResult contract by design (see .claude/rules/adapter-authoring.md §exception)
            # ISS-202 (Loop29 cycle 1 fresh-session-16): FINNHUB_POLICY
            # inherits the default retry_on set including 429, so a
            # sustained 429 wave raises RetryExhaustedError(status=429),
            # NOT HttpStatusError. Pre-fix that fell through to
            # `fallback_error`, which fetch_news_data mapped to
            # UPSTREAM_ERROR — operators saw "Finnhub fallback errored"
            # for what was actually rate limiting. Map exhausted-429
            # back to "rate_limited" so the rate-limit signal survives.
            #
            # ISS-220 SF-B (Loop32 cycle 2): this function returns
            # `(list, str)` with legacy string-vocab statuses
            # ("rate_limited" / "unauthorized" / "fallback_error" /
            # "no_api_key" / "ok") — NOT AdapterResult. fetch_news_data caller
            # pattern-matches on these strings (see ISS-024 / Cycle 4).
            # The hand-rolled classification stays here intentionally;
            # routing through adapter_error_from_exception would emit
            # AdapterResult (wrong return type for this private helper)
            # and break the caller's string dispatch. Pattern V audit
            # skips this site via the trailing
            # `# retry-exhausted-classification-ok` comment.
            if getattr(e, "status", None) == 429:
                return [], "rate_limited"
            return [], "fallback_error"
        # Defense-in-depth: a Finnhub 200 with non-list body (drift)
        # would TypeError at `data[:limit]`. Treat as fallback_error.
        if not isinstance(data, list):
            return [], "fallback_error"
        return data, "ok"
    except Exception as e:
        err = str(e)
        if api_key:
            # ISS-114 (Loop8 cycle 2): redact url-encoded variants too.
            # `urllib.parse.urlencode({"token": api_key})` quotes special
            # chars (e.g. `+/=` in base64-style keys → `%2B%2F%3D`), so
            # a 429 / 5xx exception that stringifies the URL leaks the
            # encoded form. Sibling fmp.py uses `_fmp_redact_variants` for
            # this; route Finnhub through the canonical `_scrub_detail`
            # helper which now expands raw + quote + quote_plus.
            from scripts.sources.adapter_result import _scrub_detail
            err = _scrub_detail(err, (api_key,))
        print(f"[WARN] Finnhub news fallback failed: {err}", file=sys.stderr)
        return [], "fallback_error"


def finnhub_articles(data: list, limit: int | None = None) -> list:
    """Finnhub rows in this system's article shape; titleless rows dropped."""
    articles = []
    import math as _math
    # Tenth cold round: iterate the FULL list and count usable articles
    # against `limit`, instead of slicing first — `data[:limit]` let
    # `limit` unusable leading rows hide valid ones behind them (the
    # filter-before-gate ordering bug, third sighting in this repo).
    for n in data:
        if limit is not None and len(articles) >= limit:
            break
        # ISS-220 4.6 (Loop32 cycle 2): guard non-dict rows. Pre-fix
        # `n.get(...)` raised AttributeError on a mixed list (e.g.
        # `[{...}, "string"]`) and the outer `except Exception` jumped
        # the loop, discarding all valid articles already appended.
        # Skip malformed rows individually so partial-result
        # preservation holds.
        if not isinstance(n, dict):
            continue
        ts = n.get("datetime")
        # ISS-171 (Loop21 cycle 1 fresh-session-8): bool is int subclass —
        # `datetime.fromtimestamp(True, ...)` produces 1970-01-01T00:00:01.
        # Also reject non-finite floats and non-positive epochs.
        # Mirrors ISS-139/151 (bool / int subclass surprise) +
        # numpy-bool guard via is_bool_like.
        if (
            ts is None
            or is_bool_like(ts)
            or not isinstance(ts, (int, float))
            or (isinstance(ts, float) and not _math.isfinite(ts))
            or ts <= 0
        ):
            pub = None
        else:
            try:
                pub = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
            except (OSError, OverflowError, ValueError):
                pub = None
        # ISS-186 (Loop25 cycle 1 fresh-session-12): validate string
        # types per article. Pre-fix `headline: ["bad"]` (list) or
        # `url: 123` (int) slipped through PASSED then `.get(k, "")`
        # left them as-is; downstream consumers expecting str
        # crashed or rendered garbage. Coerce non-string to "".
        def _safe_str(v):
            return v if isinstance(v, str) else ""
        # Tenth cold round: DROP the titleless row here. ISS-186's
        # comment promised the drop would happen "at the next layer" and
        # no layer ever did it — the caller returns PASSED on mere list
        # non-emptiness, so a coerced-"" headline reached the gate as a
        # clean important-tier article no consumer can classify.
        _title = _safe_str(n.get("headline"))
        if not _title.strip():
            continue
        articles.append({
            "title": _title,
            "url": _safe_str(n.get("url")),
            "source": f"Finnhub:{_safe_str(n.get('source')) or 'Unknown'}",
            "published_at": pub,
            "sentiment": None,
            "summary": _safe_str(n.get("summary"))[:500],
        })
    return articles


def _fetch_news_finnhub(ticker: str, limit: int = 10) -> Tuple[list, str]:
    """Finnhub fallback (last 7 days) when Financial Datasets returns 0.

    Returns (articles, status); status as `finnhub_rows`. ISS-043 (Loop2
    backlog): the status keeps "Finnhub agrees there's no news" apart from
    "we never reached Finnhub".
    """
    today = datetime.now(timezone.utc).date()
    data, status = finnhub_rows(ticker, today - timedelta(days=7), today)
    articles = finnhub_articles(data, limit)
    if data and not articles:
        # Rows existed but none was usable — provider drift, NOT "no news
        # exists". "ok"+empty maps downstream to NOT_FOUND, which the
        # assemble exemption reads as structural absence; drift must
        # surface as an upstream error (retryable, gates) instead.
        return [], "fallback_error"
    return articles, status


def fetch_news_data(ticker: str, limit: int = 10) -> AdapterResult:
    """Fetch recent news with complete URLs. Falls back to Finnhub if primary returns 0."""
    src = "financial_datasets.fetch_news_data"
    primary_denied_coverage = False
    try:
        # ISS-027: urlencode for defense-in-depth.
        url = f"{BASE_URL}/news?" + urllib.parse.urlencode({
            "ticker": ticker, "limit": limit,
        })
        try:
            response = _make_request(url)
        except HttpStatusError as e:
            # The FDS news endpoint returns two distinct "can't serve news"
            # statuses, BOTH of which must route to the Finnhub fallback
            # (live probe 2026-06-16 against the real FDS API):
            #   404 — ticker IS in FDS's universe but has no news (mid-caps
            #         like VSH; class shares like MOG-A): /news 404s while
            #         /prices/snapshot 200s.
            #   400 — ticker is entirely OUTSIDE FDS's universe (foreign OTC
            #         ADRs like MRAAY): EVERY endpoint 400s (news AND price).
            # Pre-fix only 404 routed; a 400 fell through to `else: raise` →
            # outer `except Exception` → canonical mapper → HTTP_STATUS
            # FAILED, bypassing the Finnhub fallback below and silently
            # zeroing news for the FDS-uncovered-ADR cohort even when Finnhub
            # had the articles. Symbol normalization does NOT help here
            # (same probe: MOG.A == MOG-A == 404; MRAAY/MOG/MRAA all 400) —
            # FDS simply lacks the symbol. Route 400 + 404 into the empty-
            # response path so the existing fallback runs; let every other
            # status (401/403/429/5xx) propagate unchanged to the mapper.
            if e.status in (400, 404):
                # Remember WHICH signal this was (twelfth cold round): a 404
                # is the primary AFFIRMING "covered, no articles", but a 400
                # means the symbol is outside the universe — the primary said
                # nothing about news existence. The distinction matters only
                # when the Finnhub fallback cannot answer (no API key): an
                # affirmed empty is structural absence; an unverified one is
                # not, and must not reach the exemption as `not_found`.
                primary_denied_coverage = e.status == 400
                response = {"news": []}
            else:
                raise
        # ISS-010: missing-key guard. `response.get("news", [])` masks
        # schema drift as empty → silently falls back to Finnhub. Now an
        # absent top-level key surfaces as SHAPE_MISMATCH explicitly.
        if not isinstance(response, dict):
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=f"news response not dict: {type(response).__name__}",
                source=src,
                retryable=False,
            )
        if "news" not in response:
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=f"news response missing 'news' key (schema drift): keys={list(response.keys())[:5]}",
                source=src,
                retryable=False,
            )
        # ISS-042 (Loop2): drop the `or []` so `{"news": None}` (key
        # present, value malformed) surfaces as SHAPE_MISMATCH instead of
        # silently falling back to Finnhub. `or []` masks the drift,
        # making FD null-value drift indistinguishable from real empty.
        news_items_raw = response["news"]
        if news_items_raw is None or not isinstance(news_items_raw, list):
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(
                    f"news['news'] is {type(news_items_raw).__name__}, "
                    f"expected list (schema drift)"
                ),
                source=src,
                retryable=False,
            )
        news_items = news_items_raw

        if not news_items:
            # ISS-043 (Loop2 backlog): _fetch_news_finnhub now returns
            # (articles, status). Distinguish:
            #   "ok" + non-empty → Finnhub delivered (Finnhub PASSED)
            #   "ok" + empty     → Finnhub agrees zero news (real empty)
            #   "no_api_key"     → fallback unavailable; treat as primary empty
            #   "fallback_error" → Finnhub errored; surface in meta
            fallback_articles, finnhub_status = _fetch_news_finnhub(ticker, limit)
            if fallback_articles:
                latest_date = fallback_articles[0].get("published_at")
                print(
                    f"    Finnhub fallback: {len(fallback_articles)} articles",
                    file=sys.stderr,
                )
                return AdapterResult.passed(
                    data={
                        "articles": fallback_articles,
                        "count": len(fallback_articles),
                        "latest_date": latest_date,
                        "source": "finnhub_fallback",
                    },
                    meta={"source_hint": "fd_news_finnhub_fallback",
                          "finnhub_status": finnhub_status},
                )
            # ISS-043: surface fallback failure mode in error.detail + meta
            # so consumers can tell empty-real from fallback-broken.
            # ISS-165 (Loop20 cycle 1 fresh-session-7): _fetch_news_finnhub
            # now returns specific status strings for HTTP 401/403/429
            # so we can preserve the upstream cause classification
            # instead of collapsing all non-PASSED Finnhub outcomes
            # to UPSTREAM_ERROR.
            if finnhub_status == "unauthorized":
                return AdapterResult.failed(
                    code=ErrorCode.UNAUTHORIZED,
                    detail=(
                        "primary news endpoint returned 0 articles; "
                        "Finnhub fallback rejected with 401/403"
                    ),
                    source=src,
                    retryable=False,
                    data={"articles": [], "count": 0},
                    meta={"finnhub_status": finnhub_status},
                )
            if finnhub_status == "rate_limited":
                return AdapterResult.failed(
                    code=ErrorCode.RATE_LIMIT,
                    detail=(
                        "primary news endpoint returned 0 articles; "
                        "Finnhub fallback rate-limited (429)"
                    ),
                    source=src,
                    retryable=True,
                    data={"articles": [], "count": 0},
                    meta={"finnhub_status": finnhub_status},
                )
            if finnhub_status == "fallback_error":
                return AdapterResult.failed(
                    code=ErrorCode.UPSTREAM_ERROR,
                    detail=(
                        "primary news endpoint returned 0 articles; "
                        "Finnhub fallback errored — see stderr for cause"
                    ),
                    source=src,
                    retryable=True,
                    data={"articles": [], "count": 0},
                    meta={"finnhub_status": finnhub_status},
                )
            # finnhub_status in ("no_api_key", "ok") with empty articles.
            # "ok"+empty is a REAL affirmed empty regardless of the primary's
            # signal; "no_api_key" is only an affirmation when the primary
            # itself affirmed (404 / 200-empty). A 400 (symbol outside the
            # FDS universe) with no Finnhub key means NO source ever looked —
            # `not_found` there would walk straight into assemble's
            # structural-absence exemption claiming "this issuer genuinely
            # has no news". Unverified coverage surfaces as the non-exempt
            # http_status instead (the SIVEF precedent: out-of-universe
            # categories stay gated).
            if primary_denied_coverage and finnhub_status == "no_api_key":
                return AdapterResult.failed(
                    code=ErrorCode.HTTP_STATUS,
                    detail=(
                        "primary news endpoint rejected the symbol (HTTP 400, "
                        "outside FDS universe) and no Finnhub key is "
                        "configured — news coverage is unverified, not absent"
                    ),
                    source=src,
                    retryable=False,
                    upstream_status=400,
                    data={"articles": [], "count": 0},
                    meta={"finnhub_status": finnhub_status},
                )
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail=(
                    f"empty news response; Finnhub fallback={finnhub_status}"
                ),
                source=src,
                data={"articles": [], "count": 0},
                meta={"finnhub_status": finnhub_status},
            )

        v = validate_api_shape(response, FD_NEWS_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)

        articles = []
        for item in news_items:
            # ISS-193 (Loop27 cycle 1 fresh-session-14): normalize
            # `text` to str BEFORE slice. FD_NEWS_SHAPE permits
            # text=None (Optional_(str)), so `item.get("text", "")`
            # returns None when key present with None value, then
            # `None[:500]` raises TypeError → INTERNAL_ERROR. The
            # original `summary or text[:500]` short-circuits when
            # summary is truthy, but when summary is empty/None we
            # hit the text branch and crash. Coerce non-str → "".
            _text = item.get("text")
            _text_str = _text if isinstance(_text, str) else ""
            _summary = item.get("summary")
            _summary_str = _summary if isinstance(_summary, str) else ""
            articles.append({
                "title": item.get("title"),
                "url": item.get("url"),
                "source": item.get("source"),
                "published_at": (
                    item.get("date") or item.get("published_at")
                ),
                "sentiment": item.get("sentiment"),
                "summary": _summary_str or _text_str[:500],
            })

        latest_date = articles[0].get("published_at") if articles else None

        return AdapterResult.passed(
            data={
                "articles": articles,
                "count": len(articles),
                "latest_date": latest_date,
            },
            meta={"source_hint": "fd_news"},
        )
    except Exception as e:
        print(f"[ERROR] News fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Segmented revenues
# ---------------------------------------------------------------------------

def fetch_segmented_revenues(
    ticker: str, limit: int = 5,
) -> AdapterResult:
    """Fetch segmented REVENUE data (by product / geography / business segment).

    2026-06 endpoint migration: `/financials/segmented-revenues` was retired
    (now HTTP 404) and the data moved to `/financials/segments`, which returns
    a nested per-period shape:

        {"segmented_financials": [{
            "ticker", "report_period", "fiscal_period", "period", "currency",
            "income_statement": {
                "revenue":          {"product"|"geography"|"segment": [{label,value}]},
                "operating_income": {"segment": [{label,value}]}}}]}

    We flatten the `income_statement.revenue.<dim>` block to one denormalized
    row per (period, dimension, label) so the numeric `value` sits at row top
    level — exactly the list-of-rows shape `emit_with_numeric_coerce` coerces —
    and the downstream score-fundamental agent filters by `dimension`
    (product/geography/segment) to compute a revenue mix. `currency` is carried
    per row (NOT assumed USD) for non-USD ADRs.

    We deliberately emit ONLY the `revenue` statement, NOT `operating_income`:
    the artifact key (`segmented_revenues`) and the sole consumer
    (prompts/score-fundamental.md — revenue mix) are revenue-only, and the
    `operating_income.segment` rows share labels with `revenue.segment`
    (e.g. "Americas" appears in both with different values), which would let a
    revenue-mix calculation double-count or mix profit into a revenue %.
    (Codex review 2026-06, producer-consumer finding.) No consumer reads
    operating-income-by-segment today; add a separate artifact key if one does.
    """
    src = "financial_datasets.fetch_segmented_revenues"
    try:
        # ISS-027: urlencode all params.
        url = f"{BASE_URL}/financials/segments?" + urllib.parse.urlencode({
            "ticker": ticker, "period": "annual", "limit": limit,
        })
        response = _make_request(url)
        v = validate_api_shape(response, FD_SEGMENTED_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        periods = response.get("segmented_financials", [])

        # Flatten nested income_statement.revenue.<dim>[].{label,value} into
        # denormalized rows. Skip unlabeled rows fail-closed (rules/
        # producer-consumer.md #4 — never fabricate a segment label).
        segments = []
        for block in periods:
            if not isinstance(block, dict):
                continue
            base = {
                "ticker": block.get("ticker"),
                "report_period": block.get("report_period"),
                "fiscal_period": block.get("fiscal_period"),
                "period": block.get("period"),
                # Normalize per repo currency convention (DL3a §2) — the only
                # currency signal on these rows for non-USD ADRs; raw passthrough
                # would let " jpy "/case drift into the artifact.
                "currency": normalize_currency(block.get("currency")),
            }
            income = block.get("income_statement") or {}
            if not isinstance(income, dict):
                continue
            revenue = income.get("revenue") or {}
            if not isinstance(revenue, dict):
                continue
            for dimension, items in revenue.items():
                # Only emit consumer-known dimensions (see
                # _SEGMENTED_REVENUE_DIMENSIONS) so an unknown rollup can't
                # produce a hollow PASSED with no usable mix.
                if dimension not in _SEGMENTED_REVENUE_DIMENSIONS:
                    continue
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    label = item.get("label")
                    if not isinstance(label, str) or not label.strip():
                        continue
                    segments.append({
                        **base,
                        "dimension": dimension,
                        "label": label,
                        "value": item.get("value"),
                    })

        # ISS-105 + ISS-185: per-row numeric `value` field. The denormalized
        # row shape means emit_with_numeric_coerce's list-of-rows branch
        # handles bool/NaN/Inf (deep) + string-drift coercion at `value`.
        segments = emit_with_numeric_coerce(
            segments, numeric_fields=_SEGMENTED_NUMERIC_FIELDS,
        )

        # Fail closed when NO row carries a usable POSITIVE numeric value
        # (rules/producer-consumer.md #4): a labels-only / all-coerced-to-None
        # / all-zero / all-negative feed cannot yield a revenue mix (zero
        # denominator / nonsensical share). Revenue segments are definitionally
        # non-negative, so we require at least one strictly-positive value.
        # Returning NOT_FOUND (not a hollow PASSED) lets fetch.py promote to the
        # filing-revenue-notes fallback, which only triggers on status ==
        # FAILED. (Codex review 2026-06, silent-pass finding.) bool is already
        # coerced to None by emit_with_numeric_coerce above; the isinstance(bool)
        # guard is belt-and-suspenders.
        if not any(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
            for v in (r.get("value") for r in segments)
        ):
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="no usable (positive) revenue segment values in segmented_financials",
                source=src,
                data={"segments": [], "periods": 0},
            )

        return AdapterResult.passed(
            data={
                "segments": segments,
                "periods": len(periods),
            },
            meta={"source_hint": "fd_segmented"},
        )
    except Exception as e:
        print(
            f"[ERROR] Segmented revenues fetch failed: {type(e).__name__}: {e}", file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Insider trades
# ---------------------------------------------------------------------------

# Newest trades kept in the file: 1,564 rows (CRWD) are ~700 KB, and agents
# read it. The summary covers every row fetched.
_INSIDER_ROWS_KEPT = 50
# People buying on one date at one price: TSM's monthly employee plan has 28-31,
# share offerings 10 and 19 (ZION, HBAN); 24 other tickers never pass 6.
_PLAN_PURCHASE_PEOPLE = 10


def insider_window_start(as_of: str, months: int = 6) -> str:
    """The date `months` calendar months before `as_of`, inside the window."""
    import calendar
    import datetime as _dt
    end = _dt.date.fromisoformat(as_of)
    years, month0 = divmod(end.year * 12 + end.month - 1 - months, 12)
    day = min(end.day, calendar.monthrange(years, month0 + 1)[1])
    return _dt.date(years, month0 + 1, day).isoformat()


def filings_pass(filing_dates: list, start: str) -> bool:
    """True when a newest-first run of filings goes back past `start`. A trade is
    filed on or after its date, so what follows holds no trade in the window. A
    date that is not one, or a run out of order, proves nothing."""
    return (bool(filing_dates) and len(_iso_dates(filing_dates)) == len(filing_dates)
            and filing_dates == sorted(filing_dates, reverse=True)
            and filing_dates[-1] < start)


def _insider_direction(t: Dict) -> str:
    """Trade DIRECTION comes from transaction_type, NOT the sign of
    transaction_shares: FD returns a positive MAGNITUDE for sales (MU 20260522:
    50 open-market sales scored as 50 buys, net_shares +48090). Anchored on
    "open market" so the "exercise-price" substring in "Tax or exercise-price
    share withholding" cannot trap a disposal into a buy. Routine comp (grants,
    option exercises, tax withholding, gifts) is "other", never silently a buy
    (rules/producer-consumer.md #4)."""
    tt = (t.get("transaction_type") or "").strip().lower()
    if "open market" in tt:
        if "purchase" in tt or "bought" in tt or "buy" in tt:
            return "buy"
        if "sale" in tt or "sold" in tt or "sell" in tt:
            return "sell"
    return "other"


def _insider_shares(t: Dict) -> float:
    """Magnitude only (a minority of sales are signed); 0 when there is none."""
    import math
    v = t.get("transaction_shares")
    # ISS-141 (Loop12 cycle 1): is_bool_like covers numpy.bool_.
    if v is None or is_bool_like(v):
        return 0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    return abs(f) if math.isfinite(f) else 0  # ISS-053: no inf in the totals


def _insider_days(t: Dict, as_of: str) -> tuple:
    """(trade day, filing day), None for a date that is not one. A trade is filed
    on or after its day: a later trade day is a typing error, not a date."""
    day, filed = ((_iso_dates([t.get(k)]) or [None])[0]
                  for k in ("transaction_date", "filing_date"))
    return (day if day and day <= (filed or as_of) else None), filed


def insider_payload(rows: list, as_of: str, *, source: str, requested: int,
                    truncated, reached: bool) -> Dict:
    """`04_insider_data` of either source: the newest rows, the net of the six
    months up to `as_of` over ALL rows, and whether those months are whole.

    `reached`: the feed was read back past the window's start, or holds no older
    row. A row filed after `as_of` was not known on that date and is left out.
    """
    start = insider_window_start(as_of)
    # Sanitize first, so the totals and the emitted rows agree (ISS-220 4.27).
    rows = emit_with_numeric_coerce(
        [t for t in rows if not any(f > as_of for f in _iso_dates([t.get("filing_date")]))],
        numeric_fields=_INSIDER_NUMERIC_FIELDS)
    window = [t for t in rows
              if start <= (_insider_days(t, as_of)[0] or "") <= as_of]
    buys = [t for t in window if _insider_direction(t) == "buy"]
    sells = [t for t in window if _insider_direction(t) == "sell"]

    # A purchase many people make on one day at one price is an employee plan
    # or an offering, not ten decisions.
    people: Dict = {}

    def lot(t):
        return t["transaction_date"], t.get("transaction_price_per_share")

    for t in buys:
        name = t.get("name")
        if (lot(t)[1] or 0) > 0 and name is not None and name.strip():
            people.setdefault(lot(t), set()).add(name.strip())
    plan = [t for t in buys if len(people.get(lot(t), ())) >= _PLAN_PURCHASE_PEOPLE]
    buys = [t for t in buys if len(people.get(lot(t), ())) < _PLAN_PURCHASE_PEOPLE]
    bought = sum(_insider_shares(t) for t in buys)
    sold = sum(_insider_shares(t) for t in sells)

    # A row that may be in the window could turn the net when it has no type, or
    # is a purchase or sale without a date or a share count. The trade date
    # places a row; without one, a filing before the window opened does.
    open_rows = any(
        (start <= day <= as_of if day else not (filed and filed < start))
        and (not (t.get("transaction_type") or "").strip()
             or _insider_direction(t) != "other" and not (day and _insider_shares(t)))
        for t in rows
        for day, filed in [_insider_days(t, as_of)])
    latest_filing = max(_iso_dates(t.get("filing_date") for t in rows), default=None)
    # Every filer files yearly at least (director grants): a feed silent for a
    # year has stopped (FDS holds no GOOG filing after 2023-02).
    year_ago = insider_window_start(as_of, 12)
    dates = [day for t in rows if (day := _insider_days(t, as_of)[0])]
    return {
        "trades": rows[:_INSIDER_ROWS_KEPT],
        "count": len(rows[:_INSIDER_ROWS_KEPT]),
        "summary": {
            "buy_count": len(buys),
            "sell_count": len(sells),
            "total_shares_bought": bought,
            "total_shares_sold": sold,
            "net_shares": bought - sold,
            "other_count": len(window) - len(buys) - len(sells) - len(plan),
            "plan_purchase_count": len(plan),
            "plan_shares_bought": sum(_insider_shares(t) for t in plan),
            "direction_basis": "open_market_transaction_type",
        },
        "coverage": {
            "source": source,
            "window_start": start,
            "window_end": as_of,
            "six_months_complete": bool(
                reached and not open_rows
                and latest_filing is not None and latest_filing >= year_ago),
            "rows_requested": requested,
            "rows_returned": len(rows),
            "rows_with_valid_date": len(dates),
            "earliest_transaction_date": min(dates, default=None),
            "latest_transaction_date": max(dates, default=None),
            "latest_filing_date": latest_filing,
            "truncated": truncated,
        },
    }


def fetch_insider_data(ticker: str, limit: int = 50, *, as_of: str = "") -> AdapterResult:
    """Fetch insider trading data. `as_of` is the run's date (default today)."""
    import datetime as _dt
    src = "financial_datasets.fetch_insider_data"
    try:
        as_of = as_of or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
        # ISS-027: urlencode all params.
        url = f"{BASE_URL}/insider-trades?" + urllib.parse.urlencode({
            "ticker": ticker, "limit": limit,
        })
        response, truncated, page_error = _fd_get_paged(
            url, "insider_trades", limit)
        v = validate_api_shape(response, FD_INSIDER_SHAPE)
        if not v.ok:
            if truncated:
                return AdapterResult.failed_from_child(
                    AdapterResult.failed_from_shape(v, source=src).error,
                    source=src, meta={"truncated": truncated})
            return AdapterResult.failed_from_shape(v, source=src)
        trades = response.get("insider_trades", [])
        # Identity binding, as for statements: a page carrying another
        # issuer's trades must not be summed under this name.
        for _t in trades:
            _rt = _t.get("ticker") if isinstance(_t, dict) else None
            if _identity_mismatch(_rt, ticker):
                return AdapterResult.failed(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=(f"response identity mismatch: requested {ticker}, "
                            f"insider trade carries {_rt}"),
                    source=src, retryable=False,
                    meta={"truncated": truncated} if truncated else None,
                )

        if not trades:
            if page_error is not None:
                # An empty first page that still linked onward, then a
                # failing page: the cause is the failure, not "no trades".
                child = adapter_error_from_exception(page_error, source=src).error
                # No `data`: an empty summary reads as a neutral feed; a
                # failed fetch must read as unknown.
                return AdapterResult.failed_from_child(
                    child, source=src,
                    meta={"truncated": truncated} if truncated else None)
            if truncated == "confirmed":
                return AdapterResult.failed(
                    code=ErrorCode.UPSTREAM_ERROR,
                    detail=("empty insider_trades page with next_page_url "
                            "still set when paging stopped"),
                    source=src, retryable=True,
                    meta={"truncated": truncated})
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty insider_trades list",
                source=src,
                # No `data`: an empty summary reads as a neutral feed.
            )

        data = insider_payload(
            trades, as_of, source="financial_datasets", requested=limit,
            truncated=truncated,
            reached=(truncated is None and len(trades) < limit
                     or filings_pass([t["filing_date"] for t in trades],
                                     insider_window_start(as_of))))
        if truncated is None:
            return AdapterResult.passed(data=data, meta={"source_hint": "fd_insider"})
        # insider is AUXILIARY: PARTIAL demotes only the disclosure-level
        # top status and never enters degraded_categories (assemble.py), so
        # it marks the short window without vetoing anything.
        detail = (f"returned {len(trades)} of {limit} requested trades; "
                  + ("paging stopped with next_page_url still set"
                     if truncated == "confirmed" else
                     "whole 10-row pages and no next_page_url"))
        meta = {"source_hint": "fd_insider", "truncated": truncated}
        if page_error is not None:
            child = adapter_error_from_exception(page_error, source=src).error
            return AdapterResult.partial_from_child(
                child, data=data, source=src,
                detail=f"{detail}: {child.detail}", meta=meta)
        return AdapterResult.partial(
            data=data, meta=meta,
            error=AdapterError(code=ErrorCode.UPSTREAM_ERROR, detail=detail,
                               source=src, retryable=True),
        )
    except Exception as e:
        print(f"[ERROR] Insider trades fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Analyst estimates
# ---------------------------------------------------------------------------

def fetch_analyst_estimates(
    ticker: str, period: str = "quarterly", limit: int = 10,
) -> AdapterResult:
    """Fetch analyst consensus estimates (EPS + revenue)."""
    src = "financial_datasets.fetch_analyst_estimates"
    try:
        # ISS-027: urlencode — period is caller-supplied str (could in theory
        # come from less-trusted input), so urlencode is genuine defense.
        url = f"{BASE_URL}/analyst-estimates?" + urllib.parse.urlencode({
            "ticker": ticker, "period": period, "limit": limit,
        })
        response = _make_request(url)
        v = validate_api_shape(response, FD_ANALYST_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        estimates = response.get("analyst_estimates", [])
        # Identity binding (forty-first-round preemption of the fortieth's
        # principle): a row carrying a DIFFERENT ticker is a cross-wired
        # answer. Enforced only where the field is present.
        for _r in (estimates if isinstance(estimates, list) else ()):
            _rt = _r.get("ticker") if isinstance(_r, dict) else None
            if _identity_mismatch(_rt, ticker):
                return AdapterResult.failed(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=(f"response identity mismatch: requested {ticker}, "
                            f"estimate row carries {_rt}"),
                    source=src, retryable=False,
                )
        if not estimates:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty analyst_estimates list",
                source=src,
                data={"estimates": [], "count": 0},
            )
        # ISS-085/095/158: bool drift + numeric string drift coerced
        # via _emit_with_numeric_coerce (handles list-of-rows case).
        return AdapterResult.passed(
            data={
                "estimates": emit_with_numeric_coerce(
                    estimates, numeric_fields=_ANALYST_NUMERIC_FIELDS,
                ),
                "count": len(estimates),
                "period": period,
            },
            meta={"source_hint": "fd_analyst"},
        )
    except Exception as e:
        print(
            f"[ERROR] Analyst estimates fetch failed: {type(e).__name__}: {e}", file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Earnings
# ---------------------------------------------------------------------------

def fetch_earnings_snapshot(ticker: str) -> AdapterResult:
    """Fetch latest earnings snapshot (actual vs estimated, surprise)."""
    src = "financial_datasets.fetch_earnings_snapshot"
    try:
        safe_ticker = urllib.parse.quote(ticker, safe='')
        url = f"{BASE_URL}/earnings?ticker={safe_ticker}"
        response = _make_request(url)
        v = validate_api_shape(response, FD_EARNINGS_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        earnings = response.get("earnings")
        if not earnings:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="earnings field missing or empty",
                source=src,
            )
        # 2026-05 shape regression: API changed from a single dict to a
        # list of row dicts (FD_EARNINGS_SHAPE updated to Optional_(list)).
        # Extract the first USABLE row so all downstream dict-handling
        # consumers are unaffected. Twenty-ninth round: a blind rows[0] let
        # a corrupt leading element ({} / a string) hide a valid later row
        # — the filter/slice-before-gate ordering bug, fourth sighting —
        # and the resulting not_found was then exempted as structural
        # absence. Rows-present-but-none-usable is DRIFT, not absence:
        # SHAPE_MISMATCH (which gates), never not_found (which the
        # exemption reads as "the issuer has no earnings history").
        if isinstance(earnings, list):
            _had_rows = bool(earnings)
            earnings = next(
                (r for r in earnings if isinstance(r, dict) and r), None)
            if earnings is None and _had_rows:
                return AdapterResult.failed(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail="earnings list has rows but none is a usable dict",
                    source=src,
                    retryable=False,
                )
        if not earnings:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="earnings list was empty",
                source=src,
            )
        _row_ticker = earnings.get("ticker")
        if _identity_mismatch(_row_ticker, ticker):
            # Identity binding (forty-first-round preemption).
            return AdapterResult.failed(
                code=ErrorCode.SHAPE_MISMATCH,
                detail=(f"response identity mismatch: requested {ticker}, "
                        f"earnings row carries {_row_ticker}"),
                source=src, retryable=False,
            )
        # DL3a §2 invariant 3 — pre-emit currency normalization. emit_with_
        # numeric_coerce only sanitizes numerics; the `currency` field would
        # otherwise pass through raw (lowercase / padded / unsupported ISO).
        # Copy-on-write so we don't mutate the input dict shared with caller.
        earnings = {
            **earnings,
            "currency": normalize_currency(earnings.get("currency")) or "UNKNOWN",
        }
        # See derive_surprise_percents: the provider's single `surprise_pct`
        # is the EPS surprise but is emitted amid the revenue keys. Add the
        # explicitly-named pair here, at the same emit boundary the FMP
        # fallback uses, so both paths carry the same contract.
        earnings = derive_surprise_percents(earnings)
        # ISS-085/095/166: bool drift + numeric string drift coerced
        # via _emit_with_numeric_coerce (single-dict case).
        return AdapterResult.passed(
            data=emit_with_numeric_coerce(
                earnings, numeric_fields=_EARNINGS_NUMERIC_FIELDS,
            ),
            meta={"source_hint": "fd_earnings"},
        )
    except Exception as e:
        print(
            f"[ERROR] Earnings snapshot fetch failed: {type(e).__name__}: {e}", file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Institutional ownership
# ---------------------------------------------------------------------------

def fetch_institutional_ownership(
    ticker: str, limit: int = 20,
) -> AdapterResult:
    """Fetch institutional ownership (13F holdings).

    2026-07-26 endpoint migration: `/institutional-ownership` was retired and
    now answers HTTP 410 — "the institutional-ownership API has been
    deprecated. Please use the improved institutional-holdings API instead" —
    so this category had been failing outright on every run. The replacement
    returns the same list-of-13F-rows shape under `institutional_holdings`,
    with renamed columns: `investor` -> `filer_name`,
    `market_value` -> `value_usd`, `price` -> `reported_price`,
    `security_type` -> `title_of_class` (plus new `cusip` / `filing_date` /
    `form_type` / `accession_number` / `filer_cik` / `put_call`). Rows pass
    through as-is: no consumer reads the per-row field names
    (`prompts/evaluate-events.md` treats `08_institutional.json` as a 13F
    blob), so they are NOT remapped onto the retired vocabulary.
    """
    src = "financial_datasets.fetch_institutional_ownership"
    try:
        # ISS-027: urlencode for defense-in-depth.
        base_params = {"ticker": ticker, "limit": limit}
        url = f"{BASE_URL}/institutional-holdings?" + urllib.parse.urlencode(base_params)
        response = _make_request(url)
        v = validate_api_shape(response, FD_INST_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        holdings = response.get("institutional_holdings", [])
        # Identity binding (forty-first-round preemption): 13F rows carry a
        # per-row `ticker`; a cross-wired answer must not become this
        # issuer's ownership picture. Enforced only where present.
        for _r in (holdings if isinstance(holdings, list) else ()):
            _rt = _r.get("ticker") if isinstance(_r, dict) else None
            if _identity_mismatch(_rt, ticker):
                return AdapterResult.failed(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=(f"response identity mismatch: requested {ticker}, "
                            f"13F row carries {_rt}"),
                    source=src, retryable=False,
                )

        # Vintage hygiene — WITHOUT pinning to a single period.
        #
        # This endpoint returns the latest filing PER FILER CIK. An earlier fix
        # here re-queried pinned to `max(report_period)` to restore what looked
        # like the retired endpoint's single-vintage panel. That was wrong, and
        # measurably so: 13F filings trickle in across a 45-day window, so the
        # NEWEST period contains only the early filers. Live 2026-07 —
        #   VELO: newest period held 2 of 20 rows; pinning kept 256,060 shares
        #         of 5,359,046 (5%) and replaced top holder AWM (1,978,282)
        #         with PFG (74,983), a 26x understatement.
        #   AAPL: pinning dropped VANGUARD (1.42B shares) — the largest holder
        #         — because it had filed one quarter earlier.
        # Any single-period pin discards whoever has not filed yet, which
        # skews hardest toward the biggest, slowest filers. Latest-per-filer is
        # the better panel; a snapshot cannot express flow either way.
        #
        # What DOES need removing is genuinely defunct filers: an entity that
        # stopped filing keeps its stale row forever, and can double-count a
        # holder that re-registered under a new CIK (BlackRock appeared at both
        # 0001364742 @2024-06-30 and 0002012383 @2026-03-31, together ~13.9% of
        # AAPL's float against a true ~7.3%). One year behind the newest period
        # is well past normal filing lag, so anything older is dropped.
        _periods = sorted(
            {r.get("report_period") for r in holdings
             if isinstance(r, dict) and isinstance(r.get("report_period"), str)}
        )
        _dropped_stale = 0
        _stale_cutoff_applied = False
        if _periods:
            _newest = _periods[-1]
            try:
                _cutoff = (datetime.strptime(_newest, "%Y-%m-%d")
                           - timedelta(days=365)).strftime("%Y-%m-%d")
            except ValueError:
                # Do NOT silently continue: skipping the prune here is exactly
                # the double-count this block exists to prevent, and a PASSED
                # envelope would carry no trace of it. Record it instead.
                _cutoff = None
            if _cutoff:
                _before = len(holdings)
                holdings = [
                    r for r in holdings
                    if not (isinstance(r, dict)
                            and isinstance(r.get("report_period"), str)
                            and r["report_period"] < _cutoff)
                ]
                _dropped_stale = _before - len(holdings)
                _stale_cutoff_applied = True
                _periods = sorted(
                    {r.get("report_period") for r in holdings
                     if isinstance(r, dict) and isinstance(r.get("report_period"), str)}
                )

        # Fail closed on an empty panel.
        #
        # The retired endpoint's producer returned NOT_FOUND here and the
        # migration dropped it, so a ticker with no 13F coverage began
        # returning PASSED with `holdings: []` — and, worse, an affirmative
        # `single_vintage: true`, which the events prompt reads as "rows come
        # from one quarter" rather than "there are no rows". `institutional`
        # only downgrades the run on FAILED/PARTIAL, so 00_validation.json
        # reported PASSED overall and the operator got no signal. An absent
        # sentiment feed must read as absent (rules/producer-consumer.md #4),
        # never as present-but-quiet. This also covers the case where the
        # stale-row prune above emptied the panel.
        if not holdings:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail=(
                    "empty institutional_holdings list"
                    if not _dropped_stale
                    else f"all {_dropped_stale} institutional_holdings rows were "
                         f"older than one year behind {_periods[-1] if _periods else 'the newest period'}"
                ),
                source=src,
                data={"holdings": [], "count": 0, "row_count": 0,
                      "holder_count": 0, "report_periods": [],
                      "dropped_stale_rows": _dropped_stale},
            )

        # Restore the canonical row vocabulary the retired endpoint used.
        #
        # The migration renamed four columns and this was adjudicated as safe
        # because no *code* reads them. That reasoning does not hold: the
        # consumer is an LLM reading the JSON (prompts/evaluate-events.md), and
        # a stored artifact proves it read them by name —
        # reports/ONDS/20260527/events.json says "296,822 common shares + 2,500
        # call-option shares", which is `security_type: common_stock /
        # call_option`. Grepping code can never establish that an LLM consumer
        # does not read a field.
        #
        # `security_type` is reconstructed from `put_call`, which is load-
        # bearing: live ONDS returns 5 of 20 rows as option positions (Citadel
        # Call 11.9M, Jane Street Put 10.6M, ...) that are otherwise
        # indistinguishable from common stock, so a naive sum of `shares`
        # counts ~43M option-underlying shares as equity.
        for _row in holdings:
            if not isinstance(_row, dict):
                continue
            _pc = str(_row.get("put_call") or "").strip().lower()
            _row.setdefault("investor", _row.get("filer_name"))
            _row.setdefault("market_value", _row.get("value_usd"))
            _row.setdefault("price", _row.get("reported_price"))
            # `common_stock` is ASSERTED only when the class label says so.
            # 13F info tables carry non-equity lines that leave `putCall`
            # blank — convertible notes, preferred, warrants, units — told
            # apart only by `title_of_class`. Defaulting those to
            # `common_stock` would be a fabricated fact, and the events prompt
            # now tells the agent it may sum `shares` across common rows, so
            # the fabrication lands straight in an equity-ownership total.
            # Detect NON-equity, do not whitelist equity. `title_of_class` is
            # free text and every filer spells common stock differently — a
            # first real run turned up COM, COMM STK, COMMON and Goldman's CMN
            # in one 20-row panel. A whitelist mislabelled CMN as `other`,
            # which the prompt rule then excludes from equity totals: that one
            # row was 91,755,375 shares / $23.3B. The non-equity vocabulary is
            # the bounded, distinctive side (NOTE / PFD / WARRANT / ...), so
            # match on that and let anything unmatched stay common stock.
            _tc = str(_row.get("title_of_class") or "").strip().upper()
            if _pc == "call":
                _sec = "call_option"
            elif _pc == "put":
                _sec = "put_option"
            elif any(k in _tc for k in _NON_EQUITY_CLASS_MARKERS):
                _sec = "other"
            else:
                _sec = "common_stock"
            _row.setdefault("security_type", _sec)

        _ciks = [r.get("filer_cik") for r in holdings if isinstance(r, dict)]
        _cik_missing = sum(1 for c in _ciks if not (isinstance(c, str) and c.strip()))
        _holder_count = (
            len({c for c in _ciks if isinstance(c, str) and c.strip()})
            if _cik_missing < len(_ciks) else None
        )

        # ISS-085/095/163: bool drift + numeric string drift coerced
        # via _emit_with_numeric_coerce (list-of-rows case).
        return AdapterResult.passed(
            data={
                "holdings": emit_with_numeric_coerce(
                    holdings, numeric_fields=_INSTITUTIONAL_NUMERIC_FIELDS,
                ),
                # `count` is retained for compatibility but counts SECURITY
                # LINES, not holders — one filer can file common + call + put.
                "count": len(holdings),
                "row_count": len(holdings),
                # Distinct filers. `None` means the column was not usable at
                # all — never conflate that with a real 0, and never let a
                # partially-populated column silently understate the count
                # (evaluate-events.md tells the agent to report this number).
                "holder_count": _holder_count,
                "holder_count_partial": _cik_missing > 0,
                "ticker": response.get("ticker", ticker),
                # Coverage metadata. Rows are each filer's LATEST filing, so
                # periods differ; a flow direction cannot be inferred from one
                # snapshot regardless.
                "latest_report_period": _periods[-1] if _periods else None,
                "report_periods": _periods,
                "single_vintage": len(_periods) <= 1,
                # The prune runs client-side on a server-truncated top-N, so a
                # dropped stale row SHRINKS the panel rather than being
                # replaced by the next live filer. Say so, or `count` reads as
                # the full panel and ownership totals come out understated.
                "dropped_stale_rows": _dropped_stale,
                "stale_cutoff_applied": _stale_cutoff_applied,
            },
            meta={"source_hint": "fd_institutional"},
        )
    except Exception as e:
        print(
            f"[ERROR] Institutional ownership fetch failed: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)


# ---------------------------------------------------------------------------
# Macro interest rates
# ---------------------------------------------------------------------------

# FDS documents the FED `rate` as "the midpoint of the target range" (a
# 3.75-4.00% range is returned as 3.875; docs.financialdatasets.ai/api/
# macro/interest-rates/snapshot.md). Unlabelled, 4.125 reads as a bound
# (feedback 2026-12-11 MSFT). Other banks' basis is undocumented: no label.
_RATE_BASIS_BY_BANK = {"FED": "target_range_midpoint"}


def _label_rate_basis(rows: list) -> list:
    for r in rows:
        if (isinstance(r, dict) and isinstance(r.get("bank"), str)
                and r["bank"] in _RATE_BASIS_BY_BANK):
            r["rate_basis"] = _RATE_BASIS_BY_BANK[r["bank"]]
    return rows


def fetch_interest_rates_snapshot() -> AdapterResult:
    """Fetch current interest rates from all major central banks."""
    src = "financial_datasets.fetch_interest_rates_snapshot"
    try:
        url = f"{BASE_URL}/macro/interest-rates/snapshot"
        response = _make_request(url)
        v = validate_api_shape(response, FD_RATES_SNAPSHOT_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        rates = response.get("interest_rates", [])
        if not rates:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty interest_rates list",
                source=src,
                data={"rates": []},
            )
        sanitized_rates = _label_rate_basis([
            sanitize_dict_numerics(r, coerce_bool=True) for r in rates
        ])
        return AdapterResult.passed(
            data={"rates": sanitized_rates},
            meta={"source_hint": "fd_rates_snapshot"},
        )
    except Exception as e:
        print(
            f"[ERROR] Interest rates snapshot fetch failed: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)


def fetch_interest_rates_historical(
    bank: str = "FED", start_date: str = None,
) -> AdapterResult:
    """Fetch historical interest rates for a central bank."""
    src = "financial_datasets.fetch_interest_rates_historical"
    try:
        # ISS-020: URL-encode `bank` and `start_date` query params. Pre-fix
        # f-string interpolation allowed `bank="FED&debug=1"` to inject
        # extra params. Sibling FD adapters all url-encode their params;
        # this brings the historical-rates path in line.
        params = {"bank": bank}
        if start_date:
            params["start_date"] = start_date
        url = f"{BASE_URL}/macro/interest-rates?{urllib.parse.urlencode(params)}"
        response = _make_request(url)
        v = validate_api_shape(response, FD_RATES_HIST_SHAPE)
        if not v.ok:
            return AdapterResult.failed_from_shape(v, source=src)
        rates = response.get("interest_rates", [])
        if not rates:
            return AdapterResult.failed(
                code=ErrorCode.NOT_FOUND,
                detail="empty interest_rates list",
                source=src,
                data={"rates": [], "bank": bank},
            )
        sanitized_rates = _label_rate_basis([
            sanitize_dict_numerics(r, coerce_bool=True) for r in rates
        ])
        # One row per calendar day, paged at 10 with no limit parameter
        # (docs: /api/macro/interest-rates/historical.md). Only page one is
        # read -- nothing consumes the series -- so the window it actually
        # spans is stated beside the request (MSFT 20261210: 10 days for a
        # two-year request, under a name that read as a policy history).
        _dates = _iso_dates(r.get("date") for r in sanitized_rates
                            if isinstance(r, dict))
        return AdapterResult.passed(
            data={
                "rates": sanitized_rates,
                "bank": bank,
                "count": len(sanitized_rates),
                "coverage": {
                    "observation": "daily",
                    "requested_start_date": start_date,
                    "earliest_date": min(_dates) if _dates else None,
                    "latest_date": max(_dates) if _dates else None,
                    "rows": len(sanitized_rates),
                    "more_available": bool(response.get("next_page_url")),
                },
            },
            meta={"source_hint": "fd_rates_historical"},
        )
    except Exception as e:
        print(
            f"[ERROR] Interest rates historical fetch failed: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return adapter_error_from_exception(e, source=src)
