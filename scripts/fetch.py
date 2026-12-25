"""Comprehensive data fetch orchestrator for v7.

CLI entrypoint that fetches all data categories (A-K + macro), runs
validations, detects ADR/growth-stock modes, and writes output files.

Migrated from v6.5 pipeline/fetch.py with cross-platform fixes:
- pathlib.Path for all file operations
- explicit encoding="utf-8" on all I/O
- ensure_ascii=False on JSON writes
- no hardcoded venv paths (uses direct function imports)
- no subprocess calls (ADR detection is a direct function call)

CLI:
    python3 scripts/fetch.py -t AAPL -o /tmp/out [--system-date 2026-03-22] [-v]
"""

import argparse
import copy
import json
import math
import os
import sys
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Literal, Optional, Tuple

# ---------------------------------------------------------------------------
# Ensure the project root (parent of scripts/) is on sys.path so that
# ``python3 scripts/fetch.py`` works standalone.
# ---------------------------------------------------------------------------
_project_root = str(Path(__file__).resolve().parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from scripts.constants import (
    BASE_URL,
    CATEGORIES,
    KNOWN_ADR_CLASSIFICATIONS,
    MIN_FILING_ITEM_CHARS,
    REQUIRED_10K_ITEMS,
    REQUIRED_10Q_ITEMS,
)
from scripts.cli_utils import write_output as _cli_write_output
from scripts.corporate_actions import (
    SHARE_BASIS_UNVERIFIED,
    SHARE_COUNT_BELOW_COMPANY_CAP,
    _BALANCE_SHARE_KEYS,
    build_split_record,
    latest_share_row,
    share_basis_verdict,
    splits_after,
)
from scripts.cli_utils import write_text_atomic as _cli_write_text_atomic
from scripts.cli_utils import (
    promote_segmented_on_filing_notes,
    revenue_notes_availability,
)
from scripts.sources.yfinance_guard import yfinance_call
from scripts.sources.yahoo_finance import YfinanceFallbackOutcome
from scripts.sources.adapter_result import (
    AdapterResult,
    AdapterError,
    ErrorCode,
    adapter_error_from_exception,
)
from scripts.sources.api_shapes import _is_valid_yyyy_mm_dd


# ---------------------------------------------------------------------------
# Allowlist for --categories CLI arg (DL7 #2 — fail-open-silent-category-gating).
# ---------------------------------------------------------------------------
# Each value is a prefix string that `_should_fetch(cat_prefix)` (defined in
# main()) dispatches on. Unknown values used to silently fetch nothing,
# producing an empty report with no error indication. The argparse handler
# rejects any unknown value with exit code 2 (configuration error) BEFORE
# any category-gated work begins.
#
# Source of truth: every literal passed to `_should_fetch(...)` in this file.
# When adding a new dispatch site, add the prefix here in the same commit.
#
# Note: `00_validation` is ALWAYS written (not gated) and `adr_profile` /
# `indicators` are downstream artifacts produced outside `--categories`
# control, so they are intentionally NOT in this set.
KNOWN_CATEGORIES: frozenset = frozenset({
    "01_price_data",
    "02_financial_data",
    "03_company_news",
    "04_insider_data",
    "05_filing",           # bare prefix (used by the filing-family any() gate)
    "05_filing_summary",
    "05_filing_content",
    "06_analyst_estimates",
    "07_earnings",
    "08_institutional",
    "09_macro_rates",
})


# ---------------------------------------------------------------------------
# parse_args
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    """Parse CLI arguments for the comprehensive data fetcher."""
    parser = argparse.ArgumentParser(
        description="Comprehensive Data Fetcher (v7 modular pipeline)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--ticker", "-t", required=True, help="Stock ticker symbol"
    )
    parser.add_argument(
        "--output-dir", "-o", required=True, help="Output directory"
    )
    parser.add_argument(
        "--system-date",
        help="Override system date (YYYY-MM-DD format)",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Verbose output"
    )
    parser.add_argument(
        "--categories",
        default=None,
        help=(
            "Comma-separated category prefixes to fetch (e.g. "
            "'01_price_data,03_company_news'). Default: all."
        ),
    )
    parser.add_argument(
        "--news-limit",
        type=int,
        default=10,
        help=(
            "Per-request news article limit. Default 10 for compatibility "
            "with pre-delta full runs. Probe-mode callers should pass 100."
        ),
    )
    parser.add_argument(
        "--tier-decided",
        choices=["probe", "full", "partial", "no_op"],
        default=None,
        help=(
            "The tier this fetch supports. 'probe' is for the first phase "
            "before classifier runs (fetch-only, no commit semantics); "
            "'full'/'partial'/'no_op' are terminal values written to "
            "00_validation.json for the assembler."
        ),
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# save_json / save_text
# ---------------------------------------------------------------------------

def save_json(data: Dict, path: Path) -> None:
    """Atomic JSON write via cli_utils.write_output (temp + os.replace).

    Previously non-atomic; a crash between writing 00_validation.json and
    later 02_*/05_* files could leave downstream reading a 'success' flag
    while business data was half-written.
    """
    _cli_write_output(data, str(path))


def _dir_state(output_dir: Path) -> Dict[str, tuple]:
    """`{name: (inode, mtime_ns, size)}` for each file directly in output_dir.

    Diffed across a run to report the files it actually wrote, whichever
    module wrote them (adr_profile.json comes from the ADR resolver). The
    atomic writers replace via a temp file, so a rewrite changes the inode
    even when content and size do not.
    """
    state: Dict[str, tuple] = {}
    try:
        entries = list(output_dir.iterdir())
    except OSError:
        return state
    for entry in entries:
        try:
            if entry.is_file():
                st = entry.stat()
                state[entry.name] = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return state


def save_text(content: str, path: Path) -> None:
    """Atomic text write via cli_utils.write_text_atomic (temp + os.replace)."""
    _cli_write_text_atomic(content, str(path))


# ---------------------------------------------------------------------------
# ADR classification helpers
# ---------------------------------------------------------------------------


def classify_ticker(ticker: str) -> Dict:
    """Classify a ticker's ADR status using the static fallback table.

    The classification table lives in scripts.constants.KNOWN_ADR_CLASSIFICATIONS.
    Unknown tickers default to domestic (fail-safe).
    """
    ticker = ticker.upper()
    if ticker in KNOWN_ADR_CLASSIFICATIONS:
        return dict(KNOWN_ADR_CLASSIFICATIONS[ticker])
    return {
        "filing_type": "10-K",
        "needs_ratio_correction": False,
        "data_quality_tier": "domestic",
    }


def _fallback_anchor_should_write(anchor_path: Path, classification: Dict) -> bool:
    """Decide whether the H-block-skipped fallback may (over)write the anchor.

    Missing file → write. Existing file → preserved (a prior full fetch's
    data-driven anchor is richer than the static table), EXCEPT the
    guard-upgrade case (codex cold-round 4): an anchor written under an
    older static table can carry ``needs_ratio_correction: false`` for a
    ticker the table now marks True (BP/SHEL class) — preserving it would
    keep the ratio guard disengaged on every H-skipped rerun. Overwrite is
    allowed ONLY when the current classification says True and the existing
    file is a frozen-anchor shape saying False (or is unreadable — rewrite
    heals it). A DL3c adr-correct artifact sharing this path (no bool flag)
    is never clobbered. The upgrade is monotonic toward fail-close: worst
    case is a spurious valuation fail-close, never a silent wrong number.
    """
    if not anchor_path.exists():
        return True
    if not classification.get("needs_ratio_correction"):
        return False
    try:
        with open(anchor_path, "r", encoding="utf-8") as f:
            prior = json.load(f)
    except (OSError, ValueError):
        return True
    return (isinstance(prior, dict)
            and isinstance(prior.get("needs_ratio_correction"), bool)
            and not prior["needs_ratio_correction"])


def write_adr_anchor(classification: Dict, output_path: Path) -> None:
    """Write the ADR classification + corrected values to a JSON anchor file.

    ISS-211 (Loop30 cycle 1 fresh-session-17): route through `save_json`
    (atomic temp+os.replace) instead of plain `open(..., "w")` to match
    the rest of fetch.py's output writes. Pre-fix a crash between open
    and json.dump could leave `adr_correction.json` truncated, and
    downstream consumers would read a half-written JSON.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    save_json(classification, output_path)


def _latest_shares_outstanding(financials_data: Dict) -> Optional[float]:
    """Most-current share count for market-cap reconciliation, or None —
    `corporate_actions.latest_share_row` without the row date."""
    row = latest_share_row(financials_data)
    return row[0] if row else None


def _resolve_is_adr(profile: object, fallback_is_adr: bool) -> bool:
    """Authoritative ADR flag — the adr_profile detector overrides company_data.

    `company_data.is_adr` (from yfinance) can be False for a known ADR
    (e.g. MRAAY/Murata), which would skip ADR-gated per-share corrections and
    write a wrong `validation.is_adr`. The adr_profile (known-ADR table +
    domicile/20-F signals, produced by `resolve_adr_profile`) is the authority.
    Falls back to the company-derived flag when no profile is available
    (subset fetch) or the profile lacks the attribute.
    """
    if profile is not None:
        val = getattr(profile, "is_adr", None)
        if val is not None:
            return bool(val)
    return bool(fallback_is_adr)


def _reconcile_anchor_with_profile(
    classification: Dict, profile: object, *, fallback_is_adr: bool = False,
) -> Dict:
    """Honor the data-driven adr_profile when writing the classify_ticker anchor.

    `classify_ticker` is a static KNOWN_ADR_CLASSIFICATIONS lookup with a
    `domestic` fallback for unknown tickers. The richer `adr_profile` detector
    (domicile / 20-F / category signals) catches foreign ADRs the table does
    NOT list — e.g. SIVEF (Sivers Semiconductors AB), a SEK-reporting OTC
    issuer with no SEC filings. Without reconciliation the anchor reports such
    a foreign ADR as `domestic` / `10-K`, contradicting the profile and the
    non-USD statements (misleading downstream metadata).

    The ADR truth is resolved via `_resolve_is_adr(profile, fallback_is_adr)`:
    pass the caller's already-resolved `is_adr` as `fallback_is_adr` so the
    subset-fetch path — where `profile is None` but `is_adr` was upgraded from
    a prior persisted `adr_profile.json` — is still honored (codex review).

    When the resolved truth is authoritative-ADR but the static table fell
    back to `domestic`, upgrade the anchor to an honest foreign-but-unverified
    tier. A ticker already carrying a curated foreign tier (`pure_adr` /
    `sec_foreign`) is trusted and left untouched, as is a genuine domestic
    ticker. Mutates and returns `classification`. No DL3c fields are
    introduced, so the anchor is still recognized as the non-DL3c
    classify_ticker artifact.
    """
    if not _resolve_is_adr(profile, fallback_is_adr):
        return classification
    if classification.get("data_quality_tier") != "domestic":
        # Curated foreign tier already present — trust the static table.
        return classification
    # adr_profile detected a foreign ADR the static table doesn't know.
    classification["data_quality_tier"] = "adr_unverified"
    classification["filing_type"] = "20-F"
    classification["needs_ratio_correction"] = False  # unverified ratio — conservative
    classification["classification_source"] = "adr_profile_reconciled"
    return classification


def _repair_financials_currency_marker(financial_output: Dict) -> None:
    """Detect + self-validating repair of mixed-currency statements at the
    02_financial_data.json save boundary.

    The fetch itself no longer makes such a mix: until 2026-12-25 its ADR
    checks converted some columns of the shared rows in place, now they work on
    a copy. This stays for a provider that sends one. On rows tagged USD the
    repair takes the ADR_CORRECT_MONEY_FIELDS columns as the USD ones and
    re-validates the statement identities; a set that does not fit, or carries
    another tag, is flagged and left as filed. extract_fcf /
    historical_multiples find the mix themselves and fail-close.
    """
    from scripts.schemas.currency_consistency import (
        detect_mixed_currency,
        repair_mixed_currency,
    )
    if detect_mixed_currency(financial_output.get("income_statements", []))["status"] != "mixed":
        return
    repair = repair_mixed_currency(financial_output)
    if repair["status"] == "repaired":
        print(
            f"    [WARN] mixed-currency statements REPAIRED to USD (implied FX "
            f"{repair['implied_fx_by_period']}, "
            f"{len(repair.get('converted_fields', []))} fields).",
            file=sys.stderr,
        )
    else:
        tag = repair.get("non_usd_tag")
        if tag is None:
            premise = ("Statement rows are tagged currency:'USD' but some money "
                       "fields are in the native currency.")
            way_out = (", or recompute on one currency basis via "
                       "detector.implied_fx")
        else:
            premise = (f"At least one statement row is tagged currency:{tag!r}, and "
                       "gross profit does not reconcile with revenue: some money "
                       "fields may not be in the currency of their row's tag.")
            way_out = ""
        financial_output["currency_consistency"] = {
            "status": "mixed_unrepairable",
            "detector": detect_mixed_currency(financial_output.get("income_statements", [])),
            "violations": repair.get("violations", []),
            "reason": repair.get("reason"),
            # Self-document the trap. No valuation producer reads this marker:
            # extract_fcf + historical_multiples RE-RUN detect_mixed_currency()
            # on the income rows, whatever their tag, and fail-close; adr.correct
            # has no detector and goes by the row tag alone. The gap THIS warning
            # closes is the non-fail-close consumers: the score-business LLM
            # scoring agents read raw rows directly and would trust the tag and
            # compute currency-mixed ratios. The score prompts gate on this
            # warning / the marker status.
            "partial_conversion_warning": (
                f"{premise} Any cross-field ratio computed "
                "from these raw rows (gross/operating margin, current ratio, "
                "cash ratio, total_liabilities/equity, etc.) is currency-MIXED "
                "and WRONG. Do not compute ratios from these rows — source them "
                f"from company-reported figures (filings/WebSearch){way_out}."
            ),
        }
        print(
            f"    [WARN] mixed-currency statements NOT repairable "
            f"({repair.get('reason') or repair.get('violations')}). Downstream "
            f"FCF/multiples producers re-detect the mix and fail-close; the raw "
            f"rows are saved as they came, and ratios from them are wrong.",
            file=sys.stderr,
        )


def _growth_stock_mode_reconciled(
    metrics_data: Dict, financials_data: Dict, *, ticker: str
) -> Dict:
    """Run growth-stock-mode detection on currency-RECONCILED financials.

    Growth-stock-mode reads balance-sheet `cash_and_equivalents` +
    `current_investments` + `total_assets`, so on rows that mix currencies a
    naive detect computes cash_ratio from USD cash + native investments over a
    native total_assets (MRAAY 2025-09-30: 0.011 vs the true ~0.20).

    Reconcile the mix to all-USD FIRST (detect-gated, so a no-op on clean /
    consistent statements — non-ADR paths are untouched), THEN detect. The
    reconcile stamps the `currency_consistency` marker on `financials_data` in
    place; the 02_financial_data save boundary carries that marker onto the
    saved object, making the repair call there an idempotent no-op.
    """
    from scripts.adr.detect import detect_growth_stock_mode

    _repair_financials_currency_marker(financials_data)
    return detect_growth_stock_mode(metrics_data, financials_data, ticker=ticker)


def _share_count_is_weighted_average(financials_data: Dict) -> bool:
    """True when the count `latest_share_row` returns is a period-weighted
    average rather than a point-in-time count: the newest balance row is
    tagged `outstanding_shares_basis: "weighted_average"` (the FMP backfill),
    or it carries no balance count at all, so `latest_share_row` falls back
    to the income statement's weighted-average shares."""
    rows = (financials_data or {}).get("balance_sheets") or []
    row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
    if row.get("outstanding_shares_basis") == "weighted_average":
        return True
    return not any(_is_finite_number(row.get(k)) and row.get(k) > 0
                   for k in _BALANCE_SHARE_KEYS)


def _reconcile_market_cap(
    price_data: Dict,
    financials_data: Dict,
    *,
    is_adr: bool = False,
    divergence_threshold: float = 0.25,
    split_record=None,
) -> Optional[Dict]:
    """Correct a stale provider `market_cap` against price × shares.

    The snapshot's `market_cap` is taken verbatim from the Yahoo chart
    `meta.marketCap`, which can lag the current price for fast-moving stocks
    (VSH ran 3.7x in 6 months while the field stayed at the old ~$14 level,
    understating market cap ~3.3x and silently flipping every market-cap-
    derived multiple — P/S 0.64→2.07, P/B 0.94→3.10). The canonical market
    cap is current price × shares; `price` is freshness-validated upstream,
    so recompute from it when the provider value is missing or diverges
    materially. Mutates `price_data['market_cap']` in place when overriding.

    Returns a reconciliation record (status ∈ consistent|corrected|filled,
    or skipped with a `reason` when the share count may not be multiplied by
    the price: a split after it, or — for a fill — a weighted-average count),
    or None when there is not enough data to check (missing price/shares) —
    in which case the provider value is left untouched (fail-safe: never
    fabricate a market cap without both a live price and a share count).

    ADR guard: for ADRs the snapshot price is per-ADR (USD) while the
    financials' share count is ordinary (home-market) shares, so price ×
    shares is a unit mismatch unless the ADR ratio is 1:1. The provider
    market_cap (total-company cap) is the correct concept — leave it
    untouched. (MRAAY/Murata: a $22.50 ADR × 1.83B ordinary shares wrongly
    produced ~$41B vs the provider's ~$82B; real cap ~$47-68B.)
    """
    if is_adr:
        return None
    price = price_data.get("price")
    if (not isinstance(price, (int, float)) or isinstance(price, bool)
            or not math.isfinite(price) or price <= 0):
        return None
    share_row = latest_share_row(financials_data)
    if share_row is None:
        return None
    shares, shares_as_of = share_row
    # Share-basis gate (plan 2026-11-12, loop-20261111 ISS-081): after a split
    # dated past the share count, price (split-adjusted) x the reported count
    # mixes two bases — the provider's cap is right and the override would be
    # wrong (probe: 20bn overwritten with 10bn, P/S 5.0 -> 2.5). The verdict
    # uses the date of the row the count came from, which may be an older
    # income statement. Refuse and say why; never rescale.
    basis, basis_detail = share_basis_verdict(split_record, shares_as_of)
    if basis != "ok":
        return {"status": "skipped", "reason": basis, "detail": basis_detail,
                "shares_as_of": shares_as_of}
    weighted = _share_count_is_weighted_average(financials_data)
    implied = float(price) * shares
    if not math.isfinite(implied):
        return None
    provider = price_data.get("market_cap")
    if (isinstance(provider, (int, float)) and not isinstance(provider, bool)
            and math.isfinite(provider) and provider > 0):
        divergence = abs(provider / implied - 1.0)
        if divergence <= divergence_threshold:
            return {
                "status": "consistent",
                "provider": provider,
                "implied": implied,
                "divergence_pct": round(divergence * 100, 2),
            }
        price_data["market_cap"] = implied
        record = {
            "status": "corrected",
            "from": provider,
            "to": implied,
            "shares": shares,
            "divergence_pct": round(divergence * 100, 2),
            "reason": "provider_market_cap_diverged_from_price_x_shares",
        }
        if weighted:
            # The weighted-vs-cover gap measured 8-12%, inside the threshold,
            # so a cap this far off is stale (MU 44.8%) and the weighted
            # count is the closer of the two.
            record["shares_basis"] = "weighted_average"
        return record
    # A weighted-average count is not the shares outstanding today: after an
    # IPO, a stock acquisition or an ATM program it trails the cover count
    # (TWST 20261208: 62.6M vs 68.2M filled the cap 8% low and rescaled seven
    # multiples; SPCX 20261210: 11.94bn vs 13.58bn, 12% low). With no provider
    # cap to check it against, refuse to fill: the cap stays unknown.
    if weighted:
        return {"status": "skipped", "reason": "weighted_average_share_count",
                "detail": (f"the latest share count {shares:,.0f} "
                           f"({shares_as_of}) is a period-weighted average, "
                           "not a point-in-time count, so price x shares is "
                           "not the current market cap"),
                "shares_as_of": shares_as_of}
    price_data["market_cap"] = implied
    return {
        "status": "filled",
        "to": implied,
        "shares": shares,
        "reason": "provider_market_cap_missing",
    }


# BQ-relevant ratios in a metrics snapshot. Used ONLY by the metrics
# post-pass, which fires when NONE of them is populated — a snapshot with
# market cap and a P/E but no profitability or liquidity signal at all. Not a
# required-field list: any ONE of these present is enough, because the set a
# given issuer legitimately reports varies (banks report no quick_ratio,
# financial-sector companies no gross_margin).
# Definition moved to scripts.constants (twelfth cold round) so the yfinance
# fallback's status rule reads the SAME set as the post-pass below — a second
# copy of "what makes a snapshot usable" is how the two layers disagreed and
# a P/E-keyed fallback status vetoed healthy loss-makers. The underscored
# alias is kept: this module's post-pass and its tests reference it.
from scripts.constants import BQ_METRIC_FIELDS as _BQ_METRIC_FIELDS

# Balance-sheet / cash-flow value candidates for the financials family
# post-pass (tenth cold round). Same contract as _BQ_METRIC_FIELDS:
# CANDIDATES, not requirements — any ONE present in ANY row of the family is
# enough. The DL4 alignment gate reads only period metadata, so a
# metadata-only family satisfies it and the FMP fallback never attempts
# rescue; these sets are what "the family carries something a score can
# read" means. Names are the canonical FDS/FMP-converter field names from
# _FINANCIALS_NUMERIC_FIELDS.
_BQ_BALANCE_FIELDS = frozenset({
    "total_assets", "total_liabilities", "shareholders_equity",
    "cash_and_equivalents", "current_assets", "current_liabilities",
    "total_debt",
})
_BQ_CASHFLOW_FIELDS = frozenset({
    "net_cash_flow_from_operations", "capital_expenditure",
    "net_cash_flow_from_investing", "net_cash_flow_from_financing",
    "depreciation_and_amortization", "change_in_cash_and_equivalents",
    # free_cash_flow (twenty-sixth round): the scoring prompt's cash-flow
    # read starts with FCF, and a provider emitting an FCF-only family
    # (components null) is a LEGITIMATE shape — omitting it here made the
    # candidates set demote that shape into a permanent entry veto. The set
    # is any-of, so adding a member only widens what counts as usable.
    "free_cash_flow",
})

# metrics_snapshot fields whose value is market-cap (or, equivalently, price)
# linear in the NUMERATOR: multiple = market_cap / fundamental. A cap
# correction rescales them by the cap ratio — the denominator (earnings,
# sales, book value, expected growth) is price-independent. PEG = (P/E) /
# growth, so it scales exactly like P/E.
_CAP_LINKED_NUMERATOR_FIELDS = (
    "price_to_earnings_ratio",
    "price_to_sales_ratio",
    "price_to_book_ratio",
    "peg_ratio",
)
# Fields with market_cap in the DENOMINATOR: yield = fundamental / market_cap.
# These scale by the INVERSE of the cap ratio.
_CAP_LINKED_DENOMINATOR_FIELDS = (
    "free_cash_flow_yield",
)
# Fields with enterprise_value in the numerator: multiple = EV / fundamental.
# EV = market_cap + net_debt; net_debt is unaffected by a price/cap
# correction, so EV moves by the SAME absolute delta as the cap and the
# multiple scales by the EV ratio (not the cap ratio).
_EV_LINKED_NUMERATOR_FIELDS = (
    "enterprise_value_to_ebitda_ratio",
    "enterprise_value_to_revenue_ratio",
)
_CAP_OR_EV_FIELDS = (
    "market_cap", "enterprise_value", *_CAP_LINKED_NUMERATOR_FIELDS,
    *_CAP_LINKED_DENOMINATOR_FIELDS, *_EV_LINKED_NUMERATOR_FIELDS,
)


# `filled_from_profile` is not `filled`: that one is price x shares, and the
# valuation prompt drops its rescaled fields when the share basis is unverified.
_CAP_OVERRIDES = ("corrected", "filled", "filled_from_profile")

_MAX_STATEMENT_AGE_DAYS = 500


def _is_finite_number(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def _propagate_market_cap_to_metrics(
    metrics_snapshot: Dict,
    reconciliation: Optional[Dict],
    pre_yahoo_fields: frozenset = frozenset(),
) -> Optional[Dict]:
    """Propagate a price_data market-cap reconciliation into metrics_snapshot.

    `_reconcile_market_cap` corrects `price_data['market_cap']`, but the raw
    `metrics_snapshot` (02_financial_data.json) still carries the STALE
    provider cap AND every multiple derived from it (P/E, P/S, P/B, PEG,
    EV/EBITDA, EV/Rev, FCF yield). Those multiples are cap-linked — the
    fundamental denominators (earnings, sales, book, EBITDA, revenue, FCF) are
    unaffected by a price/cap correction — so the reconciliation must be
    pushed through here too, or consumers (the `historical_multiples` script
    AND the valuation LLM agent) silently read multiples computed off a lagged
    cap (MU 20260522: P/E stayed 19.4 vs true ~35 after a $467.7B -> $846.9B
    correction).

    Rescales in place: cap-numerator fields x cap_ratio, cap-denominator
    fields / cap_ratio, EV-numerator fields x ev_ratio. Price-INDEPENDENT
    fields (margins, growth, per-share, leverage, turnover, EPS, ROE/ROA) are
    left untouched. Stamps a `market_cap_reconciliation` provenance block
    mirroring the price_data record.

    No-op (returns None) unless the reconciliation actually overrode the cap
    (`_CAP_OVERRIDES`). When the snapshot has no usable stale cap to
    ratio against, the cap is still aligned to the reconciled truth but the
    derived multiples are left as-is and flagged (multiples_rescaled=False) —
    never emit a wrong rescale.

    `pre_yahoo_fields`: the `_CAP_OR_EV_FIELDS` that had a value before the
    Yahoo fallback ran. A figure moves only when it and the snapshot's cap are
    both in the set or both outside it: the cap ratio says nothing about a
    figure built on another source's cap. `data_source` cannot tell, Yahoo
    stamps it on a row it filled in part.
    """
    if not isinstance(metrics_snapshot, dict):
        return None
    if not reconciliation or reconciliation.get("status") not in _CAP_OVERRIDES:
        return None
    reconciled_cap = reconciliation.get("to")
    if not (_is_finite_number(reconciled_cap) and reconciled_cap > 0):
        return None

    stale_cap = metrics_snapshot.get("market_cap")
    record: Dict = {
        "applied": True,
        "reconciled_market_cap": reconciled_cap,
        "stale_market_cap": stale_cap if _is_finite_number(stale_cap) else None,
        "source": "price_data.market_cap_reconciliation",
    }
    if reconciliation.get("shares_basis"):
        record["shares_basis"] = reconciliation["shares_basis"]
    # Always align the cap itself to the reconciled truth.
    metrics_snapshot["market_cap"] = reconciled_cap

    if not (_is_finite_number(stale_cap) and stale_cap > 0):
        # No usable old cap to form a ratio -> cannot rescale the derived
        # multiples without fabricating. Flag rather than emit wrong numbers.
        record["multiples_rescaled"] = False
        record["ev_ratio"] = None
        record["fields_rescaled"] = []
        record["note"] = (
            "stale market_cap missing/zero — derived multiples left as-is and "
            "may be inconsistent with the reconciled cap"
        )
        metrics_snapshot["market_cap_reconciliation"] = record
        return record

    cap_ratio = reconciled_cap / stale_cap
    rescaled = []
    other_source = {
        f for f in _CAP_OR_EV_FIELDS if metrics_snapshot.get(f) is not None
        and (f in pre_yahoo_fields) != ("market_cap" in pre_yahoo_fields)}

    for field in _CAP_LINKED_NUMERATOR_FIELDS:
        v = metrics_snapshot.get(field)
        if _is_finite_number(v) and field not in other_source:
            metrics_snapshot[field] = v * cap_ratio
            rescaled.append(field)
    for field in _CAP_LINKED_DENOMINATOR_FIELDS:
        v = metrics_snapshot.get(field)
        if _is_finite_number(v) and field not in other_source:
            metrics_snapshot[field] = v / cap_ratio
            rescaled.append(field)

    # EV moves by the same absolute delta as the cap (net debt unchanged),
    # so enterprise_value itself can be aligned for ANY finite old EV —
    # including exactly 0 (where net_debt == -stale_cap, so EV_new = Δcap).
    ev_old = metrics_snapshot.get("enterprise_value")
    ev_ratio = None
    if _is_finite_number(ev_old) and "enterprise_value" not in other_source:
        ev_new = ev_old + (reconciled_cap - stale_cap)
        metrics_snapshot["enterprise_value"] = ev_new
        # EV multiples scale by the EV ratio, but only when the old EV is
        # non-zero — a 0 old EV carries no recoverable EBITDA/revenue base,
        # so leave those multiples flagged (unscaled) rather than fabricate.
        if ev_old != 0:
            ev_ratio = ev_new / ev_old
            for field in _EV_LINKED_NUMERATOR_FIELDS:
                v = metrics_snapshot.get(field)
                if _is_finite_number(v) and field not in other_source:
                    metrics_snapshot[field] = v * ev_ratio
                    rescaled.append(field)

    record["cap_ratio"] = cap_ratio
    record["ev_ratio"] = ev_ratio
    record["fields_rescaled"] = rescaled
    record["multiples_rescaled"] = bool(rescaled) or not other_source
    metrics_snapshot["market_cap_reconciliation"] = record
    return record


def _snapshot_in_usd(metrics: Optional[Dict]) -> bool:
    """False when the snapshot names another currency: FMP states a non-USD
    filer's `market_cap` in that currency, beside a USD price."""
    if not isinstance(metrics, dict):
        return False
    ccy = metrics.get("currency")
    return not ccy or str(ccy).strip().upper() == "USD"


# Above this multiple of the reported count, at the higher of price and previous
# close, the company profile's cap says the count is not the whole company. Of 90
# stored runs only three pass it (COHR 1.258, ASTS 1.299, SPCX 2.272); the next is
# SPCX's later run at 1.137.
_COMPANY_CAP_MULTIPLE = 1.25


def _settle_market_cap(price_data: Dict, metrics_data: Dict, company_data: Dict,
                       financials_data: Dict, *, is_adr: bool, split_record,
                       basis_check: Dict, pre_yahoo_fields: frozenset) -> None:
    """Decide the run's market cap, record how, and re-price the snapshot.

    price x shares first (`_reconcile_market_cap`). Without a cap after that,
    the company profile's, which is a current quote: within 2% of price x
    shares on 60 of 81 stored runs. The metrics snapshot's own cap is last: it
    trails the price (CRWD 217B vs 263B, SPCX 1,765B vs 2,032B, ANT 1,027B vs
    1,843B were all served as the current cap). A snapshot that `basis_check`
    calls mismatched is no source at all: the cap stays unknown. Nor is an
    ADR's when a split can explain the gap: its share unit is not confirmed,
    and the ADR correction would derive a deposit ratio from that cap.

    The profile's cap also replaces a price x shares that it exceeds by over
    25%, at the previous close too: the filing's count then leaves out a share
    class or a recent issue (COHR 155.5M served, 195.6M for the same date
    six days later). A lower profile cap proves nothing.

    An ADR has no price x shares record, and its snapshot is not re-priced.
    """
    price_data = price_data if isinstance(price_data, dict) else {}
    if not price_data.get("price"):
        return

    def _cap(src):
        v = src.get("market_cap") if isinstance(src, dict) else None
        return v if _is_finite_number(v) and v > 0 else None

    rec = _reconcile_market_cap(price_data, financials_data, is_adr=is_adr,
                                split_record=split_record)
    if _cap(price_data) is None:
        profile_cap = _cap(company_data)
        if profile_cap is not None:
            price_data["market_cap"] = profile_cap
            if not is_adr:
                rec = {"status": "filled_from_profile", "to": profile_cap,
                       "reason": "provider_market_cap_missing",
                       **({"refused": rec} if rec else {})}
        elif basis_check["status"] == "mismatch" or (is_adr and "reason" in basis_check):
            price_data["market_cap"] = None
        elif _snapshot_in_usd(metrics_data):
            price_data["market_cap"] = _cap(metrics_data)
            # Judged as a price-file cap is: over 25% off price x shares, even
            # a weighted count is the closer of the two.
            again = _reconcile_market_cap(price_data, financials_data,
                                          is_adr=is_adr, split_record=split_record)
            if again and again["status"] == "corrected":
                rec = again
    profile_cap = _cap(company_data)
    # A count that was priced, or a weighted average refused only for a fill.
    if profile_cap and rec and (
            rec["status"] in ("filled", "corrected")
            or (rec.get("refused") or {}).get("reason") == "weighted_average_share_count"):
        shares, as_of = latest_share_row(financials_data)
        implied = price_data["price"] * shares
        # The profile can lag by a session: after a fall its cap must exceed the
        # count at the previous close as well.
        previous = price_data.get("previous_close")
        bar = max(implied, previous * shares) if _is_finite_number(previous) else implied
        if profile_cap > _COMPANY_CAP_MULTIPLE * bar:
            price_data["market_cap"] = profile_cap
            rec = {"status": "filled_from_profile", "to": profile_cap,
                   **({"from": rec["from"]} if "from" in rec else {}),
                   "reason": SHARE_COUNT_BELOW_COMPANY_CAP,
                   "refused": {
                       "status": "skipped", "reason": SHARE_BASIS_UNVERIFIED,
                       "detail": (
                           f"the reported share count {shares:,.0f} ({as_of}) x "
                           f"price is {implied:,.0f}, below the company's own cap "
                           f"of {profile_cap:,.0f}: the count leaves out a share "
                           "class or a recent issue, so no per-share or "
                           "price x shares figure uses it"),
                       "shares_as_of": as_of}}
    if not rec or rec["status"] == "consistent":
        return
    price_data["market_cap_reconciliation"] = rec
    if rec["status"] == "skipped":
        print(f"    market_cap NOT reconciled ({rec['reason']}): {rec['detail']}",
              file=sys.stderr)
        return
    if _snapshot_in_usd(metrics_data):
        _propagate_market_cap_to_metrics(metrics_data, rec, pre_yahoo_fields)
    print(f"    market_cap reconciled ({rec['status']}): {rec.get('from')} -> "
          f"{rec['to']:.0f}", file=sys.stderr)


_BASIS_RATIO_RANGE = (0.75, 1.33)
_SNAPSHOT_BASIS_FIELDS = (
    *_CAP_LINKED_NUMERATOR_FIELDS, *_CAP_LINKED_DENOMINATOR_FIELDS,
    *_EV_LINKED_NUMERATOR_FIELDS, "enterprise_value", "earnings_per_share",
    "book_value_per_share", "free_cash_flow_per_share",
)


def _snapshot_basis_check(metrics: Optional[Dict], financials: Optional[Dict],
                          split_record=None) -> Dict:
    """Are the snapshot's per-share figures in the statements' currency and
    share unit? Book value per share x shares must reach the equity of the
    same period. TSM 31.4x (TWD labelled USD), MDA 1.43x (CAD); every other
    stored pair is 0.85-1.15.
    A split after that period can explain any gap (restated per-share figures
    beside the count as filed), so there nothing is claimed."""
    metrics = metrics if isinstance(metrics, dict) else {}
    rows = (financials if isinstance(financials, dict) else {}).get("balance_sheets")
    period = metrics.get("report_period")
    row = next((r for r in rows if isinstance(r, dict) and period
                and r.get("report_period") == period), {}
               ) if isinstance(rows, list) else {}
    values = (metrics.get("book_value_per_share"), row.get("outstanding_shares"),
              row.get("shareholders_equity"))
    if not all(map(_is_finite_number, values)) or 0 in values[1:]:
        return {"status": "unchecked", "report_period": period}
    ratio = values[0] * values[1] / values[2]
    low, high = _BASIS_RATIO_RANGE
    out = {"status": "consistent" if low <= ratio <= high else "mismatch",
           "report_period": period, "ratio": round(ratio, 3)}
    splits = splits_after(split_record, period)
    if out["status"] == "mismatch" and splits:
        out.update(status="unchecked", reason=f"split(s) {splits} after that period")
    return out


def _withhold_mismatched_snapshot(metrics: Optional[Dict], check: Dict, *,
                                  price_cap) -> None:
    """Attach `basis_check`; on a mismatch null every price, EV and per-share
    figure. Withheld, not converted: the cause (currency, ADR ratio, a large
    issuance) is not known, and each can be recomputed from the statements."""
    if not metrics:
        return
    metrics["basis_check"] = check
    if check["status"] != "mismatch":
        return
    withheld = [f for f in _SNAPSHOT_BASIS_FIELDS if metrics.get(f) is not None]
    for f in withheld:
        metrics[f] = None
    # The price file's cap is in USD; the row keeps its own currency label.
    metrics["market_cap"] = price_cap if _snapshot_in_usd(metrics) else None
    check["withheld_fields"] = withheld
    # A field listed as re-priced is read as current and usable.
    record = metrics.get("market_cap_reconciliation")
    if record:
        record["fields_rescaled"] = [
            f for f in record["fields_rescaled"] if f not in withheld]
        record["multiples_rescaled"] = bool(record["fields_rescaled"])


# ---------------------------------------------------------------------------
# _fetch_filing_data_impl -- DI variant of fetch_filing_data
# ---------------------------------------------------------------------------

def _filing_quarterly_expected(summary) -> bool:
    """False when the annual filing is a mapped 20-F: a foreign private
    issuer's cadence has no 10-Q (its 6-K interims are collected as metadata
    only, never extracted), so a missing quarterly is the issuer's normal
    state, not a retrieval loss. True for every other shape — including a
    missing or malformed annual, where the stricter default costs nothing
    because `has_valid_10k` already fails those."""
    latest_10k = summary.get("latest_10k") if isinstance(summary, dict) else None
    return not (isinstance(latest_10k, dict)
                and latest_10k.get("original_filing_type") == "20-F")


def _fetch_filing_data_impl(
    ticker: str,
    is_adr: bool = False,
    fmp_api_key: str = "",
    fetch_fmp_metadata_fn: Optional[Callable] = None,
    fetch_filing_date_fn: Optional[Callable] = None,
) -> AdapterResult:
    """Fetch SEC filings with dependency-injected callables.

    This is the DI variant of comprehensive_fetch.fetch_filing_data.
    External dependencies (FMP metadata, filing date resolution) are
    injected as callables rather than referencing module-level globals.

    Args:
        ticker: Stock ticker symbol.
        is_adr: Whether the stock is an ADR.
        fmp_api_key: FMP API key (empty string disables FMP fallback).
        fetch_fmp_metadata_fn: Callable(ticker, filing_type, limit=1,
            fmp_api_key=...) -> AdapterResult (T15).
        fetch_filing_date_fn: Callable(ticker, filing_type, accession_number,
            fmp_api_key=..., fetch_fmp_metadata_fn=...) -> AdapterResult (T15).

    Returns:
        AdapterResult with data={"summary": ..., "content": ...} and
        meta["filing_status_legacy"] preserving the 4-state legacy string
        (PASSED/PARTIAL/INCOMPLETE/FAILED).
    """
    import time

    from scripts.sources.common import make_request
    from scripts.sources.sec_edgar import (
        fetch_filing_from_sec_edgar,
        fetch_filing_items_from_api,
    )

    # Lazy-load default callables
    if fetch_fmp_metadata_fn is None:
        from scripts.sources.fmp import _fetch_filing_metadata_from_fmp_impl
        fetch_fmp_metadata_fn = _fetch_filing_metadata_from_fmp_impl
    if fetch_filing_date_fn is None:
        from scripts.sources.fmp import _fetch_filing_date_impl
        fetch_filing_date_fn = _fetch_filing_date_impl

    # Helper: thin wrapper around FMP metadata with injected API key
    def _fmp_metadata(tkr, ftype, limit=1):
        # v18: fetch_fmp_metadata_fn returns AdapterResult (T15). Unwrap to
        # preserve impl-internal List[Dict] contract for downstream
        # fmp_results[0].get(...) indexing.
        # ISS-065 (Loop4): also track non-OK envelopes via _track_child
        # so the final filing envelope can surface UNAUTHORIZED/RATE_LIMIT
        # causes from FMP. _track_child resolves at call-time (closure)
        # so its forward-declaration is safe.
        result = fetch_fmp_metadata_fn(
            tkr, ftype, limit=limit, fmp_api_key=fmp_api_key,
        )
        _track_child(result)
        return result.data.get("items", []) if result.ok else []

    # Helper: thin wrapper around FMP filing date
    def _fmp_filing_date(tkr, ftype, acc):
        # v18: fetch_filing_date_fn returns AdapterResult (T15). Unwrap to
        # preserve impl-internal str contract.
        # ISS-065 (Loop4): track non-OK envelopes (RATE_LIMIT / NOT_FOUND
        # from method1+method2 collapse) for filing-pipeline severity.
        result = fetch_filing_date_fn(
            tkr, ftype, acc,
            fmp_api_key=fmp_api_key,
            fetch_fmp_metadata_fn=fetch_fmp_metadata_fn,
        )
        _track_child(result)
        return result.data.get("filing_date", "") if result.ok else ""  # fail-open-ok: pre-T15 seam; empty str → caller tries SEC EDGAR fallback

    # Helper: make request via scripts.sources.common
    def _api_get(endpoint_url: str) -> Dict:
        """Direct URL fetch through sources.common.make_request."""
        return make_request(endpoint_url)

    from scripts.sources.fmp import convert_fmp_to_filing_metadata

    summary: Dict = {
        "filings_list": [],
        "latest_10k": None,
        "latest_10q": None,
        "latest_20f": None,
        "latest_6k": None,
        "validation": {
            "10k_items_status": {},
            "10q_items_status": {},
            "missing_items": [],
            "retry_attempts": 0,
        },
    }

    # ISS-051 (Loop3): track child AdapterErrors from sec_edgar / fmp /
    # API fallback calls so the final filing envelope can surface the
    # highest-severity cause (e.g. SSRF_BLOCKED, RATE_LIMIT) instead of
    # collapsing every failure to UPSTREAM_ERROR. Mirrors ISS-041
    # financials transport-error preservation.
    child_errors: list = []

    def _track_child(result):
        """Append child AdapterError to accumulator if this call failed
        with a structured envelope. Returns the result unchanged for
        chaining."""
        if result is not None and not result.ok and result.error is not None:
            child_errors.append(result.error)
        return result

    content_dict: Dict = {}
    max_retries = CATEGORIES["filing"]["retry_count"]

    # ISS-017 fix: URL-encode ticker before query interpolation. Pre-fix,
    # `f"{BASE_URL}/filings?ticker={ticker}&limit=20"` raw-interpolated CLI
    # input. A `--ticker "AAPL&limit=999"` would inject extra query params.
    # Other Financial Datasets adapters (financial_datasets.py) all use
    # urllib.parse.quote(ticker, safe='') — this brings _fetch_filing_data_impl
    # in line.
    safe_ticker = urllib.parse.quote(ticker, safe='')

    # ISS-073 (Loop5): convert raw _api_get exceptions into AdapterError
    # and add to child_errors. Pre-fix, primary FD `/filings` 429 / 401 /
    # SSRF / size were just stderr-logged then masked by later fallback
    # NOT_FOUND. The severity selector at the final return couldn't see
    # them. Now: route through canonical mapper so primary HTTP failures
    # surface as RATE_LIMIT / UNAUTHORIZED / SSRF_BLOCKED in the
    # filing envelope's severity-selected error code.
    def _track_api_exc(exc, source_label):
        """Map a raw FD `_api_get` exception to AdapterError and track."""
        envelope = adapter_error_from_exception(
            exc, source=f"fetch._fetch_filing_data_impl/{source_label}",
        )
        if envelope.error is not None:
            child_errors.append(envelope.error)

    # ISS-083 (Loop6): validate raw `/filings` response shape so a
    # drifted upstream returning `{"filings": ["bad"]}` or non-dict items
    # doesn't AttributeError later when we call `filing.get(...)`.
    def _validate_filings_list(resp):
        """Return (filings_list, error_msg). filings_list is empty if
        shape drift; error_msg is non-empty if drift detected."""
        if not isinstance(resp, dict):
            return [], f"response not dict: {type(resp).__name__}"
        if "filings" not in resp:
            return [], "missing 'filings' key"
        flist = resp["filings"]
        if not isinstance(flist, list):
            return [], f"filings not list: {type(flist).__name__}"
        # Each item must be dict so .get() calls don't crash
        for i, item in enumerate(flist):
            if not isinstance(item, dict):
                return [], f"filings[{i}] not dict: {type(item).__name__}"
        return flist, ""

    # Step 1: Get filings list (for ADR 20-F/6-K fallback scan and filing_summary metadata)
    for attempt in range(max_retries):
        try:
            url = f"{BASE_URL}/filings?ticker={safe_ticker}&limit=20"
            response = _api_get(url)
            flist, drift_msg = _validate_filings_list(response)
            if drift_msg:
                print(
                    f"[ERROR] Filings list shape drift: {drift_msg}",
                    file=sys.stderr,
                )
                # Track as SHAPE_MISMATCH for severity selection
                child_errors.append(AdapterError(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=f"filings list shape drift: {drift_msg}",
                    source="fetch._fetch_filing_data_impl/filings_list",
                    retryable=False,
                ))
            else:
                summary["filings_list"] = flist
            if summary["filings_list"]:
                break
        except Exception as e:
            print(
                f"[ERROR] Filings list fetch attempt {attempt + 1}/{max_retries} "
                f"failed: {e}",
                file=sys.stderr,
            )
            _track_api_exc(e, "filings_list")  # ISS-073
            summary["validation"]["retry_attempts"] += 1
            if attempt < max_retries - 1:
                time.sleep(1)

    # Step 2: Dedicated server-side filtered calls for 10-K and 10-Q
    latest_10k = None
    latest_10q = None

    for ftype_label, ftype_param in [("10-K", "10-K"), ("10-Q", "10-Q")]:
        try:
            url = f"{BASE_URL}/filings?ticker={safe_ticker}&filing_type={ftype_param}&limit=1"
            resp = _api_get(url)
            # ISS-083: same shape validation as filings list — guard
            # against `{"filings": ["bad"]}` or non-dict entries that
            # would crash `filings[0].get(...)` below.
            filings, drift_msg = _validate_filings_list(resp)
            if drift_msg:
                print(
                    f"[ERROR] {ftype_label} filtered shape drift: {drift_msg}",
                    file=sys.stderr,
                )
                child_errors.append(AdapterError(
                    code=ErrorCode.SHAPE_MISMATCH,
                    detail=f"{ftype_label} filtered: {drift_msg}",
                    source=f"fetch._fetch_filing_data_impl/filings_{ftype_label}",
                    retryable=False,
                ))
                filings = []
            if filings:
                if ftype_label == "10-K":
                    latest_10k = filings[0]
                else:
                    latest_10q = filings[0]
                print(
                    f"    Found {ftype_label}: report_date={filings[0].get('report_date')}",
                    file=sys.stderr,
                )
        except Exception as e:
            print(
                f"[ERROR] {ftype_label} filtered fetch failed: {e}",
                file=sys.stderr,
            )
            _track_api_exc(e, f"filings_{ftype_label}")  # ISS-073

    # FMP fallback for 10-K
    if not latest_10k and fmp_api_key:
        print("    Primary API found no 10-K, trying FMP fallback...", file=sys.stderr)
        fmp_results = _fmp_metadata(ticker, "10-K", limit=1)
        if fmp_results:
            latest_10k = convert_fmp_to_filing_metadata(fmp_results[0])
            print(
                f"    FMP found 10-K: report_date={latest_10k.get('report_date')}",
                file=sys.stderr,
            )

    # FMP fallback for 10-Q
    if not latest_10q and fmp_api_key:
        print("    Primary API found no 10-Q, trying FMP fallback...", file=sys.stderr)
        fmp_results = _fmp_metadata(ticker, "10-Q", limit=1)
        if fmp_results:
            latest_10q = convert_fmp_to_filing_metadata(fmp_results[0])
            print(
                f"    FMP found 10-Q: report_date={latest_10q.get('report_date')}",
                file=sys.stderr,
            )

    # SEC EDGAR submissions fallback (direct CIK lookup)
    # Covers newly listed / spun-off companies not yet in third-party APIs
    if not latest_10k or not latest_10q:
        from scripts.sources.sec_edgar import lookup_filing_via_sec_submissions

        if not latest_10k:
            print(
                "    No 10-K from API/FMP, trying SEC EDGAR submissions...",
                file=sys.stderr,
            )
            sec_10k_result = lookup_filing_via_sec_submissions(ticker, "10-K")
            # ISS-065 (Loop4): track FAILED submissions results so a
            # RATE_LIMIT / UNAUTHORIZED cause from SEC submissions
            # surfaces in the final filing envelope's severity-selected
            # error code instead of being silently dropped.
            _track_child(sec_10k_result)
            # ISS-026: lookup returns PARTIAL when reportDate is missing
            # (4 of 5 fields populated). Read .data unconditionally and let
            # downstream missing_report_date sentinel check drive fail-closed.
            # FAILED still produces empty data via the envelope contract.
            sec_10k = (
                sec_10k_result.data
                if sec_10k_result.status != "FAILED"
                else {}
            )
            if sec_10k:
                latest_10k = sec_10k

        if not latest_10q:
            print(
                "    No 10-Q from API/FMP, trying SEC EDGAR submissions...",
                file=sys.stderr,
            )
            sec_10q_result = lookup_filing_via_sec_submissions(ticker, "10-Q")
            # ISS-065 (Loop4): same as sec_10k_result above — track child.
            _track_child(sec_10q_result)
            # ISS-026: same as sec_10k_result above — PARTIAL preserves
            # missing_report_date sentinel for the downstream fail-closed path.
            sec_10q = (
                sec_10q_result.data
                if sec_10q_result.status != "FAILED"
                else {}
            )
            if sec_10q:
                latest_10q = sec_10q

    # ADR fallback: 20-F / 6-K (extract from already-fetched filings list)
    #
    # KNOWN GAP, deliberately unhandled here — Form 40-F (Canadian MJDS
    # issuers, e.g. SHOP files 40-F annuals + 6-K interims): this scan does
    # not recognise it, so a 40-F issuer's filing lands FAILED/not_found and
    # the structural-absence exemption clears it. That is the chosen
    # treatment, not an oversight (thirty-fifth cold round): the absence is
    # a PIPELINE-PERSISTENT state for every Canadian issuer, so gating on it
    # would permanently veto the whole class until 40-F extraction ships —
    # while the exemption leaves them exactly where 20-F issuers stood
    # before 20-F extraction existed (the scoring agents see no filing files
    # and score without the narrative, visibly). Proper 40-F support (its
    # item structure differs from 20-F and needs its own mapping) is a
    # follow-up FEATURE, recorded in the plan's follow-up list.
    if not latest_10k and not latest_10q:
        print(
            "    No 10-K/10-Q found, trying 20-F/6-K (ADR fallback)...",
            file=sys.stderr,
        )

        for filing in summary["filings_list"]:
            ftype = filing.get("filing_type", "")
            if ftype == "20-F" and not summary["latest_20f"]:
                summary["latest_20f"] = filing
                print(
                    f"    Found 20-F: report_date={filing.get('report_date')}",
                    file=sys.stderr,
                )
            elif ftype == "6-K" and not summary["latest_6k"]:
                summary["latest_6k"] = filing
                print(
                    f"    Found 6-K: report_date={filing.get('report_date')}",
                    file=sys.stderr,
                )
            if summary["latest_20f"] and summary["latest_6k"]:
                break

        # Filtered 20-F lookup (forty-fourth round — the slice-before-lookup
        # bug's fifth sighting): the unfiltered list above is hard-limited
        # to the newest 20 records, so an issuer that furnished 20+ 6-Ks
        # since its annual 20-F buried it past the slice and the scan
        # concluded FAILED/not_found — which the structural-absence
        # exemption then read as "files no annual report". The endpoint
        # supports filing_type filters (the 10-K/10-Q paths already use
        # them); one more filtered request settles existence before any
        # absence claim. Failures here are non-fatal — the scan's own
        # conclusion stands if the lookup errors.
        if not summary["latest_20f"]:
            try:
                _f20_url = (f"{BASE_URL}/filings?"
                            + urllib.parse.urlencode(
                                {"ticker": ticker, "filing_type": "20-F",
                                 "limit": 1}))
                _f20_resp = _api_get(_f20_url)
                _f20_rows = (_f20_resp.get("filings")
                             if isinstance(_f20_resp, dict) else None)
                if (isinstance(_f20_rows, list) and _f20_rows
                        and isinstance(_f20_rows[0], dict)):
                    summary["latest_20f"] = _f20_rows[0]
                    print(
                        f"    Found 20-F via filtered lookup: report_date="
                        f"{_f20_rows[0].get('report_date')}",
                        file=sys.stderr,
                    )
            except Exception as _f20_e:  # noqa: BLE001 — best-effort lookup
                print(f"    Filtered 20-F lookup failed: "
                      f"{type(_f20_e).__name__}", file=sys.stderr)

        if not summary["latest_20f"] and not summary["latest_6k"]:
            print(
                "[CRITICAL] No 10-K, 10-Q, 20-F, or 6-K filings found",
                file=sys.stderr,
            )
            # ISS-082 (Loop6): early return path now also routes through
            # the same severity-of-child-errors selection used at the
            # main exit (line ~865). Pre-fix this branch unconditionally
            # returned UPSTREAM_ERROR even when child_errors had recorded
            # higher-severity causes (RATE_LIMIT, SSRF_BLOCKED,
            # UNAUTHORIZED) from primary FD failures.
            from scripts.sources.adapter_result import severity_of_error
            _early_data = {"summary": summary, "content": content_dict}
            _early_meta = {"source_hint": "filing_composite",
                           "filing_status_legacy": "FAILED"}
            if child_errors:
                primary = min(child_errors, key=severity_of_error)
                _early_meta["child_error_count"] = len(child_errors)
                # ISS-220 SF-A (Loop32 cycle 2): preserve full child
                # metadata via canonical helper.
                return AdapterResult.failed_from_child(
                    primary,
                    source="fetch._fetch_filing_data_impl",
                    detail=(
                        f"no 10-K/10-Q/20-F/6-K filings found for ticker "
                        f"(ADR fallback exhausted); primary child error: "
                        f"{primary.code.value}: {primary.detail}"
                    ),
                    data=_early_data,
                    meta=_early_meta,
                )
            return AdapterResult.failed(
                code=ErrorCode.UPSTREAM_ERROR,
                detail="no 10-K/10-Q/20-F/6-K filings found for ticker "
                       "(ADR fallback exhausted)",
                source="fetch._fetch_filing_data_impl",
                retryable=True,
                data=_early_data,
                meta=_early_meta,
            )

        # Extract 20-F content and map to 10-K equivalents
        if summary["latest_20f"]:
            filing_20f = summary["latest_20f"]
            report_date = filing_20f.get("report_date", "")  # fail-open-ok: missing_report_date guard follows (P0-c/HIGH-3 parity)
            # Removed silent calendar-year fallback. Previously: when SEC
            # submissions / API / FMP didn't return a report_date, fetch
            # inferred year from datetime.now().year - 1. 20-F is used
            # exclusively by foreign private issuers — exactly the ADRs
            # where fiscal-year != calendar-year is most common (e.g.
            # Nokia/TSMC March/December cross-year splits). Now: fail-closed
            # — skip the 20-F block entirely so summary["latest_10k"] stays
            # unset and the required-item check downstream flags it as missing.
            # Mirrors the 10-K/10-Q blocks (HIGH-3 parity).
            # ISS-220 SF-C (Loop32 cycle 2): asymmetry vs 10-K/10-Q —
            # this guard didn't check `isinstance(report_date, str)` so
            # `len(123)` crashed with TypeError when upstream returned
            # a non-str. AND no YYYY-MM-DD format check, so malformed
            # `"2024-xx"` reached `int(report_date[:4])` later. Use
            # _is_valid_yyyy_mm_dd which does both type and format.
            missing_report_date = (
                not _is_valid_yyyy_mm_dd(report_date)
                or filing_20f.get("status") == "missing_report_date"
            )
            if missing_report_date:
                print(
                    "    [20-F] Skipping: upstream returned no report_date; "
                    "calendar-year guessing disabled (cross-fiscal-year unsafe)",
                    file=sys.stderr,
                )
                summary["validation"]["missing_items"].append(
                    "20-F:missing_report_date"
                )
                summary["latest_20f"] = None
                filing_20f = None

        if summary["latest_20f"]:
            filing_20f = summary["latest_20f"]
            report_date = filing_20f.get("report_date", "")  # fail-open-ok: missing_report_date guard above sets latest_20f=None (P0-c fix)
            year = int(report_date[:4])

            print("    Fetching 20-F items from SEC EDGAR...", file=sys.stderr)
            edgar_result = _track_child(fetch_filing_from_sec_edgar(
                filing_20f.get("url", ""), ticker, "20-F"
            ))
            edgar_items = edgar_result.data.get("items_metadata", {})
            edgar_content = edgar_result.data.get("content_dict", {})

            item_mapping = {
                "item_4": "item_1",
                "item_3": "item_1a",
                "item_5": "item_7",
            }
            content_mapping = {
                "20f_item_4": "10k_item_1",
                "20f_item_3": "10k_item_1a",
                "20f_item_5": "10k_item_7",
                "20f_revenue_notes": "10k_revenue_notes",
            }

            if edgar_items:
                mapped_items = {}
                for old_key, meta in edgar_items.items():
                    new_key = item_mapping.get(old_key, old_key)
                    mapped_items[new_key] = meta

                mapped_content = {}
                for old_key, text in edgar_content.items():
                    new_key = content_mapping.get(old_key, old_key)
                    mapped_content[new_key] = text

                summary["latest_10k"] = {
                    "report_period": report_date,
                    "filing_date": filing_20f.get("filing_date"),
                    "calendar_year": year,
                    "url": filing_20f.get("url", ""),
                    "accession_number": filing_20f.get("accession_number", ""),
                    "items": mapped_items,
                    "source": "sec_edgar_20f",
                    "original_filing_type": "20-F",
                }
                content_dict.update(mapped_content)

                for item_key, item_meta in mapped_items.items():
                    if item_key != "revenue_notes":
                        summary["validation"]["10k_items_status"][item_key] = {
                            "chars": item_meta.get("total_chars", 0),
                            "valid": item_meta.get("total_chars", 0)
                            >= MIN_FILING_ITEM_CHARS,
                        }
            else:
                # ISS-102 (Loop8): the FD `/filings/items` endpoint that
                # `fetch_filing_items_from_api` queries only ships 10-K
                # and 10-Q items — calling with `"20-F"` immediately
                # returns NOT_FOUND. The mapping logic below was
                # designed for a hypothetical 20-F-aware API path that
                # never shipped. Keep the call but log the limitation
                # explicitly (still tracked via _track_child so the
                # filing envelope's child severity sees the NOT_FOUND).
                print(
                    "    20-F content extraction failed; API fallback for "
                    "20-F not supported by upstream (calls return "
                    "NOT_FOUND but error gets tracked for severity)...",
                    file=sys.stderr,
                )
                # API fallback for 20-F (no upstream support; tracked NOT_FOUND)
                api_result = _track_child(fetch_filing_items_from_api(
                    ticker, "20-F", year
                ))
                api_items = api_result.data.get("items_metadata", {})
                api_content = api_result.data.get("content_dict", {})
                if api_content:
                    mapped_api_content = {}
                    mapped_api_items = {}
                    for old_key, text in api_content.items():
                        new_key = content_mapping.get(old_key, old_key)
                        mapped_api_content[new_key] = text
                        mapped_api_items[new_key] = {"total_chars": len(text)}
                    content_dict.update(mapped_api_content)
                    # Build filing summary (same structure as direct-EDGAR path)
                    summary["latest_10k"] = {
                        "report_period": report_date,
                        "filing_date": filing_20f.get("filing_date"),
                        "calendar_year": year,
                        "url": filing_20f.get("url", ""),
                        "accession_number": filing_20f.get("accession_number", ""),
                        "items": mapped_api_items,
                        "source": "api_fallback_20f",
                        "original_filing_type": "20-F",
                    }
                    for ik, im in mapped_api_items.items():
                        if ik != "revenue_notes":
                            summary["validation"]["10k_items_status"][ik] = {
                                "chars": im.get("total_chars", 0),
                                "valid": im.get("total_chars", 0) >= MIN_FILING_ITEM_CHARS,
                            }
                    print(
                        f"    20-F API fallback: {len(mapped_api_content)} items",
                        file=sys.stderr,
                    )
        else:
            print(
                "    6-K found but no 20-F - metadata only",
                file=sys.stderr,
            )

    # Step 3: Fetch 10-K items from SEC EDGAR
    if latest_10k:
        report_date = latest_10k.get("report_date", "")  # fail-open-ok: missing_report_date guard follows (I2/HIGH-3 fix)
        # Removed silent calendar-year fallback. Previously: when SEC
        # submissions / API / FMP didn't return a report_date, fetch
        # inferred year from datetime.now().year - 1. This broke on any
        # company whose fiscal year != calendar year (TTDKY fiscal-March,
        # Apple fiscal-September, ...). Now: fail-closed — skip the 10-K
        # block entirely so summary["latest_10k"] stays unset and the
        # required-item check downstream flags it as missing.
        # Mirrors the 10-Q block (HIGH-3 parity).
        # ISS-154 (Loop17 cycle 1 fresh-session-4) + ISS-220 SF-C
        # (Loop32 cycle 2): require report_date to be a valid
        # YYYY-MM-DD str. Pre-Loop17 a drifted upstream `report_date=123`
        # crashed at len() (fixed via isinstance guard). Pre-Loop32 a
        # malformed `"2024-xx"` slipped past `len >= 7` and crashed at
        # `int(report_date[:4])` 13 lines down. _is_valid_yyyy_mm_dd
        # does type + format in one call.
        missing_report_date = (
            not _is_valid_yyyy_mm_dd(report_date)
            or latest_10k.get("status") == "missing_report_date"
        )
        if missing_report_date:
            print(
                "    [10-K] Skipping: upstream returned no report_date; "
                "calendar-year guessing disabled (cross-fiscal-year unsafe)",
                file=sys.stderr,
            )
            summary["validation"]["missing_items"].append(
                "10-K:missing_report_date"
            )
            latest_10k = None

    if latest_10k:
        year = int(report_date[:4])
        accession_10k = latest_10k.get("accession_number", "")

        primary_url = latest_10k.get("url", "")
        print("    Fetching 10-K items from SEC EDGAR...", file=sys.stderr)
        edgar_result = _track_child(fetch_filing_from_sec_edgar(
            primary_url, ticker, "10-K"
        ))
        edgar_items = edgar_result.data.get("items_metadata", {})
        edgar_content = edgar_result.data.get("content_dict", {})

        source = "sec_edgar_direct"
        if not edgar_items:
            if fmp_api_key:
                fmp_results = _fmp_metadata(ticker, "10-K", limit=1)
                if fmp_results:
                    fmp_url = fmp_results[0].get("finalLink", "")
                    if fmp_url and fmp_url != primary_url:
                        print(
                            f"    Trying FMP alternative URL: {fmp_url[:80]}...",
                            file=sys.stderr,
                        )
                        edgar_result = _track_child(fetch_filing_from_sec_edgar(
                            fmp_url, ticker, "10-K"
                        ))
                        edgar_items = edgar_result.data.get("items_metadata", {})
                        edgar_content = edgar_result.data.get("content_dict", {})
                        if edgar_items:
                            source = "sec_edgar_via_fmp"

            if not edgar_items:
                print(
                    "    SEC EDGAR extraction failed, trying API /filings/items fallback...",
                    file=sys.stderr,
                )
                api_result = _track_child(fetch_filing_items_from_api(
                    ticker, "10-K", year
                ))
                edgar_items = api_result.data.get("items_metadata", {})
                edgar_content = api_result.data.get("content_dict", {})
                if edgar_items:
                    source = "api_filings_items"

        filing_date = _fmp_filing_date(ticker, "10-K", accession_10k)
        if filing_date:
            print(f"    10-K filing_date: {filing_date}", file=sys.stderr)

        summary["latest_10k"] = {
            "report_period": report_date,
            "filing_date": filing_date or latest_10k.get("filing_date"),
            "calendar_year": year,
            "url": latest_10k.get("url", ""),
            "accession_number": accession_10k,
            "items": edgar_items,
            "source": source,
        }
        content_dict.update(edgar_content)

        for item_key, item_meta in edgar_items.items():
            if item_key != "revenue_notes":
                summary["validation"]["10k_items_status"][item_key] = {
                    "chars": item_meta.get("total_chars", 0),
                    "valid": item_meta.get("total_chars", 0)
                    >= MIN_FILING_ITEM_CHARS,
                }

    # Check for missing required 10-K items
    if summary["latest_10k"]:
        for required_item in REQUIRED_10K_ITEMS:
            if required_item not in summary["latest_10k"].get("items", {}):
                summary["validation"]["missing_items"].append(
                    f"10-K:{required_item}"
                )
            elif (
                summary["latest_10k"]["items"][required_item].get(
                    "total_chars", 0
                )
                < MIN_FILING_ITEM_CHARS
            ):
                summary["validation"]["missing_items"].append(
                    f"10-K:{required_item}(insufficient content)"
                )

    # Step 4: Fetch 10-Q items
    if latest_10q:
        report_date = latest_10q.get("report_date", "")  # fail-open-ok: missing_report_date guard follows (Task 0.2/HIGH-3 fix)
        # Removed silent calendar-quarter fallback. Previously: when SEC
        # submissions / API / FMP didn't return a report_date, fetch
        # inferred year/quarter from the current calendar. This broke on
        # any company whose fiscal year != calendar year (TTDKY fiscal-
        # March, Apple fiscal-September, ...). Now: fail-closed — skip
        # the 10-Q block entirely so summary["latest_10q"] stays unset
        # and the required-item check downstream flags it as missing.
        # ISS-154 (Loop17) + ISS-220 SF-C (Loop32 cycle 2): require
        # YYYY-MM-DD via shared helper (type + format in one call).
        missing_report_date = (
            not _is_valid_yyyy_mm_dd(report_date)
            or latest_10q.get("status") == "missing_report_date"
        )
        if missing_report_date:
            print(
                "    [10-Q] Skipping: upstream returned no report_date; "
                "calendar-quarter guessing disabled (cross-fiscal-year unsafe)",
                file=sys.stderr,
            )
            summary["validation"]["missing_items"].append(
                "10-Q:missing_report_date"
            )
            latest_10q = None

    if latest_10q:
        calendar_year = int(report_date[:4])
        calendar_month = int(report_date[5:7])
        calendar_quarter = (calendar_month - 1) // 3 + 1
        accession_10q = latest_10q.get("accession_number", "")

        primary_url = latest_10q.get("url", "")
        print("    Fetching 10-Q items from SEC EDGAR...", file=sys.stderr)
        edgar_result = _track_child(fetch_filing_from_sec_edgar(
            primary_url, ticker, "10-Q"
        ))
        edgar_items = edgar_result.data.get("items_metadata", {})
        edgar_content = edgar_result.data.get("content_dict", {})

        source = "sec_edgar_direct"
        if not edgar_items:
            if fmp_api_key:
                fmp_results = _fmp_metadata(ticker, "10-Q", limit=1)
                if fmp_results:
                    fmp_url = fmp_results[0].get("finalLink", "")
                    if fmp_url and fmp_url != primary_url:
                        print(
                            f"    Trying FMP alternative URL: {fmp_url[:80]}...",
                            file=sys.stderr,
                        )
                        edgar_result = _track_child(fetch_filing_from_sec_edgar(
                            fmp_url, ticker, "10-Q"
                        ))
                        edgar_items = edgar_result.data.get("items_metadata", {})
                        edgar_content = edgar_result.data.get("content_dict", {})
                        if edgar_items:
                            source = "sec_edgar_via_fmp"

            if not edgar_items:
                print(
                    "    SEC EDGAR extraction failed, trying API /filings/items fallback...",
                    file=sys.stderr,
                )
                api_result = _track_child(fetch_filing_items_from_api(
                    ticker, "10-Q", calendar_year, calendar_quarter
                ))
                edgar_items = api_result.data.get("items_metadata", {})
                edgar_content = api_result.data.get("content_dict", {})
                if edgar_items:
                    source = "api_filings_items"

        if edgar_items:
            filing_date = _fmp_filing_date(ticker, "10-Q", accession_10q)
            if filing_date:
                print(f"    10-Q filing_date: {filing_date}", file=sys.stderr)

            summary["latest_10q"] = {
                "report_period": report_date,
                "filing_date": filing_date or latest_10q.get("filing_date"),
                # CALENDAR quarter/year of the period end (the FDS
                # /filings/items query key), NOT the fiscal quarter: S's
                # 2026-10-31 10-Q is FY2027 Q3 but calendar Q4 2026. The
                # fiscal label is `fiscal_period` in 02_financial_data.
                "calendar_year": calendar_year,
                "calendar_quarter": calendar_quarter,
                "url": latest_10q.get("url", ""),
                "accession_number": accession_10q,
                "items": edgar_items,
                "source": source,
            }
            content_dict.update(edgar_content)

            for item_key, item_meta in edgar_items.items():
                if item_key != "revenue_notes":
                    summary["validation"]["10q_items_status"][item_key] = {
                        "chars": item_meta.get("total_chars", 0),
                        "valid": item_meta.get("total_chars", 0)
                        >= MIN_FILING_ITEM_CHARS,
                    }

    # Check for missing required 10-Q items
    if summary["latest_10q"]:
        for required_item in REQUIRED_10Q_ITEMS:
            if required_item not in summary["latest_10q"].get("items", {}):
                summary["validation"]["missing_items"].append(
                    f"10-Q:{required_item}"
                )
            elif (
                summary["latest_10q"]["items"][required_item].get(
                    "total_chars", 0
                )
                < MIN_FILING_ITEM_CHARS
            ):
                summary["validation"]["missing_items"].append(
                    f"10-Q:{required_item}(insufficient content)"
                )

    # Determine status
    has_valid_10k = (
        summary["latest_10k"]
        and summary["latest_10k"].get("items")
        and all(
            item in summary["latest_10k"]["items"]
            for item in REQUIRED_10K_ITEMS
        )
        and all(
            summary["latest_10k"]["items"][item].get("total_chars", 0)
            >= MIN_FILING_ITEM_CHARS
            for item in REQUIRED_10K_ITEMS
        )
    )

    has_valid_10q = (
        summary["latest_10q"]
        and summary["latest_10q"].get("items")
        and all(
            item in summary["latest_10q"]["items"]
            for item in REQUIRED_10Q_ITEMS
        )
        and all(
            summary["latest_10q"]["items"][item].get("total_chars", 0)
            >= MIN_FILING_ITEM_CHARS
            for item in REQUIRED_10Q_ITEMS
        )
    )

    missing_count = len(summary["validation"]["missing_items"])

    # A foreign private issuer files 20-F annuals and 6-K interims — never a
    # 10-Q — and the 6-K is collected as metadata only, never mapped into
    # `latest_10q`. Requiring `has_valid_10q` unconditionally therefore
    # derived INCOMPLETE for every healthy 20-F filer, forever (fifteenth
    # cold round; post-round-13 that INCOMPLETE gates, a permanent entry
    # veto keyed to the issuer's legal filing cadence). A valid mapped 20-F
    # IS that issuer class's complete extractable filing set.
    quarterly_ok = has_valid_10q or not _filing_quarterly_expected(summary)
    if has_valid_10k and quarterly_ok and missing_count == 0:
        status = "PASSED"
    elif has_valid_10k and quarterly_ok and missing_count <= 1:
        status = "PARTIAL"
    elif has_valid_10k or summary["latest_10k"] or summary["latest_10q"]:
        status = "INCOMPLETE"
    else:
        status = "FAILED"

    print(
        f"    Filing validation: 10-K={has_valid_10k}, 10-Q={has_valid_10q}, "
        f"missing={summary['validation']['missing_items']}",
        file=sys.stderr,
    )

    # Map legacy 4-state to AdapterResult with meta side-channel for
    # INCOMPLETE preservation (envelope natively has 3 states).
    data = {"summary": summary, "content": content_dict}
    meta = {"source_hint": "filing_composite",
            "filing_status_legacy": status}
    src = "fetch._fetch_filing_data_impl"
    if status == "PASSED":
        return AdapterResult.passed(data=data, meta=meta)

    # ISS-051 (Loop3) + ISS-074 (Loop5): pick highest-severity child
    # error using centralized `severity_of_error` so filing/financials/
    # historical rank identically.
    from scripts.sources.adapter_result import severity_of_error
    if child_errors:
        primary = min(child_errors, key=severity_of_error)
        primary_code = primary.code
        primary_detail = (
            f"{status}: missing_count={missing_count}, "
            f"10K_valid={has_valid_10k}, 10Q_valid={has_valid_10q}; "
            f"primary child error: {primary.code.value}: {primary.detail}"
        )
        primary_retryable = primary.retryable
        primary_upstream = primary.upstream_status
    else:
        primary_code = ErrorCode.UPSTREAM_ERROR
        primary_detail = (
            f"{status}: missing_count={missing_count}, "
            f"10K_valid={has_valid_10k}, 10Q_valid={has_valid_10q}"
        )
        primary_retryable = True
        primary_upstream = None

    meta_with_children = dict(meta)
    if child_errors:
        meta_with_children["child_error_count"] = len(child_errors)

    # ISS-220 SF-A (Loop32 cycle 2): preserve full primary child metadata
    # via AdapterError.from_child_fields. Pre-fix the aggregator only
    # copied `code/detail/source/retryable/upstream_status`, dropping
    # `cause` and `shape_errors` — codex loop32 found the gap. When
    # there are no child errors (all-missing case), fall back to the
    # plain-constructor path; from_child_fields requires a primary.
    if child_errors:
        agg_error = AdapterError.from_child_fields(
            primary=primary,
            code=primary_code,
            source=src,
            detail=primary_detail,
            retryable=primary_retryable,
        )
    else:
        agg_error = AdapterError(
            code=primary_code,
            detail=primary_detail,
            source=src,
            retryable=primary_retryable,
            upstream_status=primary_upstream,
        )

    if status in ("PARTIAL", "INCOMPLETE"):
        return AdapterResult.partial(
            data=data,
            error=agg_error,
            meta=meta_with_children,
        )
    # FAILED — re-emit via failed_from_child for full metadata
    # preservation. agg_error already carries all child diagnostic
    # fields (built via from_child_fields above).
    return AdapterResult.failed_from_child(
        agg_error,
        source=src,
        detail=agg_error.detail or "both 10-K and 10-Q missing",
        data=data,
        meta=meta_with_children,
    )


# ---------------------------------------------------------------------------
# Beta fetch — yfinance lookup + price-history fallback
# ---------------------------------------------------------------------------

def _compute_beta_from_returns(
    daily_prices: list,
    market_prices: list,
) -> Optional[float]:
    """Compute beta from daily price returns via covariance/variance.

    Both inputs are lists of dicts with 'close' field, oldest-first.
    Returns None if insufficient data or computation fails.
    """
    if len(daily_prices) < 60 or len(market_prices) < 60:
        return None

    # Build date-indexed return maps
    def _returns(prices):
        out = {}
        for i in range(1, len(prices)):
            prev_close = prices[i - 1].get("close")
            cur_close = prices[i].get("close")
            date = prices[i].get("date") or prices[i].get("time", "")
            date = str(date)[:10]
            # Strict numeric check — truthy-string close (e.g. "N/A") would
            # pass the `and` guard and crash the subtraction with TypeError.
            # Same upstream-contamination pattern as historical_multiples.py:116.
            if (
                isinstance(prev_close, (int, float))
                and not isinstance(prev_close, bool)
                and isinstance(cur_close, (int, float))
                and not isinstance(cur_close, bool)
                and prev_close > 0
                and date
            ):
                out[date] = (cur_close - prev_close) / prev_close
        return out

    stock_ret = _returns(daily_prices)
    mkt_ret = _returns(market_prices)

    # Align on common dates
    common = sorted(set(stock_ret) & set(mkt_ret))
    if len(common) < 40:
        return None

    s = [stock_ret[d] for d in common]
    m = [mkt_ret[d] for d in common]

    n = len(common)
    mean_s = sum(s) / n
    mean_m = sum(m) / n
    cov = sum((s[i] - mean_s) * (m[i] - mean_m) for i in range(n)) / (n - 1)
    var_m = sum((m[i] - mean_m) ** 2 for i in range(n)) / (n - 1)

    if var_m == 0:
        return None

    return round(cov / var_m, 3)


def _fetch_beta(ticker: str, historical_data: dict) -> dict:
    """Fetch equity beta: yfinance first, then compute from price history.

    Returns a dict with value, source, and any warnings.
    """
    result: dict = {"value": None, "source": None, "warnings": []}

    try:
        import yfinance as _yf
    except ImportError:
        result["source"] = "unavailable"
        result["warnings"].append("yfinance not installed — beta unavailable")
        return result

    # ISS-145 (Loop15 cycle 1 fresh-session-2): validate ticker before
    # the yfinance call below. yfinance interpolates the ticker into
    # URL paths; without this guard a malformed CLI / portfolio-config
    # ticker (e.g. "../path", whitespace, percent-encoded chars) reaches
    # yfinance HTTP layer. adr/detect.detect_adr_market_data already
    # follows this pattern; beta path was missed.
    from scripts.sources.yfinance_guard import (
        validate_yfinance_ticker as _validate_yf_ticker,
        InvalidTickerError as _InvalidTickerError,
    )
    try:
        ticker = _validate_yf_ticker(ticker)
    except _InvalidTickerError as _ite:
        result["source"] = "unavailable"
        result["warnings"].append(
            f"yfinance ticker rejected by validator: {_ite}"
        )
        return result

    # ISS-146 (Loop15 cycle 1 fresh-session-2): _yfinance_safe_msg sanitizes
    # yfinance exception text (cookies, crumbs, local cache paths, URLs).
    # Other yfinance call sites already use this; _fetch_beta's two
    # warning paths were leaking raw exception text into 01_price_data.json.
    from scripts.sources.yahoo_finance import _yfinance_safe_msg

    # ISS-180 (Loop24 cycle 1 fresh-session-11): finite-numeric guard.
    # Pre-fix `isinstance(yf_beta, (int, float)) and yf_beta > 0`
    # accepted bool (True > 0 is True; bool is int subclass) coercing
    # to 1.0, AND accepted float('inf') / float('nan') (NaN > 0 is
    # False but NaN bypassed via != comparison drift). Save_json then
    # uses default allow_nan=True so Inf would land as literal
    # "Infinity" in 01_price_data.json. Reject bool + non-finite.
    import math as _math
    from scripts.sources.common import is_bool_like

    def _safe_finite_beta(v):
        if v is None or is_bool_like(v):
            return None
        if not isinstance(v, (int, float)):
            return None
        if not _math.isfinite(v):
            return None
        if v <= 0:
            return None
        return float(v)

    # Attempt 1: yfinance .info.beta
    try:
        info = yfinance_call(lambda: _yf.Ticker(ticker).info)
        yf_beta = info.get("beta") if info else None
        safe = _safe_finite_beta(yf_beta)
        if safe is not None:
            result["value"] = round(safe, 3)
            result["source"] = "yfinance"
            return result
    except Exception as e:
        result["warnings"].append(
            f"yfinance .info.beta lookup failed: {_yfinance_safe_msg(e)}"
        )

    # Attempt 2: compute from daily price returns vs SPY
    daily_prices = historical_data.get("daily", [])
    if daily_prices and len(daily_prices) >= 60:
        try:
            dates = [p.get("date") or p.get("time", "") for p in daily_prices]
            dates = [str(d)[:10] for d in dates if d]
            if dates:
                start = min(dates)
                end = max(dates)
                spy = yfinance_call(lambda: _yf.download(
                    "SPY", start=start, end=end,
                    progress=False, auto_adjust=True,
                ))
                if spy is not None and len(spy) >= 40:
                    # ISS-180 (Loop24): finite-numeric guard on SPY closes
                    # too. Pre-fix `float(close_val)` would coerce bool to
                    # 1.0/0.0 and propagate NaN/Inf through to
                    # _compute_beta_from_returns, which only checked
                    # `isinstance(_, (int, float))` (no isfinite). Reject
                    # bool + non-finite at the conversion boundary; skip
                    # the bar if the close isn't a clean finite numeric.
                    spy_prices = []
                    for idx, row in spy.iterrows():
                        close_val = row.get("Close")
                        if hasattr(close_val, "item"):
                            close_val = close_val.item()
                        if close_val is None or is_bool_like(close_val):
                            continue
                        if not isinstance(close_val, (int, float)):
                            continue
                        if not _math.isfinite(close_val):
                            continue
                        spy_prices.append({
                            "date": str(idx.date()),
                            "close": float(close_val),
                        })
                    computed = _compute_beta_from_returns(daily_prices, spy_prices)
                    # ISS-180: also guard the computed beta against NaN
                    # propagation through the covariance math (zero variance
                    # path returns None, but pathological inputs can still
                    # yield non-finite outputs in edge cases).
                    if (
                        computed is not None
                        and isinstance(computed, (int, float))
                        and not is_bool_like(computed)
                        and _math.isfinite(computed)
                    ):
                        result["value"] = computed
                        result["source"] = "computed_from_daily_returns"
                        n_days = len(daily_prices)
                        if n_days < 250:
                            result["warnings"].append(
                                f"Only {n_days} trading days — beta unreliable "
                                f"(prefer 1Y+ / 250+ days)"
                            )
                        return result
        except Exception as e:
            # ISS-146 (Loop15): same _yfinance_safe_msg sanitization as
            # the .info.beta path above — yfinance download exceptions
            # can also embed cookies/crumbs/cache-paths.
            result["warnings"].append(
                f"Beta computation failed: {_yfinance_safe_msg(e)}"
            )

    result["value"] = None
    result["source"] = "unavailable"
    result["warnings"].append(
        "No beta available — yfinance returned None and insufficient "
        "price history for computation"
    )
    return result


# ---------------------------------------------------------------------------
# DL2 T23: _derive_category_status — single synthesis point
# ---------------------------------------------------------------------------

# v18 widened Literal: filing consolidation passes legacy 4-state strings
# via override_status to preserve INCOMPLETE (which AdapterResult cannot
# natively express). Previous {SKIPPED, CIRCUIT_BREAKER} Literal would be
# a type-narrowing bug for the filing case.
_OverrideStatus = Literal[
    "SKIPPED", "CIRCUIT_BREAKER",
    "PASSED", "PARTIAL", "INCOMPLETE", "FAILED",
]


def derive_overall_validation_status(category_statuses: Dict) -> str:
    """Top-level `00_validation.status` from the per-category map.

    ONE implementation (producer-consumer rule #3), shared by the fetch
    pipeline and the two-phase validation merge that
    `scripts.score_business.step data` runs (probe-2 C2 — the
    merge previously kept phase-2's SUBSET-LOCAL top-level status as
    terminal truth, so a clean merged category map stayed labeled PARTIAL
    and contradicted its own categories).

    Matrix (unchanged semantics, extracted from the inline block):
    - critical categories = price / metrics / financials / filing; any
      FAILED or CIRCUIT_BREAKER → FAILED; all PASSED → PASSED; any
      INCOMPLETE → INCOMPLETE; else PARTIAL. eps_validation contributes
      when non-PASSED/non-SKIPPED (ISS-120 lineage).
    - non-critical categories (historical/macro_rates/company/news/insider/
      analyst_estimates/earnings/institutional/segmented_revenues/
      growth_stock_mode) downgrade a top-level PASSED to PARTIAL when
      FAILED/PARTIAL/INCOMPLETE (ISS-120/130/131, ISS-220 4.26) —
      "PASSED means everything attempted succeeded".
    """
    def _st(key):
        entry = category_statuses.get(key)
        return entry.get("status") if isinstance(entry, dict) else None

    critical_statuses = [
        _st("price"), _st("metrics"), _st("financials"), _st("filing"),
    ]
    eps_status = _st("eps_validation")
    if eps_status and eps_status not in ("PASSED", "SKIPPED"):
        critical_statuses.append(eps_status)

    if "FAILED" in critical_statuses or "CIRCUIT_BREAKER" in critical_statuses:
        final_status = "FAILED"
    elif any(s is None for s in critical_statuses):
        # Round-25 F3: a MISSING critical category must not vacuous-pass.
        # The old `if s` filter dropped absent entries before the all(),
        # so derive({}) — or a truncated map keeping only filing:PASSED —
        # returned PASSED, certifying data sources that were never
        # validated. Absent critical evidence = INCOMPLETE.
        final_status = "INCOMPLETE"
    elif all(s == "PASSED" for s in critical_statuses):
        final_status = "PASSED"
    elif "INCOMPLETE" in critical_statuses:
        final_status = "INCOMPLETE"
    else:
        final_status = "PARTIAL"

    non_critical_keys = (
        "historical", "macro_rates", "company", "news", "insider",
        "analyst_estimates", "earnings", "institutional",
        "segmented_revenues",
        "growth_stock_mode",
    )
    if final_status == "PASSED":
        for nk in non_critical_keys:
            if _st(nk) in ("FAILED", "PARTIAL", "INCOMPLETE"):
                final_status = "PARTIAL"
                break
    return final_status


def _derive_category_status(
    result=None,
    *,
    override_status: Optional[str] = None,
    reason: Optional[str] = None,
    extra_keys: Optional[Dict] = None,
) -> Dict:
    """Single synthesis point for category_statuses[category].

    Handles all 6 status values:
    - PASSED / PARTIAL / FAILED from `AdapterResult.status`
    - SKIPPED / CIRCUIT_BREAKER from fetch.py orchestration overrides
    - INCOMPLETE legacy 4-state passthrough via override_status side-channel

    Argument precedence (override-wins):
    - At least one of `result` or `override_status` is required.
    - When BOTH are non-None, `override_status` wins for the `status`
      field. `result.error` and `result.meta.truncated` are NOT
      propagated in that case — the override-status branch is a
      pure-orchestration write where the caller has already decided the
      status semantics. Callsites that want the AdapterResult's
      error_code/error_detail should pass `override_status=None` (and let
      the result branch run) or `override_status=result.status`
      explicitly. Real callsites in fetch.py (price-freshness,
      filing-consolidation) rely on this override-wins behavior.

    extra_keys: preserve pre-migration per-category custom keys (e.g.,
      daily_count/weekly_count for historical, article_count for news).
      Spread-merged LAST and CANNOT contain "status" key (raises
      ValueError to force explicit override_status path).
    reason: only populated when non-None AND override_status path taken.
    """
    if extra_keys is not None and "status" in extra_keys:
        raise ValueError(
            "_derive_category_status: 'status' in extra_keys is "
            "ambiguous; use override_status= instead"
        )
    # ISS-220 4.31 (Loop38 cycle 1, iter7): runtime allowlist guard.
    # `override_status` is typed as Optional[str] (not Literal) for
    # signature ergonomics, but the documented contract is the
    # _OverrideStatus enum. Pre-fix a typo would silently emit a
    # malformed status value into category_statuses → downstream
    # consumers iterating `non_critical_keys` couldn't recognize the
    # status. Reject at function entry so misuse fails loudly.
    if override_status is not None and override_status not in (
        "SKIPPED", "CIRCUIT_BREAKER",
        "PASSED", "PARTIAL", "INCOMPLETE", "FAILED",
    ):
        raise ValueError(
            f"_derive_category_status: override_status must be one of "
            f"_OverrideStatus literal values; got {override_status!r}"
        )
    if override_status is not None:
        entry: Dict = {"status": override_status}
        if reason is not None:
            entry["reason"] = reason
        if extra_keys:
            entry.update(extra_keys)
        return entry
    if result is None:
        raise ValueError(
            "_derive_category_status: at least one of `result` or "
            "`override_status` required"
        )
    entry = {"status": result.status}
    if result.error is not None:
        entry["error_code"] = result.error.code.value
        entry["error_detail"] = result.error.detail
    truncated = result.meta.get("truncated", False)
    if truncated:
        entry["truncated"] = truncated
    if extra_keys:
        entry.update(extra_keys)
    return entry


# ---------------------------------------------------------------------------
# DL2 T10: merge_fallback_outcome helper
# ---------------------------------------------------------------------------

# v4 correction (Codex Cycle 1 Phase 3d H2): pre-migration yfinance
# fallback wrote category_statuses for only 3 categories —
# `{financials, metrics, company}`. BUT the pre-migration
# `yfinance_summary["fills"]` dict legitimately contains a 4th key
# `"analyst"` (analyst estimates fills), preserved in
# `YfinanceFallbackOutcome.fills` for faithful `run_meta.json`
# serialization via `to_run_meta_dict()`.
#
# Three sets:
#   - _YF_FALLBACK_MERGE_SET: writes category_statuses. 3 keys.
#   - _YF_FALLBACK_EXPECTED_NO_MERGE_SET: expected in fills for
#     run_meta but must NOT mutate category_statuses (currently {analyst}).
#   - Anything else: truly unexpected → fail loudly (producer bug).

_YF_FALLBACK_MERGE_SET = frozenset({"financials", "metrics", "company"})
_YF_FALLBACK_EXPECTED_NO_MERGE_SET = frozenset({"analyst"})


def merge_fallback_outcome(
    category_statuses: dict,
    outcome,
) -> None:
    """Single entry point for applying yfinance fallback fills to
    category_statuses. Replaces the cross-module mutation previously
    in yahoo_finance.py:_run_yfinance_fallback_impl.

    Merges `category_statuses` for exactly
    `{financials, metrics, company}` (pre-migration mutation surface).
    Silently skips expected-but-non-mutating fills (currently
    `{analyst}` — analyst fills appear in run_meta via
    `to_run_meta_dict()` but the pre-migration code path does NOT
    modify category_statuses for analyst).

    Raises AssertionError only for TRULY unknown fill keys — those in
    neither set. Such a key is a producer contract violation.

    Preserves pre-existing keys in each category dict via spread-first
    merge (spec §What does NOT change enumerated fields).
    """
    known = _YF_FALLBACK_MERGE_SET | _YF_FALLBACK_EXPECTED_NO_MERGE_SET
    for category, update in outcome.fills.items():
        if category not in known:
            raise AssertionError(
                f"merge_fallback_outcome: unknown fill category "
                f"{category!r}. Known: "
                f"merge={sorted(_YF_FALLBACK_MERGE_SET)}, "
                f"no-merge={sorted(_YF_FALLBACK_EXPECTED_NO_MERGE_SET)}. "
                f"New categories require updating this contract + "
                f"Slice-7 snapshot (if mutating) in the same commit."
            )
        if category not in _YF_FALLBACK_MERGE_SET:
            continue
        if update.filled and update.category_status is not None:
            existing = category_statuses.get(category, {})
            merged = {
                **existing,
                **update.category_status,
            }
            # 2026-05-29 dual-API (codex): preserve FMP provenance. The FMP
            # fallback runs BEFORE yfinance; if it already filled this
            # category, yfinance may only have patched residual gaps (e.g.
            # a null P/E that re-triggers `metrics_empty`). Don't relabel the
            # primary source — keep `data_source="fmp_fallback"`. Symmetric to
            # the analyst-status guard in _main_impl.
            if existing.get("data_source") == "fmp_fallback":
                merged["data_source"] = "fmp_fallback"
            # ISS-054 (Loop3 backlog): when fallback flips status to
            # PASSED, drop stale error_code/error_detail from the
            # pre-existing failed envelope. Otherwise the merged dict
            # has `status="PASSED"` alongside `error_code="rate_limit"`
            # — contradictory observability state.
            # yfinance fills only EMPTY families; an FDS family whose paging
            # stopped with a link still set is still short after it, so a
            # confirmed truncation keeps the category PARTIAL with its error.
            if (merged.get("status") == "PASSED"
                    and existing.get("truncated") == "confirmed"):
                merged["status"] = "PARTIAL"
            if merged.get("status") == "PASSED":
                merged.pop("error_code", None)
                merged.pop("error_detail", None)
            category_statuses[category] = merged


# ---------------------------------------------------------------------------
# DL3a T10: _reconcile_financials_currency helper
# ---------------------------------------------------------------------------


def _reconcile_financials_currency(financial_output: dict) -> None:
    """§3.2 row 2 reconciliation — covers None AND UNKNOWN per FIX-4.1.

    Normalizes per-row currency fields in place (None / UNKNOWN → stays
    sentinel), then asserts currency consistency across all statement rows.

    Raises SchemaError if:
    - Two known ISO codes disagree (e.g. USD vs JPY in same file)
    - Known ISO co-exists with any non-ISO sentinel (None or UNKNOWN)
    """
    from scripts.sources.common import normalize_currency
    from scripts.schemas.errors import SchemaError

    stmt_lists = [
        financial_output.get("income_statements", []) or [],
        financial_output.get("balance_sheets", []) or [],
        financial_output.get("cash_flows", []) or [],
    ]

    # Normalize each row's currency in place
    for stmt_list in stmt_lists:
        for row in stmt_list:
            if isinstance(row, dict):
                row["currency"] = normalize_currency(row.get("currency"))

    all_observed = {
        row.get("currency")
        for stmt_list in stmt_lists
        for row in stmt_list
        if isinstance(row, dict)
    }
    known_iso = {c for c in all_observed if c is not None and c != "UNKNOWN"}
    if len(known_iso) > 1:
        raise SchemaError(
            "02_financial_data.json", "currency",
            f"row currency disagreement: {sorted(known_iso)}"
        )
    non_iso_sentinels = {c for c in all_observed if c is None or c == "UNKNOWN"}
    if known_iso and non_iso_sentinels:
        raise SchemaError(
            "02_financial_data.json", "currency",
            f"row currency mixed known {sorted(known_iso)} with non-ISO sentinels "
            f"{sorted((s if s is not None else 'None') for s in non_iso_sentinels)} — "
            f"row[0] consumer gate insufficient (loop3 cycle-4 FIX-4.1)"
        )

    # NOTE: mixed-currency detection + repair does NOT run here but on the rows
    # that are saved — see `_repair_financials_currency_marker`.


# ---------------------------------------------------------------------------
# _main_impl -- core orchestration
# ---------------------------------------------------------------------------

def _resolve_requested_categories(
    categories_arg: Optional[str],
) -> Tuple[Optional[set], set]:
    """Parse `--categories` into `(requested_or_None, unknown_values)`.

    DL7 #2 — fail-open-silent-category-gating: unknown values must be rejected
    before any category-gated work begins. Empty-after-strip (e.g.
    `--categories ""`) parses to an empty set and must fall back to "fetch
    all"; leaving it as the empty set would silently mean "fetch nothing".

    Split out of `_main_impl` so the guard is directly assertable. It was
    previously reachable only by spawning a real `scripts.fetch` subprocess,
    which meant its accepted-value test hit the live APIs and could only fail
    inside a narrow timing window — deleting the guard outright would have
    left that test green.
    """
    if not categories_arg:
        return None, set()
    requested = {c.strip() for c in categories_arg.split(",") if c.strip()}
    if not requested:
        return None, set()
    return requested, requested - KNOWN_CATEGORIES


def _main_impl(
    args: argparse.Namespace,
    fetch_filing_data_fn: Optional[Callable] = None,
    run_yfinance_fallback_fn: Optional[Callable] = None,
    fetch_filing_metadata_from_fmp_fn: Optional[Callable] = None,
    run_fmp_fallback_fn: Optional[Callable] = None,
    fetch_segmented_from_fmp_fn: Optional[Callable] = None,
    fetch_insider_from_fmp_fn: Optional[Callable] = None,
) -> int:
    """Core implementation accepting injected callables.

    Args:
        args: Parsed CLI arguments (from parse_args()).
        fetch_filing_data_fn: Filing data fetcher returning AdapterResult
            with ``data={"summary": ..., "content": ...}`` and
            ``meta["filing_status_legacy"]`` (legacy 4-state). Signature:
            ``(ticker, is_adr=False, ...) -> AdapterResult``. Callers
            consume ``filing_result.data / .meta / .status`` (NOT
            unpacked tuple — pre-DL2 the contract was a 3-tuple, but
            DL2 migration moved this to AdapterResult; ISS-220 Loop40
            Arch-1 docstring sync).
        run_yfinance_fallback_fn: yfinance fallback orchestrator.
            Signature: ``(ticker, financials, metrics, company, analyst)
            -> YfinanceFallbackOutcome``. Pre-DL2 took a 6th
            ``category_statuses`` parameter; DL2 refactor (loop20
            Task 10) removed cross-module mutation — now returns
            structured outcome via ``merge_fallback_outcome``.
        fetch_filing_metadata_from_fmp_fn: FMP metadata fetcher (reserved for
            ``_fetch_filing_data_impl`` wiring).
        run_fmp_fallback_fn: FMP financial-data fallback orchestrator (2026-05-29
            dual-API integration). Signature: ``(ticker, *, financials_data,
            metrics_data, analyst_data, earnings_combined, want_financials,
            want_metrics, want_analyst, want_earnings) -> FmpFallbackOutcome``.
            Runs BEFORE the yfinance fallback so FMP (higher-quality, 8 clean
            quarters incl. standalone fiscal Q4) is preferred for the
            categories FDS starves; None disables it.

    Returns:
        Exit code (0 = success, 1 = failure).
    """
    # ------------------------------------------------------------------
    # Lazy imports -- keep module-level clean for testability
    # ------------------------------------------------------------------
    from scripts.sources.financial_datasets import (
        fetch_price_data,
        fetch_metrics_data,
        fetch_financial_statements,
        fetch_company_data,
        fetch_news_data,
        fetch_insider_data,
        FD_STATEMENT_LIMIT,
        fetch_analyst_estimates,
        fetch_earnings_snapshot,
        fetch_institutional_ownership,
        fetch_interest_rates_snapshot,
        fetch_interest_rates_historical,
        fetch_segmented_revenues,
    )
    from scripts.sources.yahoo_finance import fetch_historical_prices
    from scripts.adr.detect import (
        detect_adr_market_data,
    )
    from scripts.adr.correct import (
        compute_adr_valuation_correction,
        compute_adr_eps_check,
    )
    from scripts.adr.profile import resolve_adr_profile
    from scripts.schemas.adr_profile import AdrProfile
    from scripts.schemas.errors import SchemaError
    from scripts.normalize import (
        validate_price_freshness,
        validate_price_range,
        validate_financial_freshness,
        validate_fiscal_period_format,
        validate_eps_consistency,
    )

    # ------------------------------------------------------------------
    # 0. Setup
    # ------------------------------------------------------------------
    ticker = args.ticker.upper()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _dir_state_before = _dir_state(output_dir)

    if args.system_date:
        try:
            system_date = datetime.strptime(args.system_date, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            print(
                f"fetch: invalid --system-date format '{args.system_date}' "
                f"(expected YYYY-MM-DD, e.g. 2026-03-22)",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        system_date = datetime.now(timezone.utc)

    system_date_str = system_date.strftime("%Y-%m-%d")

    print(f"{'=' * 60}", file=sys.stderr)
    print(f"Comprehensive Data Fetch (v7): {ticker}", file=sys.stderr)
    print(f"System Date: {system_date_str}", file=sys.stderr)
    print(f"Output Directory: {output_dir}", file=sys.stderr)
    print(f"{'=' * 60}", file=sys.stderr)

    category_statuses: Dict = {}
    circuit_breaker_triggered = False
    circuit_breaker_reason: Optional[str] = None

    # ------------------------------------------------------------------
    # Delta-era: category gating (subset fetch)
    # ------------------------------------------------------------------
    requested_categories, _unknown_categories = _resolve_requested_categories(
        getattr(args, "categories", None)
    )
    if _unknown_categories:
        print(
            f"FATAL: unknown categories: {sorted(_unknown_categories)}. "
            f"Known: {sorted(KNOWN_CATEGORIES)}",
            file=sys.stderr,
        )
        sys.exit(2)

    def _should_fetch(cat_prefix: str) -> bool:
        if requested_categories is None:
            return True
        return cat_prefix in requested_categories

    def _inputs_fetched(statuses: Dict, *needed: str) -> bool:
        """True iff every needed category was actually attempted (not SKIPPED)."""
        for cat in needed:
            st = statuses.get(cat, {}).get("status")
            if st in (None, "SKIPPED"):
                return False
        return True

    # Defaults for variables that may be skipped; tail writes use these when
    # a category is not fetched (and only when the output file is absent).
    price_data: Dict = {}
    price_status = "SKIPPED"
    historical_data: Dict = {}
    historical_status = "SKIPPED"
    metrics_data: Dict = {}
    metrics_status = "SKIPPED"
    financials_data: Dict = {}
    financials_status = "SKIPPED"
    company_data: Dict = {}
    company_status = "SKIPPED"
    is_adr = False
    sector = ""
    is_tech_stock = False
    news_data: Dict = {}
    news_status = "SKIPPED"
    filing_summary: Dict = {}
    filing_content: Dict = {}
    filing_status = "SKIPPED"
    segmented_data: Dict = {}
    segmented_status = "SKIPPED"
    insider_data: Dict = {}
    insider_status = "SKIPPED"
    analyst_data: Dict = {}
    analyst_status = "SKIPPED"
    earnings_data: Dict = {}
    earnings_status = "SKIPPED"
    press_data: Dict = {}
    press_status = "SKIPPED"
    earnings_combined: Dict = {
        "earnings": {},
        "press_releases": [],
        "press_releases_count": 0,
    }
    institutional_data: Dict = {}
    institutional_status = "SKIPPED"
    macro_rates_data: Dict = {
        "current_rates": [],
        "fed_history": [],
        "fed_history_count": 0,
    }
    rates_snap_status = "SKIPPED"
    rates_hist_status = "SKIPPED"

    # ==================================================================
    # Category A2: Historical Prices (fetched FIRST -- 6mo chart contains
    # meta block reused by Category A to avoid a redundant 5d API call)
    # ==================================================================
    _raw_daily_chart = None
    _split_record = build_split_record(None)
    if _should_fetch("01_price_data"):
        print("\n[A2] Fetching Historical Prices...", file=sys.stderr)
        historical_result = fetch_historical_prices(ticker)
        historical_data = historical_result.data.get("result", {})
        _raw_daily_chart = historical_result.data.get("raw_daily_chart", {})
        _split_record = build_split_record(
            _raw_daily_chart, historical_result.data.get("raw_weekly_split_chart"))
        historical_status = historical_result.status
        category_statuses["historical"] = _derive_category_status(
            historical_result,
            extra_keys={
                "daily_count": historical_data.get("daily_count", 0),
                "weekly_count": historical_data.get("weekly_count", 0),
                "has_sma_20": "sma_20" in historical_data,
                "has_sma_50": "sma_50" in historical_data,
            },
        )
        print(
            f"    Status: {historical_status} "
            f"(Daily: {historical_data.get('daily_count', 0)}, "
            f"Weekly: {historical_data.get('weekly_count', 0)})",
            file=sys.stderr,
        )
    else:
        category_statuses["historical"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[A2] Historical Prices SKIPPED (not in --categories)", file=sys.stderr)

    # ==================================================================
    # Category A: Price Data (CRITICAL) -- reuse 6mo chart when available
    # ==================================================================
    if not _should_fetch("01_price_data"):
        category_statuses["price"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[A] Price Data SKIPPED (not in --categories)", file=sys.stderr)
    else:
        print("\n[A] Fetching Price Data...", file=sys.stderr)
        price_result = fetch_price_data(
            ticker,
            prefetched_chart=_raw_daily_chart if _raw_daily_chart else None,
        )
        price_data = price_result.data

        if price_result.status != "FAILED":
            freshness_status, time_diff, freshness_msg = validate_price_freshness(
                price_data, system_date
            )
            if freshness_status == "CIRCUIT_BREAKER":
                circuit_breaker_triggered = True
                circuit_breaker_reason = freshness_msg
                category_statuses["price"] = _derive_category_status(
                    override_status="CIRCUIT_BREAKER",
                    extra_keys={
                        "time_diff_days": time_diff,
                        "message": freshness_msg,
                    },
                )
            else:
                range_status, range_msg = validate_price_range(price_data)
                # ISS-009 (Cycle 4 backlog): map freshness "WARNING" → 6-state
                # vocabulary "PARTIAL" (data is fine but with caveats; the
                # original "WARNING" string is preserved in extra_keys for
                # observability). "FAILED" stays as-is — that maps to the
                # canonical FAILED state. Pre-fix, raw "WARNING" leaked into
                # category_statuses[*]["status"] which is documented as a
                # 6-value enum (SKIPPED/CIRCUIT_BREAKER/PASSED/PARTIAL/
                # INCOMPLETE/FAILED).
                if freshness_status == "WARNING" and price_result.status != "WARNING":
                    effective_status = "PARTIAL"
                elif freshness_status == "FAILED" and freshness_status != price_result.status:
                    effective_status = "FAILED"
                elif range_status == "FAILED":
                    # Non-positive current price (sixteenth cold round). The
                    # range check used to be metadata-only, so a 0.0 price
                    # with a fresh timestamp kept the CRITICAL price category
                    # PASSED and out of meta.degraded_categories. PARTIAL,
                    # not FAILED — the payload's other fields (52-week range,
                    # volume) are real content; the CURRENT price is what a
                    # decision cannot use. Only range FAILED promotes: the
                    # WARNING cases (52-week deviation, inverted bounds) are
                    # sanity caveats and a breakout past the 52-week high is
                    # the strategy's core entry shape.
                    effective_status = "PARTIAL"
                else:
                    effective_status = None
                category_statuses["price"] = _derive_category_status(
                    price_result,
                    override_status=effective_status,
                    extra_keys={
                        "time_diff_days": time_diff,
                        "freshness_status": freshness_status,
                        "freshness_message": freshness_msg,
                        "range_status": range_status,
                        "range_message": range_msg,
                    },
                )
        else:
            category_statuses["price"] = _derive_category_status(
                price_result,
                extra_keys={"message": "Price fetch failed"},
            )

        print(f"    Status: {category_statuses['price']['status']}", file=sys.stderr)

    # ------------------------------------------------------------------
    # CIRCUIT BREAKER check
    # ------------------------------------------------------------------
    if circuit_breaker_triggered:
        print(f"\n{'=' * 60}", file=sys.stderr)
        print("CIRCUIT BREAKER TRIGGERED!", file=sys.stderr)
        print(f"Reason: {circuit_breaker_reason}", file=sys.stderr)
        print(f"{'=' * 60}", file=sys.stderr)

        validation = {
            "status": "CIRCUIT_BREAKER",
            "system_date": system_date_str,
            "validated_at": datetime.now(timezone.utc).isoformat(),
            "ticker": ticker,
            "is_adr": False,
            "is_tech_stock": False,
            "sector": None,
            "growth_stock_mode": None,
            "yfinance_fallback": None,
            "eps_consistency": None,
            "adr_valuation_correction": None,
            "circuit_breaker_reason": circuit_breaker_reason,
            "tier_decided": args.tier_decided,
            "categories": category_statuses,
        }
        save_json(validation, output_dir / "00_validation.json")
        # Save price data for post-mortem debugging (already fetched before breaker)
        save_json(
            {"snapshot": price_data, "historical": historical_data},
            output_dir / "01_price_data.json",
        )
        print(
            json.dumps(
                {"status": "CIRCUIT_BREAKER", "reason": circuit_breaker_reason}
            )
        )
        return 1

    # ==================================================================
    # Category B: Metrics Snapshot (CRITICAL)
    # ==================================================================
    if _should_fetch("02_financial_data"):
        print("\n[B] Fetching Metrics Snapshot...", file=sys.stderr)
        metrics_result = fetch_metrics_data(ticker)
        metrics_data = metrics_result.data
        category_statuses["metrics"] = _derive_category_status(metrics_result)
        print(f"    Status: {metrics_result.status}", file=sys.stderr)
    else:
        category_statuses["metrics"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[B] Metrics Snapshot SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category C: Financial Statements (CRITICAL)
    # ==================================================================
    if _should_fetch("02_financial_data"):
        print("\n[C] Fetching Financial Statements...", file=sys.stderr)
        financials_result = fetch_financial_statements(ticker)
        financials_data = financials_result.data
        # R15 + Codex review: guard against non-dict data; also fix status
        if not isinstance(financials_data, dict):
            financials_data = {}
        _inc = financials_data.get("income_statements", [])
        _bal = financials_data.get("balance_sheets", [])
        _cf = financials_data.get("cash_flows", [])
        category_statuses["financials"] = _derive_category_status(
            financials_result,
            extra_keys={
                "income_count": len(_inc),
                "balance_count": len(_bal),
                "cashflow_count": len(_cf),
                "latest_period": _inc[0].get("report_period") if _inc else None,
                # Counts alone read as complete; the request beside them
                # shows a shortfall (S 20261209: 10 of 16, PASSED).
                "rows_requested": FD_STATEMENT_LIMIT,
            },
        )
        print(
            f"    Status: {financials_result.status} "
            f"(Income: {len(_inc)}, "
            f"Balance: {len(_bal)}, "
            f"CashFlow: {len(_cf)})",
            file=sys.stderr,
        )
    else:
        category_statuses["financials"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[C] Financial Statements SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category D: Company Data (IMPORTANT)
    # ==================================================================
    # Company metadata travels with 03_company_news.json output file; gate
    # on that category prefix.
    if _should_fetch("03_company_news"):
        print("\n[D] Fetching Company Data...", file=sys.stderr)
        company_result = fetch_company_data(ticker)
        company_data = company_result.data
        is_adr = company_data.get("is_adr", False)
        sector = company_data.get("sector") or ""
        is_tech_stock = any(kw in sector for kw in ["Technology", "Semiconductors"])
        category_statuses["company"] = _derive_category_status(company_result)
        print(f"    Status: {company_result.status}", file=sys.stderr)
        if is_adr:
            print(
                f"    ADR detected: category='{company_data.get('category')}'",
                file=sys.stderr,
            )
        if is_tech_stock:
            print(f"    Tech stock detected: sector='{sector}'", file=sys.stderr)
    else:
        category_statuses["company"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[D] Company Data SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category E: News Data (IMPORTANT)
    # ==================================================================
    if _should_fetch("03_company_news"):
        print("\n[E] Fetching News Data...", file=sys.stderr)
        # Financial Datasets API caps news limit at 10. Clamp user input
        # to avoid HTTP 400 that silently turns into empty news_data and
        # (downstream) classifier_input_healthy=False → fail-open partial.
        _news_limit = min(args.news_limit, 10)
        if _news_limit != args.news_limit:
            print(f"    (clamped --news-limit {args.news_limit} → 10 per FD API cap)",
                  file=sys.stderr)
        news_result = fetch_news_data(ticker, limit=_news_limit)
        if not isinstance(news_result.data, dict):
            news_data = {}
        else:
            news_data = news_result.data
        category_statuses["news"] = _derive_category_status(
            news_result,
            extra_keys={
                "article_count": news_data.get("count", 0),
                "latest_date": news_data.get("latest_date"),
                # Provenance the 03 file already carries (PL 20261210:
                # source finnhub_fallback in 03, absent here).
                **({"data_source": news_data["source"]}
                   if news_data.get("source") else {}),
            },
        )
        print(
            f"    Status: {news_result.status} ({news_data.get('count', 0)} articles)",
            file=sys.stderr,
        )
    else:
        category_statuses["news"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[E] News Data SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category F: Filing Data (CRITICAL)
    # ==================================================================
    # 05_filing_* family (summary + content markdown + intelligence).
    _fetch_filing_category = any(
        _should_fetch(p) for p in (
            "05_filing_summary", "05_filing_content", "05_filing",
        )
    ) if requested_categories is not None else True
    if _fetch_filing_category:
        print("\n[F] Fetching Filing Data (CRITICAL)...", file=sys.stderr)
        if fetch_filing_data_fn is None:
            fetch_filing_data_fn = _fetch_filing_data_impl
        filing_result = fetch_filing_data_fn(ticker, is_adr=is_adr)
        filing_summary = filing_result.data.get("summary", {})
        filing_content = filing_result.data.get("content", {})
        # v17: read 4-state legacy status from meta side-channel
        # (envelope natively has 3 states; producer packs INCOMPLETE here).
        filing_status = filing_result.meta.get(
            "filing_status_legacy", filing_result.status,
        )
    else:
        print("\n[F] Filing Data SKIPPED", file=sys.stderr)
        filing_summary, filing_content, filing_status = {}, {}, "SKIPPED"
    if not isinstance(filing_summary, dict):
        filing_summary = {}
    if not isinstance(filing_content, dict):
        filing_content = {}

    # Filter non-string values to prevent len() crash on malformed adapter output
    filing_content = {k: v for k, v in filing_content.items() if isinstance(v, str)}
    total_filing_chars = sum(len(c) for c in filing_content.values())
    items_detail = {k: len(v) for k, v in filing_content.items()}
    # Reconcile filing_summary with what was actually persisted (authoritative)
    if isinstance(filing_summary.get("validation"), dict):
        filing_summary["validation"]["persisted_items"] = sorted(filing_content.keys())
        # Update missing_items to reflect only items missing from PERSISTED content
        configured_required = filing_summary["validation"].get("required_items", [])
        if configured_required:
            actual_missing = [
                item for item in configured_required
                if not any(item.lower() in k.lower() for k in filing_content)
            ]
            filing_summary["validation"]["missing_items"] = actual_missing
    # Prune summary filing-type entries if their content was filtered out
    for ftype_key in ("latest_10k", "latest_10q", "latest_20f", "latest_6k"):
        ftype_data = filing_summary.get(ftype_key)
        if isinstance(ftype_data, dict) and ftype_data.get("items"):
            prefix = ftype_key.replace("latest_", "").replace("-", "")
            has_any = any(k.startswith(prefix) for k in filing_content)
            if not has_any:
                ftype_data["items"] = {}
                ftype_data["_filtered"] = "content removed during sanitization"

    # Derive filing presence from PERSISTED content, not just summary metadata
    has_10k = bool(filing_summary.get("latest_10k")) and any(
        k.startswith("10k") for k in filing_content
    )
    has_10q = bool(filing_summary.get("latest_10q")) and any(
        k.startswith("10q") for k in filing_content
    )
    has_20f = bool(filing_summary.get("latest_20f")) and any(
        k.startswith("20f") for k in filing_content
    )
    has_6k = bool(filing_summary.get("latest_6k")) and any(
        k.startswith("6k") for k in filing_content
    )

    # ISS-097 (Loop7): ADR fallback remaps 20-F content keys to 10-K
    # equivalents (sec_edgar_20f / api_fallback_20f source markers in
    # latest_10k). Persisted prefixes lose the 20-F provenance, so
    # `has_20f` becomes False even though the underlying data WAS 20-F.
    # Recover provenance from `latest_10k.original_filing_type` so
    # observability accurately reports "this was a 20-F filing remapped
    # to 10-K shape for ADR".
    latest_10k_meta = filing_summary.get("latest_10k") or {}
    original_filing_type = latest_10k_meta.get("original_filing_type")
    original_has_20f = (original_filing_type == "20-F") or has_20f
    latest_10q_meta = filing_summary.get("latest_10q") or {}
    original_has_6k = (
        latest_10q_meta.get("original_filing_type") == "6-K"
    ) or has_6k

    if has_10k:
        annual_type = "10-K"
    elif has_20f:
        annual_type = "20-F"
    else:
        annual_type = None

    if has_10q:
        quarterly_type = "10-Q"
    elif has_6k:
        quarterly_type = "6-K"
    else:
        quarterly_type = None

    filing_validation = filing_summary.get("validation", {})
    # R15 T9: recheck filing_status after sanitization -- if all content removed,
    # the original status is stale
    if filing_status == "PASSED" and not has_10k and not has_10q and not has_20f and not has_6k:
        filing_status = "INCOMPLETE"
    if _fetch_filing_category:
        # ISS-019 fix: when override_status equals the result envelope's
        # error-bearing state (FAILED/PARTIAL with error attached), the
        # override-wins helper branch drops error.code / error.detail. For
        # the filing case, the override is just preserving the legacy
        # 4-state — observability needs the producer's error info.
        # Propagate via extra_keys when present.
        filing_extra_keys = {
            "has_10k": has_10k,
            "has_10q": has_10q,
            "has_20f": has_20f,
            "has_6k": has_6k,
            "filing_type_used": {
                "annual": annual_type,
                "quarterly": quarterly_type,
            },
            "filing_provenance": {
                # ISS-097 (Loop7): use original_has_* derived from
                # latest_10k.original_filing_type so 20-F remap is
                # preserved across has_20f-from-prefix collapse.
                "original_has_20f": original_has_20f,
                "original_has_6k": original_has_6k,
                "note": ("20-F/6-K content remapped to 10k/10q keys for "
                         "downstream compat" if (original_has_20f or original_has_6k) else None),
            },
            "total_filing_chars": total_filing_chars,
            "items_detail": items_detail,
            "missing_items": filing_validation.get("missing_items", []),
            "retry_attempts": filing_validation.get("retry_attempts", 0),
        }
        # ISS-019: propagate envelope error info through extra_keys when
        # override path drops it. Real filing FAILED scenarios (transport,
        # SSRF, oversize, schema drift) carry error.code/detail that
        # otherwise vanish from category_statuses["filing"].
        if filing_result.error is not None:
            filing_extra_keys.setdefault(
                "error_code", filing_result.error.code.value,
            )
            filing_extra_keys.setdefault(
                "error_detail", filing_result.error.detail,
            )
        category_statuses["filing"] = _derive_category_status(
            filing_result,
            override_status=filing_status,
            extra_keys=filing_extra_keys,
        )

        print(f"    Status: {filing_status}", file=sys.stderr)
        print(
            f"    10-K: {has_10k}, 10-Q: {has_10q}, 20-F: {has_20f}, 6-K: {has_6k}",
            file=sys.stderr,
        )
        print(f"    Total chars: {total_filing_chars:,}", file=sys.stderr)
        if filing_validation.get("missing_items"):
            print(
                f"    Missing: {filing_validation['missing_items']}",
                file=sys.stderr,
            )
    else:
        # SKIPPED path — no filing_result reference (not bound on this branch)
        category_statuses["filing"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )

    # ==================================================================
    # Category F2: Segmented Revenues
    # ==================================================================
    # Gated on financial data because segmented revenues fold into
    # 02_financial_data.json's 'segmented_revenues' field.
    if _should_fetch("02_financial_data"):
        print("\n[F2] Fetching Segmented Revenues...", file=sys.stderr)
        segmented_result = fetch_segmented_revenues(ticker)
        # FDS `/financials/segments` answers HTTP 400 ("Invalid ticker") for
        # every name outside its segmentation coverage — AAPL included — so
        # this category degraded to PARTIAL and the revenue mix fell back to
        # prose-scraped filing notes. Try FMP's structured segmentation before
        # accepting that. FMP misses foreign ADRs, which stay FAILED and reach
        # the filing-notes promotion below unchanged.
        segmented_source = None
        if segmented_result.status == "FAILED" and fetch_segmented_from_fmp_fn:
            fmp_segmented = fetch_segmented_from_fmp_fn(ticker)
            if fmp_segmented is not None and fmp_segmented.status == "PASSED":
                segmented_result = fmp_segmented
                segmented_source = "fmp_fallback"
                print("    FMP segmentation fallback: filled", file=sys.stderr)
        segmented_data = segmented_result.data if isinstance(segmented_result.data, dict) else {}
        # `filing_content` is populated ONLY when Category F ran in THIS
        # process. It is empty whenever the caller scoped --categories to a
        # set that excludes the filing (score-business's phase-1 probe does
        # exactly that), in which case no promotion can be decided here and
        # the merge settles it later from the filing entry's `items_detail`.
        # The rule itself lives in cli_utils so both sites share ONE
        # implementation (`.claude/rules/producer-consumer.md` §3).
        has_10k_revenue_notes, has_10q_revenue_notes = revenue_notes_availability(
            filing_content
        )
        category_statuses["segmented_revenues"] = promote_segmented_on_filing_notes(
            _derive_category_status(
                segmented_result,
                extra_keys={
                    "periods": segmented_data.get("periods", 0),
                    **({"data_source": segmented_source} if segmented_source else {}),
                },
            ),
            has_10k=has_10k_revenue_notes,
            has_10q=has_10q_revenue_notes,
        )
        if category_statuses["segmented_revenues"].get("source") == "filing_revenue_notes":
            print(
                "    Status: PARTIAL "
                "(API empty, promoted via Filing Revenue Notes fallback)",
                file=sys.stderr,
            )
        else:
            print(
                f"    Status: {segmented_result.status} "
                f"({segmented_data.get('periods', 0)} periods)",
                file=sys.stderr,
            )
    else:
        category_statuses["segmented_revenues"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[F2] Segmented Revenues SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category G: Insider Data (AUXILIARY)
    # ==================================================================
    if _should_fetch("04_insider_data"):
        print("\n[G] Fetching Insider Data...", file=sys.stderr)
        # FMP first: 100 rows a page, where FDS serves 10, so it alone reaches
        # back the six months the events prompt asks for.
        insider_result = (fetch_insider_from_fmp_fn(ticker, system_date_str)
                          if fetch_insider_from_fmp_fn else None)
        if insider_result is None or insider_result.status == "FAILED":
            if insider_result is not None:
                print(f"    FMP insider trades refused: {insider_result.error.code.value} "
                      f"{insider_result.error.detail}", file=sys.stderr)
            insider_result = fetch_insider_data(ticker, as_of=system_date_str)
        insider_data = insider_result.data if isinstance(insider_result.data, dict) else {}
        category_statuses["insider"] = _derive_category_status(
            insider_result,
            extra_keys={
                "trade_count": insider_data.get("count", 0),
                "summary": insider_data.get("summary", {}),
                # `window_start` to `window_end` is what the summary totals
                # span; `six_months_complete` says whether it is whole.
                **({"coverage": insider_data["coverage"]}
                   if isinstance(insider_data.get("coverage"), dict) else {}),
            },
        )
        print(
            f"    Status: {insider_result.status} ({insider_data.get('count', 0)} trades kept)",
            file=sys.stderr,
        )
    else:
        category_statuses["insider"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[G] Insider Data SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category I: Analyst Estimates (AUXILIARY)
    # ==================================================================
    if _should_fetch("06_analyst_estimates"):
        print("\n[I] Fetching Analyst Estimates...", file=sys.stderr)
        analyst_result = fetch_analyst_estimates(ticker)
        analyst_data = analyst_result.data if isinstance(analyst_result.data, dict) else {}
        category_statuses["analyst_estimates"] = _derive_category_status(
            analyst_result,
            extra_keys={
                "count": analyst_data.get("count", 0),
            },
        )
        print(
            f"    Status: {analyst_result.status} ({analyst_data.get('count', 0)} periods)",
            file=sys.stderr,
        )
    else:
        category_statuses["analyst_estimates"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[I] Analyst Estimates SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category J: Earnings Data (AUXILIARY)
    # ==================================================================
    if _should_fetch("07_earnings"):
        print("\n[J] Fetching Earnings Data...", file=sys.stderr)
        from scripts.sources.common import normalize_currency as _normalize_currency_j
        earnings_result = fetch_earnings_snapshot(ticker)
        earnings_data = earnings_result.data if isinstance(earnings_result.data, dict) else {}
        # 2026-07-26: the `/earnings/press-releases` fetch was REMOVED. The FDS
        # endpoint is retired (HTTP 404 "the endpoint does not exist"), so it
        # failed on every run — and via the ISS-011 combined-status matrix that
        # single dead call pinned the whole `earnings` category at PARTIAL,
        # which in turn kept every fetch off a clean PASSED. Nothing consumed
        # the data: no prompt, skill, rule, or script reads `press_releases`
        # (only `audit_fail_open`'s numeric-suffix allowlist mentions the count
        # field). Replacing it with a SEC 8-K EX-99.1 adapter would have added
        # a money-path adapter to feed a field with no reader — the machinery
        # CLAUDE.md's anti-ratchet guard exists to prevent. The keys are kept
        # (empty) so the artifact shape is unchanged for anything reading it
        # positionally.
        earnings_combined = {
            "earnings": earnings_data,
            "currency": _normalize_currency_j(earnings_data.get("currency")),
            "press_releases": [],
            "press_releases_count": 0,
        }
        category_statuses["earnings"] = _derive_category_status(earnings_result)
        print(
            f"    Earnings: {earnings_result.status} "
            f"(period={earnings_data.get('report_period', '?')})",
            file=sys.stderr,
        )
    else:
        category_statuses["earnings"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[J] Earnings Data SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category K: Institutional Ownership (AUXILIARY)
    # ==================================================================
    if _should_fetch("08_institutional"):
        print("\n[K] Fetching Institutional Ownership...", file=sys.stderr)
        institutional_result = fetch_institutional_ownership(ticker)
        institutional_data = (
            institutional_result.data
            if isinstance(institutional_result.data, dict)
            else {}
        )
        category_statuses["institutional"] = _derive_category_status(
            institutional_result,
            extra_keys={
                "count": institutional_data.get("count", 0),
            },
        )
        print(
            f"    Status: {institutional_result.status} "
            f"({institutional_data.get('count', 0)} holders)",
            file=sys.stderr,
        )
    else:
        category_statuses["institutional"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[K] Institutional Ownership SKIPPED", file=sys.stderr)

    # ==================================================================
    # Category L: Macro Interest Rates (AUXILIARY)
    # ==================================================================
    if _should_fetch("09_macro_rates"):
        print("\n[L] Fetching Macro Interest Rates...", file=sys.stderr)
        rates_snap_result = fetch_interest_rates_snapshot()
        rates_snapshot = rates_snap_result.data if isinstance(rates_snap_result.data, dict) else {}
        two_years_ago = (system_date - timedelta(days=730)).strftime("%Y-%m-%d")
        rates_hist_result = fetch_interest_rates_historical("FED", two_years_ago)
        rates_historical = (
            rates_hist_result.data if isinstance(rates_hist_result.data, dict) else {}
        )
        macro_rates_data = {
            "current_rates": rates_snapshot.get("rates", []),
            "fed_history": rates_historical.get("rates", []),
            "fed_history_count": rates_historical.get("count", 0),
        }
        if isinstance(rates_historical.get("coverage"), dict):
            macro_rates_data["fed_history_coverage"] = rates_historical["coverage"]
        # Probe 1D: 10Y treasury yield for the CAPM risk-free. Failure is
        # tolerated (extract_fcf falls back to the FED policy rate with a
        # documented proxy warning) — the treasury leg must never fail the
        # whole macro-rates category.
        from scripts.sources.yahoo_finance import fetch_treasury_yield_10y
        t10y_result = fetch_treasury_yield_10y()
        if isinstance(t10y_result.data, dict) and \
                t10y_result.data.get("us_10y") is not None:
            macro_rates_data["us_10y"] = t10y_result.data["us_10y"]
        # ISS-103 (Loop8): combined-status matrix. Pre-fix top-level
        # "status" tracked only the snapshot result; historical FAILED
        # was demoted to extra_key. Now apply same matrix as earnings
        # (ISS-011): both PASSED → PASSED, mixed → PARTIAL, both FAILED
        # → FAILED. Surface historical error info via extra_keys.
        snap_status = rates_snap_result.status
        hist_status = rates_hist_result.status
        if snap_status == "PASSED" and hist_status == "PASSED":
            macro_combined_status = None  # let envelope drive
        elif snap_status == "FAILED" and hist_status == "FAILED":
            macro_combined_status = "FAILED"
        else:
            macro_combined_status = "PARTIAL"
        macro_extra = {
            "historical_status": hist_status,
            "banks_count": len(rates_snapshot.get("rates", [])),
            # Info-only: treasury leg failure never downgrades the category
            # (extract_fcf has a documented FED-proxy fallback).
            "treasury_10y_status": t10y_result.status,
        }
        if rates_hist_result.error is not None:
            macro_extra["historical_error_code"] = rates_hist_result.error.code.value
            macro_extra["historical_error_detail"] = rates_hist_result.error.detail
        # ISS-220 SF-H (Loop35 cycle 1): same canonical-top-level
        # promotion as earnings combined-status site above. Pre-fix
        # only snapshot (primary) error promoted; historical (secondary)
        # error stayed nested under historical_error_code only.
        if macro_combined_status is not None:
            primary_err = rates_snap_result.error
            secondary_err = rates_hist_result.error
            chosen_err = primary_err if primary_err is not None else secondary_err
            if chosen_err is not None:
                macro_extra["error_code"] = chosen_err.code.value
                macro_extra["error_detail"] = chosen_err.detail
        category_statuses["macro_rates"] = _derive_category_status(
            rates_snap_result,
            override_status=macro_combined_status,
            extra_keys=macro_extra,
        )
        print(
            f"    Snapshot: {rates_snap_result.status} "
            f"({len(rates_snapshot.get('rates', []))} banks)",
            file=sys.stderr,
        )
        print(
            f"    FED history: {rates_hist_result.status} "
            f"({rates_historical.get('count', 0)} data points)",
            file=sys.stderr,
        )
    else:
        category_statuses["macro_rates"] = _derive_category_status(
            override_status="SKIPPED",
            reason="not in --categories",
        )
        print("\n[L] Macro Interest Rates SKIPPED", file=sys.stderr)

    # ==================================================================
    # FMP FINANCIAL-DATA FALLBACK (2026-05-29 dual-API integration)
    # ==================================================================
    # Runs BEFORE the yfinance fallback so FMP — higher-quality, structured,
    # 8 clean quarters INCLUDING the standalone fiscal Q4 that FDS omits for
    # non-Dec-FYE issuers — is preferred for the categories FDS starves
    # (financials / metrics / analyst estimates / earnings). The yfinance
    # pass that follows still fills anything FMP left empty (each per-category
    # check is emptiness-gated), so the two compose without clobbering.
    # See docs/superpowers/plans/2026-05-29-fmp-dual-api-fallback.md.
    fmp_fallback_summary = None
    _fmp_wanted = (
        _inputs_fetched(category_statuses, "financials")
        or _inputs_fetched(category_statuses, "metrics")
        or _inputs_fetched(category_statuses, "analyst_estimates")
        or _inputs_fetched(category_statuses, "earnings")
    )
    if run_fmp_fallback_fn is not None and _fmp_wanted:
        try:
            fmp_outcome = run_fmp_fallback_fn(
                ticker,
                financials_data=financials_data,
                metrics_data=metrics_data,
                analyst_data=analyst_data,
                earnings_combined=earnings_combined,
                want_financials=_inputs_fetched(category_statuses, "financials"),
                want_metrics=_inputs_fetched(category_statuses, "metrics"),
                want_analyst=_inputs_fetched(category_statuses, "analyst_estimates"),
                want_earnings=_inputs_fetched(category_statuses, "earnings"),
                as_of_date=system_date_str,
            )
            financials_data = fmp_outcome.financials_data
            metrics_data = fmp_outcome.metrics_data
            analyst_data = fmp_outcome.analyst_data
            earnings_combined = fmp_outcome.earnings_combined
            # Merge per-category status updates (provenance: fmp_fallback).
            # Producer-consumer rule #1: keys match the category_statuses
            # vocabulary used elsewhere (financials/metrics/analyst_estimates/
            # earnings).
            for _cat, _upd in fmp_outcome.status_updates.items():
                category_statuses[_cat] = _upd
            fmp_fallback_summary = fmp_outcome.to_run_meta_dict()
            for _cat, _fill in fmp_outcome.fills.items():
                if _fill.get("filled"):
                    print(f"    FMP fallback filled {_cat}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — fallback must never sink the run
            # The FMP fetchers already scrub + envelope their own errors
            # (adapter_error_from_exception with _fmp_redact_variants) and the
            # orchestrator never re-raises them, so a raw escape here is a
            # programming error, not a network message. Log ONLY the exception
            # type — never str(e) — so an unscrubbed URL/key can't leak even in
            # that bug path (the api key is closed over in the wrapper and is
            # not in this scope to redact against).
            print(f"[ERROR] FMP fallback crashed: {type(e).__name__}", file=sys.stderr)
            fmp_fallback_summary = {
                "attempted": True, "available": False,
                "reason": "fallback exception",
                "error_type": type(e).__name__, "fills": {},
            }

    # ==================================================================
    # YFINANCE FALLBACK
    # ==================================================================
    # Only run if the categories the fallback REPAIRS were actually
    # fetched. Pre-Loop33 the gate also required `analyst_estimates`,
    # which made subset fetches that legitimately skipped analyst (e.g.
    # `--categories financials,company`) ineligible for fallback even
    # though financials/metrics/company could still be repaired. The
    # analyst path inside `_run_yfinance_fallback_impl` is internally
    # optional (skipped if yf object is unavailable), so dropping it
    # from the gate broadens fallback coverage without fabricating
    # statuses (each per-category fill checks its own input emptiness).
    # ISS-220 4.14 (Loop33 cycle 1).
    _yf_inputs_ready = _inputs_fetched(
        category_statuses, "financials", "metrics", "company",
    )
    # Taken before the call, which fills the same dict in place. The fallback
    # discards a row that carries "error", so nothing in one counts.
    _pre_yahoo_fields = frozenset(
        f for f in _CAP_OR_EV_FIELDS
        if metrics_data and "error" not in metrics_data
        and metrics_data.get(f) is not None)
    if run_yfinance_fallback_fn is not None and _yf_inputs_ready:
        try:
            fallback_outcome = run_yfinance_fallback_fn(
                ticker,
                financials_data,
                metrics_data,
                company_data,
                analyst_data,
            )
            assert isinstance(fallback_outcome, YfinanceFallbackOutcome), (
                f"expected YfinanceFallbackOutcome, got "
                f"{type(fallback_outcome).__name__}"
            )
            merge_fallback_outcome(category_statuses, fallback_outcome)
            financials_data = fallback_outcome.financials_data
            metrics_data = fallback_outcome.metrics_data
            company_data = fallback_outcome.company_data
            analyst_data = fallback_outcome.analyst_data
            yfinance_summary = fallback_outcome.to_run_meta_dict()
            # ISS-220 4.24 (Loop36 cycle 1): sync analyst_estimates
            # category_status to reflect fallback fills. Producer
            # (yahoo_finance.py:1839) sets analyst fallback
            # category_status=None — `merge_fallback_outcome` does
            # NOT write to category_statuses["analyst_estimates"],
            # so it stays at the pre-fallback FAILED/PARTIAL value
            # even though analyst_data has been fresh-filled.
            #
            # Decision rule (R-D1 reviewer):
            #   filled=False → unchanged
            #   filled=True + both sub-fields populated → PASSED
            #   filled=True + only some sub-fields → PARTIAL
            analyst_fill = fallback_outcome.fills.get("analyst")
            # 2026-05-29 dual-API: do NOT clobber an FMP-sourced provenance.
            # The FMP fallback (which runs first) may have already filled the
            # consensus `estimates` array and stamped data_source=fmp_fallback.
            # yfinance only ADDS the supplementary `yfinance_analyst` price
            # targets/recommendations sub-dict — that enrichment must not
            # rewrite the estimates' provenance back to yfinance_fallback.
            _analyst_is_fmp = (
                category_statuses.get("analyst_estimates", {}).get("data_source")
                == "fmp_fallback"
            )
            if analyst_fill is not None and analyst_fill.filled and not _analyst_is_fmp:
                # Thirty-first cold round: the yfinance analyst fill only
                # ever ADDS the supplementary price-targets/recommendations
                # sub-dict — never consensus `estimates` rows — so REWRITING
                # the category on its strength destroyed the structural-
                # absence record: an FDS not_found that FMP had confirmed
                # absent was promoted to PASSED, the consensus post-pass
                # demoted that to PARTIAL, and PARTIAL sits outside the
                # FAILED-scoped exemption — a permanent entry veto minted by
                # a SUCCESSFUL enrichment (strictly worse than the fill
                # failing). Keep the primary's status and error_code — the
                # exemption and the post-pass both key on them — and record
                # the enrichment as provenance beside them.
                yf_analyst = analyst_data.get("yfinance_analyst", {})
                _prior_analyst = category_statuses.get("analyst_estimates")
                if isinstance(_prior_analyst, dict):
                    category_statuses["analyst_estimates"] = {
                        **_prior_analyst,
                        "yfinance_extras": sorted(
                            k for k in ("price_targets", "recommendations")
                            if k in yf_analyst),
                    }
        except Exception as e:
            # ISS-220 4.30 (Loop36 cycle 1): sym-ext gap of 4.12.
            # Outer except path persisted raw `str(e)` to stderr +
            # yfinance_summary["error"]; yfinance exception text
            # may carry cookies/crumbs/cache home paths. Route
            # through `_yfinance_safe_msg` so this fallback-side
            # log path matches the canonical mapper's scrub.
            from scripts.sources.yahoo_finance import _yfinance_safe_msg
            scrubbed = _yfinance_safe_msg(e)
            print(f"[ERROR] yfinance fallback crashed: {scrubbed}", file=sys.stderr)
            yfinance_summary = {
                "attempted": True, "available": False,
                "reason": "fallback exception",
                "error": scrubbed, "fills": {},
            }
    else:
        _skip_reason = (
            "inputs skipped by --categories"
            if not _yf_inputs_ready else "yfinance fallback not wired"
        )
        yfinance_summary = {
            "attempted": False,
            "available": False,
            "reason": _skip_reason,
            "fills": {},
        }

    # Recompute derived flags after yfinance fallback may have filled company data
    raw_is_adr = company_data.get("is_adr", is_adr)
    if isinstance(raw_is_adr, str):  # pattern-x-ok: defensive numpy.bool_/JSON-true drift rebuild per ISS-141/ISS-220 SF-D
        is_adr = raw_is_adr.strip().lower() in ("1", "true", "yes")  # pattern-x-ok: defensive numpy.bool_/JSON-true drift rebuild per ISS-141/ISS-220 SF-D
    else:
        is_adr = bool(raw_is_adr)
    sector = company_data.get("sector") or sector
    is_tech_stock = any(kw in str(sector) for kw in ["Technology", "Semiconductors"])

    # After the post-fallback raw_is_adr defensive rebuild closes. Runs
    # UNCONDITIONALLY regardless of whether yfinance fallback fired. Placed
    # BEFORE H-block ADR consumers (L2400+) read financials_data.
    _reconcile_financials_currency(financials_data)

    # Compute _eps_inputs_ready EARLY so resolver caller-side gate can reference it.
    # Spec §3.5 "Single canonical resolver call".
    #
    # **Spec→code divergence corrected here** (Cycle 2 Phase 4 finding): spec §3.5
    # behavior matrix row 3 claims "company FAILED → _eps_inputs_ready=False
    # (forced — _inputs_fetched flags 'company' as not-fetched)". Verified
    # (`scripts/fetch.py:1513-1519`): `_inputs_fetched` returns True for FAILED
    # status — only None/SKIPPED disqualify. So the spec's matrix is wrong; the
    # raw `_inputs_fetched(...)` predicate would let company-FAILED through.
    # Mitigation: compute a stricter STRICT predicate locally that also
    # disqualifies FAILED for the H-block gate, and use that for both the
    # resolver gate AND consumer gating.
    _eps_inputs_ready_raw = _inputs_fetched(
        category_statuses, "financials", "metrics", "price", "company",
    )
    _company_status = (category_statuses.get("company") or {}).get("status")
    # Strict variant: ALL four inputs are non-FAILED, non-SKIPPED, non-None.
    _eps_inputs_ready = _eps_inputs_ready_raw and all(
        (category_statuses.get(c) or {}).get("status") not in (None, "SKIPPED", "FAILED")
        for c in ("financials", "metrics", "price", "company")
    )

    # Caller-side gate: resolver is called ONLY when 03_company_news was fetched
    # AND company-fetch did not fail (Mode A-only per FIX-006).
    # `category_statuses[cat]` is a dict (see existing fetch.py:2014 etc), NOT an
    # object with a `.status` attribute — codex Cycle 1 C-6 finding. Use dict access.
    #
    # Subset-fetch refresh semantics (spec §8 clarification): when a user runs
    # `fetch --categories 03_company_news` (CLAUDE.md-documented ADR refresh
    # workflow), company_data is present but _eps_inputs_ready=False (other
    # EPS inputs are SKIPPED). In that case the resolver still DERIVES + WRITES
    # adr_profile.json from the fresh company_data — required so the CLI ADR
    # workflow (`adr/correct.py --adr-profile data/adr_profile.json`) reads
    # a current profile. Spec §8 "produced exactly when _eps_inputs_ready=True"
    # means "Mode A only, no Mode B-internal LOAD of a prior file"; it does
    # NOT mean "only run resolver in full-fetch". The `require=` arg controls
    # whether derive failure raises — full-fetch raises, subset-fetch returns
    # None silently.
    profile: Optional[AdrProfile] = None
    if _should_fetch("03_company_news") and _company_status != "FAILED":
        profile = resolve_adr_profile(
            ticker=ticker,
            company_data=company_data,
            output_dir=output_dir,
            as_of_date=system_date_str,
            require=_eps_inputs_ready,
        )

    # Belt-and-suspenders: catches future resolver bugs. With the strict
    # _eps_inputs_ready predicate, company-FAILED case correctly evaluates
    # _eps_inputs_ready=False, so this guard does NOT fire on that case — it
    # only fires if some FUTURE refactor breaks the resolver call.
    if _eps_inputs_ready and profile is None:
        raise SchemaError(
            "adr_profile.json", "<missing>",
            f"ADR-aware EPS consumers ready to run but no AdrProfile was derived. "
            f"This indicates a resolver-gate bug — both should fail-close together. "
            f"Run `python3 -m scripts.fetch -t {ticker} -o {output_dir} "
            f"--categories 03_company_news` and investigate."
        )

    # The adr_profile detector is authoritative for ADR status — it overrides
    # company_data.is_adr (which can be False for a known ADR like MRAAY).
    # Placed after profile resolution and BEFORE all ADR-gated consumers
    # (validation.is_adr write, market_cap reconciliation, ADR per-share paths).
    is_adr = _resolve_is_adr(profile, is_adr)
    # Without a profile, is_adr=False means "not known", not "no ADR".
    _adr_status_known = profile is not None

    # H (codex Loop review): a subset fetch (no 03_company_news) can't run the
    # live ADR detector, leaving profile=None and is_adr=False even for a known
    # ADR — which would let the market_cap reconciliation wrongly fire (ADR price
    # × ordinary shares). Before any ADR-gated consumer, consult a persisted
    # adr_profile.json from a prior full fetch. Only UPGRADES to True (never
    # downgrades) — a known ADR stays an ADR across subset fetches.
    if profile is None and not is_adr:
        _prior_profile_path = output_dir / "adr_profile.json"
        if _prior_profile_path.exists():
            try:
                # Use the typed loader with expected_ticker so a stale/foreign
                # adr_profile.json can't upgrade the wrong ticker (Pattern Y;
                # codex Loop review R5).
                from scripts.schemas.adr_profile import load_adr_profile
                _pp = load_adr_profile(_prior_profile_path, expected_ticker=ticker)
                _adr_status_known = True
                if bool(getattr(_pp, "is_adr", False)):
                    is_adr = True
            except (OSError, ValueError, SchemaError):
                pass

    # Read before the cap is settled, which needs it. Settling changes no input
    # of it.
    _basis_check = _snapshot_basis_check(metrics_data, financials_data, _split_record)
    # Before the EPS checks, which read the snapshot P/E this may rescale
    # (SNDK 20260522: a stale cap made P/E x EPS miss the price by 55%). When
    # those checks are skipped it runs at the save instead. Once per run: a
    # second pass would compare the cap with a share count the first refused.
    if _eps_inputs_ready:
        _settle_market_cap(price_data, metrics_data, company_data, financials_data,
                           is_adr=is_adr, split_record=_split_record,
                           basis_check=_basis_check,
                           pre_yahoo_fields=_pre_yahoo_fields)

    # ==================================================================
    # Category H: EPS Data Validation (requires financials+metrics+price+company)
    # ==================================================================
    # Defaults for variables produced by the H block so downstream references
    # (validation_data, save logic) remain safe when skipped.
    financial_freshness = {"status": "SKIPPED", "message": "inputs not fetched"}
    fiscal_format = {"status": "SKIPPED", "message": "inputs not fetched"}
    eps_consistency = {"status": "SKIPPED", "checks": {}, "warnings": []}
    adr_valuation = {"needs_correction": False}
    adr_eps = {}
    adr_classification = classify_ticker(ticker)
    company_mcap = company_data.get("market_cap") if company_data else None

    if not _eps_inputs_ready:
        print("\n[H] EPS Data Validations SKIPPED (inputs not fetched)", file=sys.stderr)
        category_statuses["eps_validation"] = {
            "status": "SKIPPED", "reason": "inputs not fetched",
        }
        # The ratio-ADR guard anchor must not vanish with the H-block:
        # extract_fcf / historical_multiples read adr_correction.json to
        # fail-close on ratio-ADRs (per-ordinary-share vs per-ADR unit
        # mismatch). Without this fallback, a company-category fetch failure
        # on a USD-reporting ratio-ADR (BP/SHEL class) left NO anchor, the
        # guard silently disengaged, and the valuation producers emitted
        # 2-6x wrong per-share numbers with status ok. Write the static-
        # table classification instead; overwrite policy (incl. the
        # stale-false guard-upgrade) lives in _fallback_anchor_should_write.
        adr_anchor_path = output_dir / "adr_correction.json"
        adr_classification = _reconcile_anchor_with_profile(
            adr_classification, profile, fallback_is_adr=is_adr,
        )
        if _fallback_anchor_should_write(adr_anchor_path, adr_classification):
            write_adr_anchor(adr_classification, adr_anchor_path)
            print(
                f"    ADR anchor written (static fallback, H-block skipped): "
                f"{adr_anchor_path} "
                f"(tier={adr_classification['data_quality_tier']})",
                file=sys.stderr,
            )
    else:
        print("\n[H] Running EPS Data Validations...", file=sys.stderr)

        # H1: Financial freshness (report_period <= 120 days)
        financial_freshness = validate_financial_freshness(financials_data, system_date)
        print(
            f"    Financial freshness: {financial_freshness['status']} - "
            f"{financial_freshness['message']}",
            file=sys.stderr,
        )

        # H2: Fiscal period format (YYYY-QN)
        fiscal_format = validate_fiscal_period_format(financials_data)
        print(
            f"    Fiscal period format: {fiscal_format['status']} - "
            f"{fiscal_format['message']}",
            file=sys.stderr,
        )

        # H3: EPS consistency checks
        eps_consistency = validate_eps_consistency(
            metrics_data, financials_data, price_data, profile=profile,
            split_record=_split_record,
        )
        print(f"    EPS consistency: {eps_consistency['status']}", file=sys.stderr)
        for check_name, check_result in eps_consistency["checks"].items():
            if check_result["status"] != "SKIPPED":
                print(
                    f"      - {check_name}: {check_result['status']} "
                    f"({check_result['message']})",
                    file=sys.stderr,
                )
        if eps_consistency["warnings"]:
            for warning in eps_consistency["warnings"]:
                print(f"      {warning}", file=sys.stderr)

        # H4: ADR valuation correction -- ALWAYS called
        # v7: Use direct function call instead of subprocess to adr_detect.py
        company_mcap = company_data.get("market_cap")
        if not company_mcap and is_adr:
            # Priority 1: Auto-detect via yfinance (direct function call)
            try:
                adr_result = detect_adr_market_data(ticker)
                adr_market_info = adr_result.data if adr_result.ok else {}
                _yf_mcap = adr_market_info.get("market_cap")
                if _yf_mcap and _yf_mcap > 0:
                    company_mcap = _yf_mcap
                    _yf_shares = adr_market_info.get("shares_outstanding")
                    _msg = f"    ADR auto-detect (yfinance): market_cap=${_yf_mcap/1e9:.1f}B"
                    if _yf_shares:
                        _msg += f", shares_outstanding={_yf_shares:,.0f}"
                    print(_msg, file=sys.stderr)
            except Exception as _e:
                print(f"    ADR auto-detect failed: {_e}", file=sys.stderr)

            # Priority 2: the settled cap (less reliable for an ADR). It already
            # tried the metrics snapshot's where usable (_settle_market_cap).
            if not company_mcap:
                _fallback_mcap = price_data.get("market_cap")
                if _fallback_mcap and _fallback_mcap > 0:
                    company_mcap = _fallback_mcap
                    print(
                        f"    ADR market_cap fallback: price/metrics "
                        f"${_fallback_mcap/1e9:.1f}B (may be ADR float only)",
                        file=sys.stderr,
                    )

        # Both ADR checks compute in USD by rewriting the rows they are given,
        # and only the columns they read. On the shared statements that left
        # the saved rows part USD, part native, all tagged USD (MUFG, MRAAY).
        # ONE copy for both: the second reads the rows the first converted.
        _adr_rows = copy.deepcopy(financials_data)
        adr_valuation = compute_adr_valuation_correction(
            profile, metrics_data, _adr_rows, price_data,
            company_market_cap=company_mcap,
        )
        if is_adr:
            print(
                f"    ADR valuation correction: "
                f"needs_correction={adr_valuation['needs_correction']}, "
                f"ratio={adr_valuation.get('adr_ratio')}",
                file=sys.stderr,
            )
            if adr_valuation.get("corrected_pe"):
                print(
                    f"      Corrected P/E: {adr_valuation['corrected_pe']:.2f}, "
                    f"TTM EPS: ${adr_valuation['corrected_ttm_eps']:.4f}",
                    file=sys.stderr,
                )

        # H5: ADR EPS ratio check -- ALWAYS called
        adr_eps = compute_adr_eps_check(
            profile, metrics_data, _adr_rows, price_data,
            company_market_cap=company_mcap,
        )
        if is_adr:
            print(
                f"    ADR EPS check: "
                f"ratio~={adr_eps.get('estimated_ratio')}:1, "
                # None = the cross-validation did not run (currency basis);
                # it must not print as an affirmative "not needed".
                f"adjustment={'unknown' if adr_eps.get('needs_ratio_adjustment') is None else ('needed' if adr_eps.get('needs_ratio_adjustment') else 'not needed')}",
                file=sys.stderr,
            )

        # Attach ADR results to eps_consistency
        eps_consistency["adr_valuation_correction"] = adr_valuation
        eps_consistency["adr_eps_check"] = adr_eps

        # Phase 2b: Write frozen ADR anchor (adr_correction.json)
        adr_classification = classify_ticker(ticker)
        # Honor the data-driven adr_profile: a foreign ADR the static table
        # doesn't list (e.g. SIVEF/SEK) must not be anchored as domestic/10-K.
        # Pass the H-block's resolved `is_adr` as the fallback so the subset
        # path (profile None but is_adr upgraded from prior adr_profile.json)
        # is still reconciled.
        adr_classification = _reconcile_anchor_with_profile(
            adr_classification, profile, fallback_is_adr=is_adr,
        )
        if adr_valuation.get("corrected_pe"):
            adr_classification["corrected_pe"] = adr_valuation["corrected_pe"]
        if adr_valuation.get("corrected_ttm_eps"):
            adr_classification["corrected_eps"] = adr_valuation["corrected_ttm_eps"]
        if adr_valuation.get("adr_ratio"):
            adr_classification["adr_ratio"] = adr_valuation["adr_ratio"]
        # A listed flag is reviewed; an unlisted ADR has only this measurement.
        # Unarmed at 2:1, extract_fcf and historical_multiples set
        # per-ordinary-share figures against the ADR price (P/E 20 for 10). A
        # refused quotient counts too: 10.2 is a 10:1 ADR with an old cap,
        # 1.2 a 1:1 listing with one. Narrow band: 1.4 can be a 2:1 ADR.
        _ratio = (adr_valuation.get("adr_ratio")
                  or adr_valuation.get("refused_adr_ratio") or 1)
        if (adr_classification.get("classification_source") == "adr_profile_reconciled"
                and not 0.8 <= _ratio <= 1.25):
            adr_classification["needs_ratio_correction"] = True
        adr_anchor_path = output_dir / "adr_correction.json"
        write_adr_anchor(adr_classification, adr_anchor_path)
        print(
            f"    ADR anchor written: {adr_anchor_path} "
            f"(tier={adr_classification['data_quality_tier']})",
            file=sys.stderr,
        )

        # Store EPS validation results
        category_statuses["eps_validation"] = {
            "status": eps_consistency["status"],
            "financial_freshness": financial_freshness,
            "fiscal_period_format": fiscal_format,
            "eps_consistency": eps_consistency,
        }

    # ==================================================================
    # Growth Stock Mode Detection (requires financials + metrics)
    # ==================================================================
    if _inputs_fetched(category_statuses, "financials", "metrics"):
        print("\n[DETECTION] Growth Stock Mode...", file=sys.stderr)
        # Reconciles a per-field currency mix BEFORE detection; see its docstring.
        growth_stock_mode = _growth_stock_mode_reconciled(metrics_data, financials_data, ticker=ticker)
        category_statuses["growth_stock_mode"] = growth_stock_mode
        if growth_stock_mode["enabled"]:
            print(
                f"    Growth Stock Mode ENABLED (score={growth_stock_mode['score']:.1f})",
                file=sys.stderr,
            )
            for trigger, value in growth_stock_mode["triggers"].items():
                if value:
                    print(f"      - {trigger}: True", file=sys.stderr)
        else:
            print(
                f"    Growth Stock Mode disabled (score={growth_stock_mode['score']:.1f})",
                file=sys.stderr,
            )
    else:
        growth_stock_mode = {
            "enabled": False, "score": 0.0, "triggers": {},
            "status": "SKIPPED", "reason": "inputs not fetched",
        }
        category_statuses["growth_stock_mode"] = growth_stock_mode
        print("\n[DETECTION] Growth Stock Mode SKIPPED (inputs not fetched)", file=sys.stderr)

    # ==================================================================
    # Save Output Files
    # ==================================================================
    print("\n[OUTPUT] Saving files...", file=sys.stderr)

    # Financials + metrics post-passes. Same shape as the two below, same
    # reason: `PASSED` on these means the envelope validated, not that the
    # payload carries anything a score can read. `FD_FINANCIALS_SHAPE` types
    # `revenue`/`net_income` as nullable and requires only `report_period` on
    # the balance-sheet and cash-flow rows; `FD_METRICS_SHAPE` requires only
    # ticker/period with a nullable P/E. A metadata-only response therefore
    # validates, both fallbacks skip (their sufficiency checks read dates and
    # market cap, not values), and `financials`/`metrics` — both CRITICAL tier,
    # feeding the 35%-weight fundamental dimension — reach the gate as clean.
    #
    # Both predicates are deliberately OR-shaped: fire only when NOTHING usable
    # is present. An AND across a field list would encode which line items each
    # dimension needs into the fetch layer and would false-positive on real
    # issuers — `gross_margin` is null for financial-sector companies,
    # `quick_ratio` for banks. A false positive here is a permanent entry veto,
    # the failure this criterion was calibrated to avoid. Measured: both fire
    # on 0 of 43 stored runs.
    _fin_cat = category_statuses.get("financials")
    if isinstance(_fin_cat, dict) and _fin_cat.get("status") == "PASSED":
        _inc = (financials_data.get("income_statements")
                if isinstance(financials_data, dict) else None) or ()
        if _inc and not any(
            isinstance(r, dict) and (r.get("revenue") is not None
                                     or r.get("net_income") is not None)
            for r in _inc
        ):
            category_statuses["financials"] = {
                **_fin_cat, "status": "PARTIAL",
                "error_detail": "income statements carry no revenue or net income",
            }

    # Statements no live filer could still have as its latest (ANT 20261222:
    # the 2002-2006 rows of an earlier company on the same symbol, PASSED).
    # Not a freshness rule, see assemble's note on fixed cutoffs. The oldest
    # genuine latest row in 90 stored runs was 355 days (TSM). Called here
    # because the EPS block above is skipped when other inputs are missing.
    _fin_cat = category_statuses.get("financials")
    if isinstance(_fin_cat, dict) and _fin_cat.get("status") in ("PASSED", "PARTIAL"):
        _age = validate_financial_freshness(financials_data, system_date)
        if (_age["days_old"] or 0) > _MAX_STATEMENT_AGE_DAYS:
            category_statuses["financials"] = {
                **_fin_cat, "status": "FAILED",
                "error_detail": (
                    f"newest income statement is {_age['latest_report_period']}, "
                    f"{_age['days_old']} days old: not this company's current "
                    "statements"),
            }

    _met_cat = category_statuses.get("metrics")
    if isinstance(_met_cat, dict) and _met_cat.get("status") == "PASSED":
        _snap = metrics_data if isinstance(metrics_data, dict) else {}
        if _snap and not any(_snap.get(f) is not None for f in _BQ_METRIC_FIELDS):
            category_statuses["metrics"] = {
                **_met_cat, "status": "PARTIAL",
                "error_detail": "metrics snapshot carries no BQ ratio",
            }

    # Company description post-pass. Same shape and same reason as the analyst
    # one below: the description-sufficiency rule lives inside the yfinance
    # fallback, and the primary can reach PASSED without ever entering it. A
    # structurally valid FDS payload with a null `description` is marked
    # PASSED; if the yfinance fallback then runs but fills nothing,
    # `merge_fallback_outcome` declines to apply any status (`update.filled`
    # gates it), so PASSED stands. `company` is important-tier, so the gate saw
    # a clean category with no business description behind it.
    #
    # PARTIAL, not FAILED — the payload still carries sector/industry/exchange.
    # 0 of 43 stored runs have a blank description on a PASSED company, so this
    # cannot become a steady-state veto.
    # Uses the SAME predicate as the fallback's own gate, not a second copy of
    # it: `_company_text_present` exists because `description=""` (a yfinance
    # scrape miss) was once read as present by an `is not None` check, and two
    # implementations of that rule would drift back apart.
    from scripts.sources.yahoo_finance import _company_text_present
    _company_cat = category_statuses.get("company")
    if isinstance(_company_cat, dict) and _company_cat.get("status") == "PASSED":
        _desc = company_data.get("description") if isinstance(company_data, dict) else None
        if not _company_text_present(_desc):
            category_statuses["company"] = {
                **_company_cat, "status": "PARTIAL",
                "error_detail": "company payload carries no description",
            }

    # Analyst consensus post-pass. Runs after EVERY source has had its turn,
    # because all three can reach PASSED by different routes: FDS directly,
    # FMP via the fallback, yfinance via the promotion above. A check inside
    # any one of them leaves the other two open — measured, the FDS route is
    # the one that never passes through the promotion branch at all.
    #
    # `estimates` being non-empty is not the same as carrying a consensus. The
    # corpus has 43 far-future rows with a revenue figure and a null
    # `earnings_per_share`, legitimately mixed in beside EPS-bearing ones; a
    # payload made only of those has no EPS consensus, which is what
    # score-forward's "EPS Expectations (weight: 20)" reads. PASSED there would
    # tell `meta.degraded_categories` the input is clean when it is absent.
    # PARTIAL, not FAILED — price targets and revenue rows are real content,
    # just not this dimension's. Provenance is preserved.
    # DELIBERATE TRADEOFF — analyst sufficiency is "any consensus EPS", NOT
    # recency / forward-period / horizon / spread requirements. Proposed in
    # three separate cold reviews and REJECTED each time: (1) a one-row or
    # sparse panel is the REAL steady state of thin-coverage micro-caps —
    # this portfolio's actual universe — so requiring horizons is a
    # permanent entry veto wearing a data-quality costume; (2) an all-past
    # panel is the transient steady state of the post-earnings estimate
    # rollover window and self-heals in days; (3) unlike a hollow payload,
    # the rows' DATES are visible to the forward scoring agent, which reads
    # them and weighs staleness itself — the gate exists to surface what
    # the score cannot see, and this it can. Encoding the forward
    # dimension's needs into the fetch layer is the round-8-rejected form.
    # Do not re-propose without measured evidence that a real issuer class
    # is harmed by the visible-dates argument.
    _analyst_cat = category_statuses.get("analyst_estimates")
    if isinstance(_analyst_cat, dict) and _analyst_cat.get("status") == "PASSED":
        _rows = analyst_data.get("estimates") if isinstance(analyst_data, dict) else None
        def _fp_parseable(r):
            _fp = r.get("fiscal_period") if isinstance(r, dict) else None
            if not isinstance(_fp, str) or not _fp:
                return False
            try:
                import datetime as _dt_pp
                _dt_pp.date.fromisoformat(_fp[:10])
            except ValueError:
                return False
            return True
        if not any(isinstance(r, dict) and r.get("earnings_per_share") is not None
                   for r in (_rows or ())):
            category_statuses["analyst_estimates"] = {
                **_analyst_cat, "status": "PARTIAL",
                "error_detail": "estimates carry no consensus earnings_per_share",
            }
        elif not any(_fp_parseable(r) for r in (_rows or ())):
            # Date floor (forty-first round) — the documented sparse/all-past
            # tradeoff's premise is that the rows' DATES are visible to the
            # forward scorer; an ALL-undated panel has no dates to see, so
            # its horizon is unknowable and the premise fails. One parseable
            # fiscal_period keeps the panel usable; sparse and all-past
            # panels remain non-gating exactly as documented. Mirrors the
            # news date rule and the FMP-path date gate.
            category_statuses["analyst_estimates"] = {
                **_analyst_cat, "status": "PARTIAL",
                "error_detail": "estimates carry no parseable fiscal_period",
            }
        elif not any(isinstance(r, dict)
                     and r.get("earnings_per_share") is not None
                     and _fp_parseable(r)
                     for r in (_rows or ())):
            # Same-row requirement (forty-third round, the news same-article
            # rule replayed on estimates): the two any() checks above can be
            # satisfied by DIFFERENT rows — an undated EPS beside a dated
            # empty row passed both while no row carried a dated estimate,
            # so the forward scorer could not associate the value with any
            # quarter. One row must carry both.
            category_statuses["analyst_estimates"] = {
                **_analyst_cat, "status": "PARTIAL",
                "error_detail": (
                    "no estimate carries both an earnings_per_share and a "
                    "parseable fiscal_period"
                ),
            }

    # Financials aligned-window rescue post-pass. The value post-pass above
    # answers "is there anything to read"; this one answers "was the DL4
    # aligned-quarter window confirmed". FDS marks PASSED on mere
    # non-emptiness, so a non-aligned (missing-Q4-shape) set sails through;
    # the FMP fallback rules it insufficient, and when its rescue then FAILS
    # it records only `fills.financials = {"filled": False, ...}` — no status
    # update — while the yfinance fallback fires on EMPTY lists only. Keyed
    # on the rescue OUTCOME, not on re-deriving alignment here: an
    # alignment-only predicate fires on 21 of 43 stored runs (a permanent
    # entry veto — young listings and annual-only filers never form the
    # window), the outcome-keyed one on 0. Steady-state reasons
    # (FINANCIALS_FILL_STEADY_STATE_REASONS) stay PASSED on purpose.
    from scripts.sources.fmp import (
        _financials_yield_aligned_window,
        earnings_payload_lacks_eps,
        financials_fill_infra_failed,
    )
    _fin_cat_fill = category_statuses.get("financials")
    if isinstance(_fin_cat_fill, dict) and _fin_cat_fill.get("status") == "PASSED":
        _fmp_fills = (fmp_fallback_summary or {}).get("fills")
        _fin_fill = _fmp_fills.get("financials") if isinstance(_fmp_fills, dict) else None
        if financials_fill_infra_failed(_fin_fill):
            category_statuses["financials"] = {
                **_fin_cat_fill, "status": "PARTIAL",
                "error_detail": (
                    "statements do not form an aligned quarter window and the "
                    "FMP rescue failed: %s" % _fin_fill.get("reason", "unknown")
                ),
            }
        elif (_fin_fill is None
              and isinstance(fmp_fallback_summary, dict)
              and fmp_fallback_summary.get("error_type") is not None
              and not _financials_yield_aligned_window(financials_data, ticker)):
            # Eleventh cold round: the orchestrator CRASHED before answering
            # (the except handler's record carries error_type and empty
            # fills), so there is no fill record to key on — re-derive
            # alignment ourselves, in this branch ONLY. Behind a crash record
            # the alignment predicate cannot become the measured 21/43
            # permanent veto: a re-run without the crash writes a real fill
            # record, and a rescue that crashes deterministically DESERVES a
            # loud persistent gate.
            category_statuses["financials"] = {
                **_fin_cat_fill, "status": "PARTIAL",
                "error_detail": (
                    "statements do not form an aligned quarter window and the "
                    "FMP fallback crashed before answering"
                ),
            }

    # Earnings EPS post-pass. Same shape as the siblings above. The FMP
    # trigger and this post-pass share ONE predicate
    # (`earnings_payload_lacks_eps`): a metadata-only row — both EPS fields
    # null — is insufficient. Pre-fix the two rescue outcomes were INVERTED:
    # a successful FMP completion wrote PARTIAL while a failed one left
    # PASSED standing. PARTIAL, not FAILED — the stub is this feed's steady
    # state (30 of 43 stored runs) and assemble gates earnings on hard
    # failures only, so this is disclosure, not a veto.
    _earn_cat = category_statuses.get("earnings")
    if isinstance(_earn_cat, dict) and _earn_cat.get("status") == "PASSED":
        if earnings_payload_lacks_eps(earnings_combined):
            category_statuses["earnings"] = {
                **_earn_cat, "status": "PARTIAL",
                "error_detail": "earnings row carries no actual or estimated EPS",
            }

    # Balance/cash-flow family post-pass (tenth cold round). The income check
    # above answers "can the income family be read"; this one asks the same
    # of the other two statement families, because the DL4 alignment gate
    # reads ONLY period metadata — four aligned quarters of hollow rows
    # satisfy it, the FMP fallback sees a "sufficient" window and never
    # attempts rescue, and a CRITICAL-tier category whose leverage/liquidity/
    # cash-generation inputs are unreadable reached the gate clean. Same
    # calibration as every sibling: candidates, not requirements — any ONE
    # field in ANY row keeps the family PASSED. Fires on 0 of 43 stored runs.
    #
    # DELIBERATE TRADEOFF — any-row, NOT newest-window. "Require the newest
    # aligned window to carry a value" was proposed in three separate cold
    # reviews and REJECTED each time on a measured counterexample: TTDKY
    # 20260522's newest income row (2026-03-31, TDK's fiscal year-end) is
    # metadata-only beside valued older rows — provider latency during an
    # ADR's reporting window, a healthy issuer's steady state. Any
    # newest-N-rows predicate sits on that false-veto gradient (N=1 fires on
    # TTDKY today; N=4 has no real precedent on either side and no nameable
    # failure mode). Downstream already bounds the hypothetical: extract_fcf
    # strips trailing-null FCF and the DL4 gate fail-closes valuation. Do
    # not re-propose without a NEW measured counter-counterexample.
    _fin_cat_fam = category_statuses.get("financials")
    if isinstance(_fin_cat_fam, dict) and _fin_cat_fam.get("status") == "PASSED":
        for _fam_key, _fam_fields, _fam_label in (
            ("balance_sheets", _BQ_BALANCE_FIELDS, "balance sheets"),
            ("cash_flows", _BQ_CASHFLOW_FIELDS, "cash flows"),
        ):
            _rows = (financials_data.get(_fam_key)
                     if isinstance(financials_data, dict) else None) or ()
            if _rows and not any(
                isinstance(r, dict)
                and any(r.get(f) is not None for f in _fam_fields)
                for r in _rows
            ):
                category_statuses["financials"] = {
                    **_fin_cat_fam, "status": "PARTIAL",
                    "error_detail": f"{_fam_label} carry no scoring value",
                }
                break

    # Mixed-currency post-pass (seventeenth cold round). When the ADR repair
    # cannot establish a safe conversion, the statement rows keep a per-field
    # USD/native MIX under a "USD" tag — cross-field ratios wrong by the FX
    # factor, the demonstrated JPY-as-USD failure class. The valuation
    # producers fail-close independently and the scoring prompts read the
    # marker, but the CATEGORY status stayed PASSED, so the portfolio gate
    # (which sees only meta.degraded_categories) was told the run is clean.
    # The authoritative repair runs at the 02 save boundary, AFTER the
    # validation payload is written — so materialise the marker here first:
    # the call is detect-gated and idempotent (the growth-mode path already
    # invokes it early), a clean or repairable set is a no-op or a clean
    # all-USD set and stays PASSED. 0 of 43 stored runs carry the marker.
    _fin_cat_ccy = category_statuses.get("financials")
    if (isinstance(_fin_cat_ccy, dict) and _fin_cat_ccy.get("status") == "PASSED"
            and isinstance(financials_data, dict)
            and financials_data.get("income_statements")):
        _repair_financials_currency_marker(financials_data)
        _ccy_marker = financials_data.get("currency_consistency")
        if (isinstance(_ccy_marker, dict)
                and _ccy_marker.get("status") == "mixed_unrepairable"):
            category_statuses["financials"] = {
                **_fin_cat_ccy, "status": "PARTIAL",
                "error_detail": (
                    "statement rows mix currencies and the repair could not "
                    "establish a safe conversion"
                ),
            }

    # News headline post-pass (tenth cold round). Both sources can deliver
    # hollow rows: FD_NEWS_SHAPE permits `title: null` on the primary path,
    # and the Finnhub fallback coerced malformed headlines to "" (now dropped
    # at the source, but this guards BOTH routes — after every source has had
    # its turn, same doctrine as the siblings above). A titleless article
    # cannot feed the delta materiality classifier or the monitor's
    # corroboration path. An EMPTY articles list is not demoted: zero news is
    # a legitimate state the not_found path already classifies, and demoting
    # it would gate every quiet small-cap. Fires on 0 of 29 stored
    # PASSED-news runs.
    # DELIBERATE TRADEOFF — news sufficiency is headline+date on one
    # article, NOT source provenance. "All-null sources should demote"
    # was proposed in a cold review and REJECTED: the materiality
    # classifier treats an unnamed source exactly like a non-whitelisted
    # one (low-signal, not invisible), and no-whitelisted-source is the
    # feed's DOCUMENTED steady state — the Finnhub fallback emits 100%
    # aggregator sources, which is why /monitor grew a two-outlet
    # corroboration path and why the partial-tier 14-day safety valve
    # bounds reuse staleness. Demoting on provenance would fire on every
    # fallback-fed run. Do not re-propose without evidence the classifier
    # treats null differently from non-whitelisted.
    _news_cat = category_statuses.get("news")
    if isinstance(_news_cat, dict) and _news_cat.get("status") == "PASSED":
        _arts = (news_data.get("articles")
                 if isinstance(news_data, dict) else None) or ()
        def _usable_title(a):
            _t = a.get("title") if isinstance(a, dict) else None
            return isinstance(_t, str) and _t.strip()
        # ONE implementation with the consumer (twenty-second round): the
        # delta window filter accepts only ISO-prefix-parseable dates, and a
        # producer-side "any non-blank string" rule let "07/30/2026" keep
        # the category PASSED while every article vanished from the probe.
        from scripts.delta.materiality import article_date_usable
        def _usable_date(a):
            return article_date_usable(
                a.get("published_at") if isinstance(a, dict) else None)
        if _arts and not any(_usable_title(a) for a in _arts):
            category_statuses["news"] = {
                **_news_cat, "status": "PARTIAL",
                "error_detail": "articles carry no usable headline",
            }
        elif _arts and not any(_usable_date(a) for a in _arts):
            # Nineteenth round, the headline check's sibling: invalid
            # timestamps coerce to published_at=None by design (ISS-171),
            # and the delta materiality classifier windows by date and
            # DROPS undated articles — an all-undated payload is unusable
            # for the probe that decides whether news changed. One dated
            # article keeps the set usable. 0 of 29 stored PASSED-news runs.
            category_statuses["news"] = {
                **_news_cat, "status": "PARTIAL",
                "error_detail": "articles carry no usable date",
            }
        elif _arts and not any(_usable_title(a) and _usable_date(a)
                               for a in _arts):
            # Twenty-sixth round: the two any() checks above can be
            # satisfied by DIFFERENT articles — a titled-but-undated
            # material article beside a dated-but-titleless one passes
            # both, and the classifier then keeps only the titleless row
            # while the material one is dropped at the date filter. At
            # least ONE article must carry both legs to feed the probe.
            category_statuses["news"] = {
                **_news_cat, "status": "PARTIAL",
                "error_detail": "no article carries both a usable headline and date",
            }

    # ==================================================================
    # Determine Final Status
    # ==================================================================
    # This block runs AFTER the sufficiency post-passes above, deliberately:
    # `final_status` is what 00_validation.json carries at its top level and
    # what assemble copies verbatim into `meta.validation_status`. Computing
    # it before the post-passes let a demotion reach the categories dict but
    # not the top-level status — an all-clear PASSED sitting above a PARTIAL
    # category it contradicted.
    #
    # Known limitation: category_statuses for metrics/financials/company/analyst
    # still reflect pre-yfinance-fallback results. The yfinance fallback updates
    # the *data* dicts in-place but does NOT recompute category_statuses entries.
    # This means final_status may report FAILED for a category that yfinance
    # actually backfilled. A proper fix would re-evaluate each category status
    # after fallback, but that requires non-trivial refactoring.
    final_status = derive_overall_validation_status(category_statuses)

    # 00_validation.json -- ALWAYS written (even for subset fetches).
    validation_data = {
        "status": final_status,
        "system_date": system_date_str,
        "validated_at": datetime.now(timezone.utc).isoformat(),
        "ticker": ticker,
        "is_adr": is_adr,
        "is_tech_stock": is_tech_stock,
        "growth_stock_mode": growth_stock_mode,
        "yfinance_fallback": yfinance_summary,
        "fmp_fallback": fmp_fallback_summary,
        "tier_decided": args.tier_decided,
        "categories": category_statuses,
        "files": {
            "price": "01_price_data.json",
            "financial": "02_financial_data.json",
            "company_news": "03_company_news.json",
            "insider": "04_insider_data.json",
            "filing_summary": "05_filing_summary.json",
            "filing_content": [
                f"05_filing_{k}.md" for k in filing_content.keys()
            ],
            "analyst_estimates": "06_analyst_estimates.json",
            "earnings": "07_earnings.json",
            "institutional": "08_institutional.json",
            "macro_rates": "09_macro_rates.json",
        },
    }
    save_json(validation_data, output_dir / "00_validation.json")
    print("    00_validation.json", file=sys.stderr)

    # Tail writes -- gated by --categories so subset fetches NEVER overwrite
    # unrelated existing files with defaults. The category-gating produced
    # empty defaults for skipped categories; writing those would clobber
    # authoritative prior content.

    # 01_price_data.json
    if _should_fetch("01_price_data"):
        if not _eps_inputs_ready:
            _settle_market_cap(price_data, metrics_data, company_data, financials_data,
                               is_adr=is_adr, split_record=_split_record,
                               basis_check=_basis_check,
                               pre_yahoo_fields=_pre_yahoo_fields)
        # Fetch equity beta via yfinance (always attempted, independent of fallback)
        beta_info = _fetch_beta(ticker, historical_data)
        price_output = {
            "snapshot": price_data,
            "historical": historical_data,
            "beta": beta_info,
            # Split events the daily chart already carries (events=split),
            # with the session they are complete from (plan 2026-11-12,
            # ISS-081): price history is split-adjusted, statement share
            # counts may not be, and only this record can tell a split
            # after the latest filing from none.
            "splits": _split_record,
        }
        save_json(price_output, output_dir / "01_price_data.json")
        print("    01_price_data.json", file=sys.stderr)

    # 02_financial_data.json
    if _should_fetch("02_financial_data"):
        _withhold_mismatched_snapshot(metrics_data, _basis_check,
                                      price_cap=price_data.get("market_cap"))
        financial_output = {
            "metrics_snapshot": metrics_data,
            "income_statements": financials_data.get("income_statements", []),
            "balance_sheets": financials_data.get("balance_sheets", []),
            "cash_flows": financials_data.get("cash_flows", []),
            "segmented_revenues": segmented_data.get("segments", []),
        }
        # Growth-stock-mode detection (_growth_stock_mode_reconciled) already
        # reconciled the mix in place and stamped the marker on financials_data
        # when financials+metrics were fetched. Carry that marker onto the saved
        # object so the repair call below is an idempotent no-op (detect →
        # not-mixed → early return without re-stamping). When growth-mode was
        # skipped (metrics absent), no early reconcile ran, the statements are
        # still mixed, and the call below performs the authoritative repair.
        if "currency_consistency" in financials_data:
            financial_output["currency_consistency"] = financials_data["currency_consistency"]
        # Mixed-currency detect + repair at the save boundary. Produces a clean
        # all-USD statement + repaired marker, or flags unrepairable.
        _repair_financials_currency_marker(financial_output)
        # P1 (SNDK): flag extreme-QoQ quarters (real cyclical peak vs corrupt)
        # into the file the fundamental agent actually reads, cross-checked
        # against 07_earnings actuals — so the agent gets a deterministic
        # real-vs-suspect signal instead of guessing "corrupted" and dropping a
        # genuine peak. Runs on the post-currency-repair income statements.
        from scripts.anomaly import detect_anomalous_quarters
        # Cross-check against the SAME earnings object that gets saved to
        # 07_earnings.json — `earnings_combined` is replaced by the FMP-fallback
        # result above, so the pre-fallback `earnings_data` can be stale/empty for
        # FMP-backfilled tickers (the foreign ADR / FDS-starved names most likely
        # to need it). Pass the earnings object's OWN currency (NOT the combined-
        # level normalized one, which is computed at FDS-fetch time and can be
        # stale after fallback) so the detector judges currency basis honestly.
        # On the mixed-currency-unrepairable path gross_profit can be native while
        # revenue is USD, so skip the margin signal.
        # KNOWN ISSUE (open, 2026-08-14) — net_income, OCF and capex are not
        # inputs of this detector: a row whose revenue is intact while those
        # are off by the FX rate passes clean (MRAAY 2025-09-30, corrected_pe
        # ~48% overstated). rules/units.md "KNOWN ISSUE" (dev-repo issue #7).
        _margin_reliable = (
            financial_output.get("currency_consistency", {}).get("status")
            != "mixed_unrepairable"
        )
        financial_output["anomalous_quarters"] = detect_anomalous_quarters(
            financial_output.get("income_statements", []),
            earnings_combined.get("earnings") or {},
            ticker=ticker,
            margin_reliable=_margin_reliable,
        )
        # 2026-08-28 Cowork run: the COLUMN-level defects `anomalous_quarters`
        # is not contracted to see — a sign that flips inside one column, a
        # metrics_snapshot a quarter behind the statements, a statement basis
        # that changes mid-series. Surfaces evidence only; see
        # scripts/statement_integrity.py for the scope measurements.
        from scripts.statement_integrity import detect_statement_integrity
        financial_output["data_quality"] = detect_statement_integrity(
            financial_output, ticker=ticker,
        )
        save_json(financial_output, output_dir / "02_financial_data.json")
        print("    02_financial_data.json", file=sys.stderr)

    # 03_company_news.json
    if _should_fetch("03_company_news"):
        company_news_output = {
            "company": company_data,
            "news": news_data,
        }
        save_json(company_news_output, output_dir / "03_company_news.json")
        print("    03_company_news.json", file=sys.stderr)

    # 04_insider_data.json
    if _should_fetch("04_insider_data"):
        from scripts.sources.common import resolve_artifact_currency
        insider_data["currency"] = resolve_artifact_currency(
            in_memory=price_data,
            in_memory_path="currency",
            output_dir=output_dir,
            artifact_name="01_price_data.json",
            artifact_path="snapshot.currency",
        )
        save_json(insider_data, output_dir / "04_insider_data.json")
        print("    04_insider_data.json", file=sys.stderr)

    # 05_filing_summary.json + 05_filing_*.md
    if _fetch_filing_category:
        save_json(filing_summary, output_dir / "05_filing_summary.json")
        print("    05_filing_summary.json", file=sys.stderr)

        for key, content in filing_content.items():
            filename = f"05_filing_{key}.md"
            save_text(content, output_dir / filename)
            print(f"    {filename} ({len(content):,} chars)", file=sys.stderr)

        # NOTE: the v6 05_filing_intelligence.json producer was never
        # migrated to v7 (the module does not exist). The dead-import
        # call was removed 2026-08-03 (contract probe round-2) — its only
        # consumer was a stale prompt reference, also removed. If the
        # extractor is ever ported, restore BOTH sides in one commit.

    # 06_analyst_estimates.json
    if _should_fetch("06_analyst_estimates"):
        # Conditional-repair: fill quote_currency / statement_currency if neither
        # FD primary path NOR yfinance fallback supplied them. Both paths have run
        # by this point — this repair sees the union and only writes when the
        # field is genuinely missing/None (NOT `.setdefault` which doesn't repair
        # existing-None values, per FIX-5.1).
        from scripts.sources.common import resolve_artifact_currency as _rac
        if not analyst_data.get("quote_currency"):
            analyst_data["quote_currency"] = _rac(
                in_memory=price_data, in_memory_path="currency",
                output_dir=output_dir, artifact_name="01_price_data.json",
                artifact_path="snapshot.currency",
            )
        if not analyst_data.get("statement_currency"):
            _first_income = None
            if isinstance(financials_data, dict):
                _is = financials_data.get("income_statements") or []
                _first_income = _is[0] if _is else None
            analyst_data["statement_currency"] = _rac(
                in_memory=_first_income, in_memory_path="currency",
                output_dir=output_dir, artifact_name="02_financial_data.json",
                artifact_path="income_statements.0.currency",
            )
            # Non-USD rows say nothing about estimates another provider sent
            # (MRAAY: yen rows from FMP, dollar estimates from FDS), and rows
            # read back from disk do not say who sent them.
            _est_src, _rows_src = (
                (category_statuses.get(c) or {}).get("data_source")
                for c in ("analyst_estimates", "financials"))
            # yfinance names the category when it filled any one family.
            if (_rows_src == "yfinance" and _first_income
                    and _first_income.get("data_source") != "yfinance"):
                _rows_src = None
            # Nor do USD rows when a fallback sent the estimates of an ADR, or
            # of a filer not known to be none: FMP sends the reporting
            # currency (TSM: TWD).
            if (analyst_data["statement_currency"] != "USD"
                    or (_est_src and (is_adr or not _adr_status_known))) and (
                    not _first_income or _est_src != _rows_src):
                analyst_data["statement_currency"] = "UNKNOWN"
        save_json(analyst_data, output_dir / "06_analyst_estimates.json")
        print("    06_analyst_estimates.json", file=sys.stderr)

    # 07_earnings.json
    if _should_fetch("07_earnings"):
        save_json(earnings_combined, output_dir / "07_earnings.json")
        print("    07_earnings.json", file=sys.stderr)

    # 08_institutional.json
    if _should_fetch("08_institutional"):
        save_json(institutional_data, output_dir / "08_institutional.json")
        print("    08_institutional.json", file=sys.stderr)

    # 09_macro_rates.json
    if _should_fetch("09_macro_rates"):
        save_json(macro_rates_data, output_dir / "09_macro_rates.json")
        print("    09_macro_rates.json", file=sys.stderr)

    # ==================================================================
    # Final Summary
    # ==================================================================
    print(f"\n{'=' * 60}", file=sys.stderr)
    print("VALIDATION COMPLETE", file=sys.stderr)
    print(f"{'=' * 60}", file=sys.stderr)
    print(f"Final Status: {final_status}", file=sys.stderr)
    print(f"Output Directory: {output_dir}", file=sys.stderr)
    # From disk, not from the category list: a probe that SKIPs filing and
    # institutional listed 05/08 anyway and omitted adr_profile.json
    # (SPCX 20261210).
    _dir_state_after = _dir_state(output_dir)
    files_created = sorted(
        name for name, sig in _dir_state_after.items()
        if _dir_state_before.get(name) != sig
    )
    print(f"Files Created: {len(files_created)}", file=sys.stderr)
    if is_adr:
        print(
            f"ADR Stock: category='{company_data.get('category')}', "
            f"ratio~={adr_eps.get('estimated_ratio')}:1",
            file=sys.stderr,
        )
    print(f"{'=' * 60}\n", file=sys.stderr)

    # Print summary JSON to stdout
    summary = {
        "status": final_status,
        "system_date": system_date_str,
        "ticker": ticker,
        "output_dir": str(output_dir),
        "is_adr": is_adr,
        "categories": {
            k: v.get("status") if isinstance(v, dict) else v
            for k, v in category_statuses.items()
        },
        "files_created": files_created,
    }
    print(json.dumps(summary, indent=2))

    # ISS-119 (Loop8 cycle 2): INCOMPLETE on a critical category means
    # we lack data the downstream pipeline NEEDS (price/metrics/
    # financials/filing). Pre-fix this returned exit 0 — only FAILED
    # mapped to 1 — so an "incomplete" run silently passed CI/orches-
    # tration as success. Documented contract is `0=success, 1=failure,
    # 2=error` (project exit-code convention), so map INCOMPLETE to 1
    # alongside FAILED. PARTIAL stays 0 because the pipeline can still
    # produce a degraded report.
    return 1 if final_status in ("FAILED", "INCOMPLETE") else 0


# ---------------------------------------------------------------------------
# _build_di_wrappers -- bake env config into DI callables
# ---------------------------------------------------------------------------

def _build_di_wrappers(fmp_api_key: str):
    """Build DI wrappers for direct CLI execution.

    Each wrapper closes over environment-specific values (API keys,
    yfinance availability) so that ``_main_impl`` receives callables
    with the simple signatures it expects.
    """
    from scripts.sources.yahoo_finance import (
        _run_yfinance_fallback_impl,
        HAS_YFINANCE as has_yfinance,
    )
    from scripts.sources.fmp import (
        _fetch_filing_metadata_from_fmp_impl,
        _fetch_filing_date_impl,
        _run_fmp_fallback_impl,
        fetch_insider_from_fmp,
        fetch_segmented_revenues_from_fmp,
    )

    yf_module = None
    _has_yf = has_yfinance
    if _has_yf:
        try:
            import yfinance as yf_module  # type: ignore[no-redef]
        except ImportError:
            _has_yf = False

    def run_yfinance_fallback(ticker, financials, metrics, company, analyst):
        return _run_yfinance_fallback_impl(
            ticker, financials, metrics, company, analyst,
            has_yfinance=_has_yf, yf_module=yf_module,
        )

    def fetch_filing_data(ticker, is_adr=False):
        return _fetch_filing_data_impl(
            ticker, is_adr=is_adr, fmp_api_key=fmp_api_key,
            fetch_fmp_metadata_fn=_fetch_filing_metadata_from_fmp_impl,
            fetch_filing_date_fn=_fetch_filing_date_impl,
        )

    def fetch_fmp_metadata(ticker, filing_type, limit=1):
        return _fetch_filing_metadata_from_fmp_impl(
            ticker, filing_type, limit, fmp_api_key=fmp_api_key,
        )

    def run_fmp_fallback(ticker, *, financials_data, metrics_data,
                         analyst_data, earnings_combined,
                         want_financials=False, want_metrics=False,
                         want_analyst=False, want_earnings=False,
                         as_of_date=""):
        return _run_fmp_fallback_impl(
            ticker,
            financials_data=financials_data, metrics_data=metrics_data,
            analyst_data=analyst_data, earnings_combined=earnings_combined,
            fmp_api_key=fmp_api_key,
            want_financials=want_financials, want_metrics=want_metrics,
            want_analyst=want_analyst, want_earnings=want_earnings,
            as_of_date=as_of_date,
        )

    def fetch_segmented_from_fmp(ticker):
        # No key -> no fallback; the FDS failure stands and fetch.py promotes
        # to filing revenue notes exactly as before.
        if not fmp_api_key:
            return None
        return fetch_segmented_revenues_from_fmp(ticker, fmp_api_key=fmp_api_key)

    def fetch_insider(ticker, as_of):
        return fetch_insider_from_fmp(ticker, as_of=as_of, fmp_api_key=fmp_api_key)

    return (fetch_filing_data, run_yfinance_fallback, fetch_fmp_metadata,
            run_fmp_fallback, fetch_segmented_from_fmp,
            fetch_insider if fmp_api_key else None)


# ---------------------------------------------------------------------------
# main -- direct CLI entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    """Direct CLI execution: ``python3 scripts/fetch.py -t AAPL -o /tmp/out``

    Reads FMP_API_KEY from env and builds DI wrappers for all callables.
    """
    args = parse_args()
    fmp_api_key = os.environ.get("FMP_API_KEY", "")
    (fetch_filing_data_fn, run_yfinance_fallback_fn, fetch_fmp_metadata_fn,
     run_fmp_fallback_fn, fetch_segmented_from_fmp_fn,
     fetch_insider_from_fmp_fn) = _build_di_wrappers(fmp_api_key)
    exit_code = _main_impl(
        args,
        fetch_filing_data_fn=fetch_filing_data_fn,
        run_yfinance_fallback_fn=run_yfinance_fallback_fn,
        fetch_filing_metadata_from_fmp_fn=fetch_fmp_metadata_fn,
        run_fmp_fallback_fn=run_fmp_fallback_fn,
        fetch_segmented_from_fmp_fn=fetch_segmented_from_fmp_fn,
        fetch_insider_from_fmp_fn=fetch_insider_from_fmp_fn,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
