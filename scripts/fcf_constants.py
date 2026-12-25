"""String constants for extract_fcf dual-path selection.

Single source of truth — imported by scripts/extract_fcf.py,
prompts/evaluate-valuation.md (docs only), and
tests/test_extract_fcf.py. Do NOT copy-paste these literals; a typo
in a consumer would silently misclassify outputs.
"""

from typing import Final, FrozenSet

# fcf_selection_reason enum — 11 values:
#   6 state-machine terminal states,
#   3 emit-phase failures (shares_unavailable, share_count_basis_unverified,
#     split_history_unknown),
#   2 data-integrity fail-closes (insufficient_quarters_for_aligned_window,
#     cumulative_cash_flow_suspected).
# FCF_SELECTION_REASONS below is the single source of truth; every consumer
# listed in .claude/rules/producer-consumer.md §2 must move in the same
# commit as this set.
FCF_SELECTION_REASON_LOW_DIVERGENCE_DEFAULT = "low_divergence_default"
FCF_SELECTION_REASON_SINGLE_PATH_ONLY = "single_path_only"
FCF_SELECTION_REASON_NI_SIGN_ANCHOR = "ni_sign_anchor"
FCF_SELECTION_REASON_FALLBACK_MIN_ABS = "fallback_min_abs"
FCF_SELECTION_REASON_BOTH_OPPOSITE_SIGN_NULL = "both_opposite_sign_null"
FCF_SELECTION_REASON_BOTH_INVALID_NULL = "both_invalid_null"
# Emit-phase failure: state machine computed a valid TTM but Stage 4
# couldn't divide by shares (balance sheet missing / outstanding_shares
# non-positive). fcf_per_share=None in this case.
FCF_SELECTION_REASON_SHARES_UNAVAILABLE = "shares_unavailable"
# Emit-phase failures, share-basis gate (plan 2026-11-12, ISS-081): a valid
# TTM exists and shares are positive, but a split is dated after the share
# count (price is split-adjusted, the count may not be), price x the count is
# far below the company's own cap (same code, `errors` says which), or the split
# history is missing / does not reach the share count's date. Values equal
# scripts.corporate_actions.SHARE_BASIS_UNVERIFIED / SPLIT_HISTORY_UNKNOWN.
# fcf_per_share=None in both cases.
FCF_SELECTION_REASON_SHARE_BASIS_UNVERIFIED = "share_count_basis_unverified"
FCF_SELECTION_REASON_SPLIT_HISTORY_UNKNOWN = "split_history_unknown"
# Pre-aggregation failure (DL4): aligned_quarters could not build a
# valid 4-quarter window (intersection_lt_4, non_consecutive,
# unparseable_fiscal_period, missing_required_field,
# statement_metadata_mismatch, or duplicate_report_period).
# fcf_per_share=None in this case.
FCF_SELECTION_REASON_INSUFFICIENT_QUARTERS = "insufficient_quarters_for_aligned_window"
# Post-aggregation data-integrity failure: the aligned window is
# structurally valid but at least one cash-flow row looks year-to-date
# CUMULATIVE (US 10-Q cash flows are YTD by construction; a provider that
# does not de-cumulate emits an n-quarter row under a well-formed quarter
# key). Summing it double-counts earlier quarters, so TTM FCF is refused
# rather than emitted wrong. Detected by
# `scripts.schemas.quarter_window.detect_cumulative_cash_flow`.
# fcf_per_share=None in this case.
FCF_SELECTION_REASON_CUMULATIVE_CASH_FLOW = "cumulative_cash_flow_suspected"

# fresh-loop2-cycle2 ISS-020: closed-vocabulary frozenset + validator
# so consumers can detect typos at emit time. Pre-fix any string was
# acceptable; a misspelled reason ("low_divergance_default") would
# slip into fcf_inputs.json and silently mis-classify the run.
FCF_SELECTION_REASONS: Final[FrozenSet[str]] = frozenset({
    FCF_SELECTION_REASON_LOW_DIVERGENCE_DEFAULT,
    FCF_SELECTION_REASON_SINGLE_PATH_ONLY,
    FCF_SELECTION_REASON_NI_SIGN_ANCHOR,
    FCF_SELECTION_REASON_FALLBACK_MIN_ABS,
    FCF_SELECTION_REASON_BOTH_OPPOSITE_SIGN_NULL,
    FCF_SELECTION_REASON_BOTH_INVALID_NULL,
    FCF_SELECTION_REASON_SHARES_UNAVAILABLE,
    FCF_SELECTION_REASON_SHARE_BASIS_UNVERIFIED,
    FCF_SELECTION_REASON_SPLIT_HISTORY_UNKNOWN,
    FCF_SELECTION_REASON_INSUFFICIENT_QUARTERS,
    FCF_SELECTION_REASON_CUMULATIVE_CASH_FLOW,
})


def validate_fcf_selection_reason(reason):
    """Raise ValueError if `reason` is not None and not in
    FCF_SELECTION_REASONS. Acts as a boundary check for emit sites.
    Returns the reason for chaining.
    """
    if reason is None:
        return reason
    if reason not in FCF_SELECTION_REASONS:
        raise ValueError(
            f"fcf_selection_reason={reason!r} is not in the closed "
            f"vocabulary {sorted(FCF_SELECTION_REASONS)} — likely a "
            f"typo. Use one of the FCF_SELECTION_REASON_* constants."
        )
    return reason


# fcf_source enum (2 non-null values; None represents "no valid fcf")
FCF_SOURCE_API_FCF = "api_fcf"
FCF_SOURCE_OCF_MINUS_CAPEX = "ocf_minus_capex"

# Algorithm threshold — 20% divergence separates "methods agree" from
# "must decide". Hard threshold (no hysteresis — see spec §Known limitations).
DIVERGENCE_THRESHOLD = 0.20
