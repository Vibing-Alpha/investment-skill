"""Deterministic STATEMENT-INTEGRITY surfacer for fetched financial data.

Named failure modes this prevents (2026-08-28 Cowork run, 6 tickers, plus
the local corpus of 41 stored reports):

1. **A sign that flips inside one column.** `interest_expense` carried a lone
   negative on BE (-17.9M among positives), RKLB (-581k), SNDK (-40M) and
   GOOG (-438M), and the provider's own `metrics_snapshot.interest_coverage`
   turned RKLB's into **-7.55**. `capital_expenditure` reversed convention
   part-way through SNDK's series (negative for 7 quarters, positive for 3)
   and carried a lone positive on AAOI and P — P's is the LATEST quarter, so
   a TTM free-cash-flow figure built on it is wrong by twice the capex.
2. **A metrics snapshot a quarter behind the statements, with nothing saying
   so.** SNDK's snapshot sat at 2026-01-02 while the statements reached
   2026-04-03; SPCX's described a capital base roughly 4x smaller than the
   post-IPO one. Consumers read `debt_to_equity` / `interest_coverage` /
   `earnings_per_share` straight off it.
3. **A statement basis that changes mid-series.** SPCX mixes two S-1/A rows
   with one 10-Q; across that boundary `deferred_revenue` appears to collapse
   13,236M -> 7,977M while `deposit_liabilities` goes null -> 14,286M. It is
   a field-mapping shift, not a business event.

Added 2026-12-11 (field runs of 2026-12-09/10, each measured against the 74
stored `02_financial_data.json` before it shipped; numbers at each constant):

4. **Another company's rows under the same ticker.** SAIL mixes 3 rows filed
   by its predecessor (CIK 1627857) with 7 of the current registrant (CIK
   2030781); `statement_basis_boundaries` was `[]`.
5. **A net income its own components do not reach.** IRDM 2026-09-30: a
   103.9M after-tax remeasurement gain in 106.9M of net income carried ROE
   to 28% and a +192% EPS "beat"; PANW 2026-10-31 does not tie by 914M.
6. **A debt column that goes null while the debt is still there.** PL:
   `total_debt` 462M, then null on three rows beside a live $460M
   convertible.
7. **"Not checked" reading as "clean".** SPCX's FMP rows carry no
   `form_type`, so the basis checks skipped every row and reported `[]`.

DESIGN — surface evidence, never a verdict. Same contract as
`scripts/anomaly.py`, settled there over three cold-review rounds and
recorded again in `.claude/skills/score-business/gotchas.md`: a threshold
script cannot reliably tell a genuine economic sign change from a provider
convention change, and each way it could FALSELY confirm one feeds a bad
number into scoring. So this module notices and reports; the agent
adjudicates, per `prompts/score-fundamental.md`. Nothing here mutates a
value, nullifies a field, or emits a "corrupt" flag.

SCOPE — every rule below was measured against the 41 stored reports before
it shipped, and each is narrowed to where it had NO false positives:

- Sign checks run on `interest_expense` and `capital_expenditure` ONLY.
  Those two are economically single-signed within a reporting convention.
  A generic "any numeric column whose signs disagree" scan fires on
  `net_income`, free cash flow and `issuance_or_repayment_of_debt_securities`,
  where a sign change is ordinary news. Measured: 14 of 79 series flagged,
  every one a genuine provider artifact.
- Basis boundaries report REGISTRATION statements among periodic filings,
  duplicate fiscal-period labels, and mixed label formats. Raw form-type
  heterogeneity is NOT reported: 10 of 15 such flags over the corpus are
  just the fiscal-Q4 row arriving from the 10-K, which is routine.
- All-null and all-zero column scans are deliberately ABSENT. Every
  all-zero column in the corpus (`dividends_per_common_share`,
  `preferred_dividends_impact`, `net_income_discontinued_operations`,
  `net_income_non_controlling_interests`, `current_investments`) is
  legitimately zero — a 0/10 true-positive rate. The one demonstrated harm
  from an all-null column (BE's SBC read as "SBC is low") was fixed where it
  happened, in `scripts.adr.detect`, not with a telemetry block.

Written into `02_financial_data.json` as `data_quality`, beside
`anomalous_quarters` — the file the fundamental agent actually reads.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Mapping, Optional

# Columns whose sign is fixed by reporting convention rather than by the
# business. Each earns its place with a demonstrated failure (see module
# docstring); do not widen this set without another one.
# Fields with a FIXED sign convention within one provider's series, so that
# both signs appearing in one column is evidence of something (a convention
# change, a netting/reversal, or a mapping error). The detector is generic;
# only this list decides what it looks at, and a field missing from it is a
# defect nothing reports — NOW 2026-08-30 carried a -368,000,000 SBC quarter
# among four positive ones (the 10-Q says +655M) and it passed unremarked
# into `growth_stock_mode.sbc_ratio`.
# Fields a PROVIDER TTM ratio divides by, where the column can be populated
# on some quarters and null on others. A sparse denominator produces a ratio
# whose numerator spans 12 months and whose denominator spans 3 — positive,
# correctly signed and ~4x flattering, which is invisible to every other
# check here. NOW 2026-08-30: `interest_expense` on 1 of 5 quarters,
# `metrics_snapshot.interest_coverage` 36.55 against a recomputed 7.6x.
# Add a field here only with a named ratio it corrupts.
_TTM_INPUT_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("income_statements", "interest_expense",
     "metrics_snapshot.interest_coverage"),
)
_TTM_WINDOW_QUARTERS = 4

_SIGN_CHECKED_FIELDS: tuple[tuple[str, str], ...] = (
    ("income_statements", "interest_expense"),
    ("cash_flows", "capital_expenditure"),
    ("cash_flows", "share_based_compensation"),
    ("cash_flows", "depreciation_and_amortization"),
)

# Periodic reports. Anything else in `form_type` — S-1, S-1/A, F-1, 424B4,
# 10-12B — is a registration or transition document whose statements can be
# built on a different basis than the periodic series around it.
_PERIODIC_FORM_TYPES = frozenset({
    "10-K", "10-Q", "20-F", "40-F", "6-K", "11-K",
})

# The REGISTRANT's CIK, from the EDGAR archive path of the filing a row came
# from. Not the accession-number prefix: that is the CIK of whoever SUBMITTED
# the filing, very often a filing agent (0001628280 Workiva, 0001193125
# Donnelley, 0000950170 Toppan Merrill). Measured 2026-12-11 over 74 stored
# `02_financial_data.json`: 11 carry more than one accession prefix within a
# family and 10 of those are filing agents; the `filing_url` CIK differs
# within a family in exactly one — SAIL, the real predecessor entity.
_FILER_CIK_RE = re.compile(r"/edgar/data/0*(\d+)/")

# |net_income - (operating_income + nonoperating_income_expense
#   - income_tax_expense)| as a share of the row's revenue, above which the
# row is reported. Measured 2026-12-11 over the 386 rows in the stored corpus
# that carry all five fields: the residual is continuous from 0 to 12.9% of
# revenue — BE sits at 5-13% on every quarter, NOW at ~4%, ATI at ~3%: what a
# provider files under `nonoperating` differs by issuer — and the next value
# is 26.5%. Every row above the gap is either a disclosed one-time item that
# the components omit (IRDM 2026-09-30 42.3%, the Aireon remeasurement gain;
# TWST 2025-06-30 50.9%, a 48.9M gain on sale of a business) or a row whose
# components cannot be reconciled at all (PANW 2026-10-31 26.5%, COHR
# 2026-08-13's operating_income of -1,898M on 1,806M revenue).
# Since 2026-12-12 the compared share divides by max(revenue,
# |operating_income|) — a tiny-revenue, large-loss quarter otherwise flags a
# routine residual; the same 12 corpus rows flag. The emitted
# `gap_pct_of_revenue` stays the plain revenue share.
_NI_BRIDGE_GAP_SHARE_OF_REVENUE = 0.20

# A quarter whose non-operating result is over half its operating income AND
# over a fifth of revenue: large enough to move its net income and any P/E
# summing it (GOOG 2026-Q1/Q2: 37.7B and 98.0B against 40B of operating
# income halved the trailing P/E). The size is a fact; whether the item recurs
# is not known from the row. Both tests: the first alone fires on a
# break-even operating line, the second alone on a normal treasury book.
_NONOP_SHARE_OF_OPERATING_INCOME = 0.50
_NONOP_SHARE_OF_REVENUE = 0.20

# Rounding room when debt fields of one row are compared.
_DEBT_TOLERANCE = 0.01


def _finite(v: Any) -> Optional[float]:
    """Finite float, else None. Booleans are REJECTED, not coerced: a bool in
    a numeric slot is drift, and `float(True) == 1.0` would manufacture a
    positive sign out of it."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _as_date(v: Any):
    """`datetime.date` from an ISO `report_period`, else None.

    Cold review 2026-08-28: comparing these as raw TEXT let a malformed row
    win a `max()` (`"not-a-date"` sorts after every real date, manufacturing
    a one-quarter snapshot lag) and made unpadded dates sort wrong
    (`2026-2-01` after `2026-10-01`), which scrambles the run-length view of
    signs. A non-string value also reached the sort key through
    `r.get(...) or ""` — an int is truthy — and raised TypeError, breaking
    this module's never-raises contract.
    """
    import datetime as _dt
    if not isinstance(v, str):
        return None
    raw = v.strip()
    # The WHOLE string must be a date or an ISO timestamp. Slicing `[:10]`
    # accepted junk with a date-shaped prefix (`2026-06-30JUNK`,
    # `2026-08-14 trailing`) and then asserted alignment for a malformed
    # snapshot period — the same truncation defect fixed in indicators.py
    # the same day, transplanted here (cold review 2026-08-29).
    for parse in (
        lambda t: _dt.date.fromisoformat(t),
        # Unpadded ISO-like forms (`2026-2-01`) are real dates a provider
        # does emit and fromisoformat rejects.
        lambda t: _dt.datetime.strptime(t, "%Y-%m-%d").date(),
        # Full timestamps.
        lambda t: _dt.datetime.fromisoformat(
            t[:-1] + "+00:00" if t.endswith("Z") else t).date(),
    ):
        try:
            return parse(raw)
        except ValueError:  # fail-open-ok: an unparseable period is reported as unknown, never assumed — every caller treats None as "not comparable" (excluded from every dated check — signs, snapshot lag, bridge, debt dropout, duplicate labels)
            continue
    return None


def _dict_rows(payload: Mapping, family: str) -> List[Dict]:
    rows = payload.get(family)
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _chronological(rows: List[Dict]) -> List[Dict]:
    """Oldest-first by PARSED date. Producers are not guaranteed to order
    rows, and a run-length view of signs is meaningless in an arbitrary
    order. Rows whose period will not parse sort last, deterministically,
    rather than raising or landing among the real dates."""
    import datetime as _dt
    return sorted(
        rows,
        key=lambda r: (
            _as_date(r.get("report_period")) is None,
            _as_date(r.get("report_period")) or _dt.date.min,
        ),
    )


def _base_form_type(raw: Any) -> Optional[str]:
    """`10-Q/A` -> `10-Q`. An amendment restates the same periodic report."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().upper()
    if not s:
        return None
    return s.split("/", 1)[0].strip()


def _filer_cik(row: Mapping) -> Optional[str]:
    """Registrant CIK from the row's `filing_url`, leading zeros stripped,
    else None. See `_FILER_CIK_RE` for why not the accession prefix."""
    url = row.get("filing_url")
    if not isinstance(url, str):
        return None
    m = _FILER_CIK_RE.search(url)
    return m.group(1) if m else None


def _sign_name(v: float) -> str:
    return "positive" if v > 0 else "negative"


def _detect_sign_inconsistencies(payload: Mapping) -> List[Dict]:
    out: List[Dict] = []
    for family, field in _SIGN_CHECKED_FIELDS:
        rows = _chronological(_dict_rows(payload, family))
        observations = []
        for r in rows:
            # A row that cannot be dated cannot be placed in a run.
            # Sorting such rows to the end fabricated a chronology the
            # prompt then reads as "a stray final period" (cold review
            # 2026-08-29). Excluded here; counted in `undateable_rows`.
            if _as_date(r.get("report_period")) is None:
                continue
            v = _finite(r.get(field))
            # A zero has no sign. It is excluded from the sign read here and
            # is a separate question (SNDK's zero-filled
            # `issuance_or_repayment_of_debt_securities`) this module does
            # not claim to answer.
            if v is None or v == 0:
                continue
            observations.append((r, v))
        if len(observations) < 2:
            continue
        signs = [_sign_name(v) for _, v in observations]
        if len(set(signs)) < 2:
            continue

        runs: List[List[Any]] = []
        for s in signs:
            if runs and runs[-1][0] == s:
                runs[-1][1] += 1
            else:
                runs.append([s, 1])

        positives = signs.count("positive")
        dominant = "positive" if positives * 2 > len(signs) else (
            "negative" if positives * 2 < len(signs) else None
        )
        minority = [
            {
                "report_period": r.get("report_period"),
                "value": v,
                "form_type": r.get("form_type"),
            }
            for (r, v), s in zip(observations, signs)
            if dominant is not None and s != dominant
        ]
        out.append({
            "family": family,
            "field": field,
            "observations": len(observations),
            "sign_runs": runs,
            "dominant_sign": dominant,
            "minority_count": len(minority) if dominant is not None else None,
            "minority_periods": minority,
            "note": (
                f"`{field}` carries both signs within one series. This is "
                f"evidence, NOT a verdict: it can be a provider convention "
                f"change, a netting/reversal, or a mapping error, and which "
                f"one it is cannot be settled from the numbers. A single "
                f"minority period reads as a stray; two long runs read as a "
                f"convention change. Corroborate against the filing before "
                f"using this column, and treat any provider-derived ratio "
                f"built on it (e.g. `metrics_snapshot.interest_coverage`) as "
                f"unknown until you have."
            ),
        })
    return out


def _detect_sparse_ttm_inputs(payload: Mapping) -> List[Dict]:
    """Fields that are populated on SOME of the trailing quarters but not all.

    Reports coverage, never a verdict: a provider TTM ratio built on a
    partly-null column mixes window lengths, and the consumer cannot tell
    that from the ratio's face.

    A column null on EVERY quarter is excluded, on the narrower ground that
    it carries no PARTIAL evidence to mis-weight — not on any claim about
    what the provider builds from it (measured 2026-08-30: no stored artifact
    has a wholly-absent trailing-4Q `interest_expense` beside a finite
    snapshot `interest_coverage`, so the case is unobserved here). If one
    appears, `snapshot_period_alignment` and the sign check still speak; this
    detector answers only "is the column partly populated".

    The window is the last four DATEABLE rows of the family, which is not
    guaranteed to be the window the provider's own ratio used — 8 of 22
    stored snapshots carry a `report_period` different from their latest
    statement. `snapshot_period_alignment` is the field that answers that
    question; this one answers coverage.
    """
    out: List[Dict] = []
    for family, field, ratio in _TTM_INPUT_FIELDS:
        rows = _chronological(_dict_rows(payload, family))
        rows = [r for r in rows if _as_date(r.get("report_period")) is not None]
        window = rows[-_TTM_WINDOW_QUARTERS:]
        if len(window) < _TTM_WINDOW_QUARTERS:
            continue      # not a full trailing window — nothing to compare
        populated = [r for r in window if _finite(r.get(field)) is not None]
        if not populated or len(populated) == len(window):
            continue      # wholly absent, or complete
        out.append({
            "family": family,
            "field": field,
            "window_quarters": len(window),
            "populated_quarters": len(populated),
            "populated_periods": [r.get("report_period") for r in populated],
            "note": (
                f"`{field}` is reported on {len(populated)} of the trailing "
                f"{len(window)} quarters. A provider TTM ratio built on it "
                f"(`{ratio}`) divides a 12-month numerator by a "
                f"{len(populated)}-quarter denominator, which flatters it by "
                f"roughly {len(window) / len(populated):.0f}x. This is "
                f"evidence about COVERAGE, not about the values themselves — "
                f"each reported figure may be perfectly correct. Recompute "
                f"from the quarters that carry the field, say which ones, or "
                f"mark the ratio `unknown`."
            ),
        })
    return out


def _detect_snapshot_alignment(payload: Mapping) -> Dict:
    snapshot = payload.get("metrics_snapshot")
    snapshot_rp_raw = (
        snapshot.get("report_period") if isinstance(snapshot, Mapping) else None
    )
    snapshot_date = _as_date(snapshot_rp_raw)
    snapshot_rp = snapshot_rp_raw if snapshot_date is not None else None

    # PARSED dates only. An unparseable row is not evidence of a newer
    # statement, and letting one win the comparison as text manufactured a
    # lag the fundamental prompt treats as reason to discard the snapshot.
    dated = [
        (_as_date(r.get("report_period")), r.get("report_period"))
        for r in _dict_rows(payload, "income_statements")
    ]
    dated = [(d, raw) for d, raw in dated if d is not None]
    latest = max(dated)[1] if dated else None

    newer: Optional[int] = None
    if snapshot_date is not None and dated:
        newer = sum(1 for d, _ in dated if d > snapshot_date)

    return {
        "snapshot_report_period": snapshot_rp,
        "latest_statement_report_period": latest,
        # None means "not determinable", never "aligned" — reporting 0 for a
        # snapshot with no period would assert an alignment nobody checked
        # (GOOG 2026-08-03 has no snapshot period at all).
        "statements_newer_than_snapshot": newer,
        "note": (
            "`metrics_snapshot` is the provider's own TTM roll-up and can lag "
            "the statements. When `statements_newer_than_snapshot` is above "
            "0, every ratio read off the snapshot (`debt_to_equity`, "
            "`interest_coverage`, `earnings_per_share`, margins) describes an "
            "older capital base — recompute from `income_statements` / "
            "`balance_sheets` rather than quoting it. `null` means the lag "
            "could not be determined, not that it is zero."
        ),
    }


def _detect_basis_boundaries(payload: Mapping) -> List[Dict]:
    out: List[Dict] = []
    for family in ("income_statements", "balance_sheets", "cash_flows"):
        rows = _chronological(_dict_rows(payload, family))
        if not rows:
            continue

        non_periodic = [
            {"report_period": r.get("report_period"),
             "form_type": r.get("form_type")}
            for r in rows
            if (_base_form_type(r.get("form_type")) is not None
                and _base_form_type(r.get("form_type"))
                not in _PERIODIC_FORM_TYPES)
        ]
        if non_periodic and len(non_periodic) != len(rows):
            out.append({
                "kind": "non_periodic_form_type",
                "family": family,
                "rows": non_periodic,
                "note": (
                    "Rows sourced from a registration/transition document sit "
                    "beside periodic filings. Line items can be mapped to "
                    "different labels on either side of that boundary, so a "
                    "field's apparent jump across it may be a mapping shift "
                    "rather than a business event (SPCX, Financial Datasets "
                    "rows fetched 2026-08: `deferred_revenue` 13,236M -> "
                    "7,977M while `deposit_liabilities` goes null -> "
                    "14,286M). Verify any cross-boundary trend against the "
                    "filing before scoring it, and do not build a growth rate "
                    "across it without saying you did."
                ),
            })

        by_filer: Dict[str, List[Dict]] = {}
        for r in rows:
            cik = _filer_cik(r)
            if cik is not None:
                by_filer.setdefault(cik, []).append(r)
        if len(by_filer) > 1:
            def _span(fr):
                # Range from dated rows only; an undateable row still makes
                # its filer a filer, it just has no date to report.
                ds = [r.get("report_period") for r in fr
                      if _as_date(r.get("report_period")) is not None]
                return (ds[0], ds[-1]) if ds else (None, None)
            out.append({
                "kind": "filer_entity_change",
                "family": family,
                "filers": [
                    {"cik": cik,
                     "rows": len(fr),
                     "first_report_period": span[0],
                     "last_report_period": span[1]}
                    for cik, fr in by_filer.items()
                    for span in (_span(fr),)
                ],
                "note": (
                    "Rows in this series were filed by more than one SEC "
                    "registrant (the CIK in each row's `filing_url`). Check "
                    "the filings for which it is. A predecessor company — a "
                    "re-IPO, a spin-off, a reused ticker — describes a "
                    "different business and capital base (SAIL: the "
                    "predecessor's rows carry ~94M shares against ~560M): "
                    "build no trend across it, use the current registrant's "
                    "rows and say which you excluded. The same business "
                    "under a new or co-registrant CIK (holding-company "
                    "reorganization, redomicile, a combined parent and "
                    "operating-partnership filing) is not a reason to "
                    "exclude rows. Null dates mean the filer's rows carry no "
                    "parseable period."
                ),
            })

        labels = [r.get("fiscal_period") for r in rows
                  if isinstance(r.get("fiscal_period"), str)
                  and r.get("fiscal_period")]
        # A duplicate is one label on two rows in the SAME year. A label
        # recurring once per fiscal year is ordinary — SPCX carries `Q1` a
        # year apart, and flagging that discourages a legitimate YoY
        # comparison. An earlier narrowing used `"-" in label` as a proxy
        # for "year-qualified"; it missed a genuine same-year collision on
        # a bare `Q1`, missed `FY2026` / `2026Q1` / `Q1 2026` / `2026/Q1`
        # entirely, and counted `TTM-LTM` as qualified (cold review
        # 2026-08-29). Ask the real question instead, off report_period.
        _by_label: Dict[str, List[int]] = {}
        for r in rows:
            lbl = r.get("fiscal_period")
            d = _as_date(r.get("report_period"))
            if isinstance(lbl, str) and lbl and d is not None:
                _by_label.setdefault(lbl, []).append(d.year)
        duplicates = sorted({
            lbl for lbl, years in _by_label.items()
            if len(years) != len(set(years))
        })
        if duplicates:
            out.append({
                "kind": "duplicate_fiscal_period_label",
                "family": family,
                "labels": duplicates,
                "note": (
                    "Two or more rows carry the same `fiscal_period` label "
                    "while covering different periods. Key any quarter by "
                    "`report_period`, not by this label."
                ),
            })

        # `2026-Q2` vs a bare `Q1`: a year-qualified label and an unqualified
        # one in the same series cannot be ordered or compared as written.
        formats = {("dated" if "-" in lbl else "bare") for lbl in labels}
        if len(formats) > 1:
            out.append({
                "kind": "mixed_fiscal_period_label_format",
                "family": family,
                "formats": sorted(formats),
                "note": (
                    "`fiscal_period` mixes year-qualified labels (`2026-Q2`) "
                    "with bare ones (`Q1`) in one series — the bare labels "
                    "carry no year and must not be sorted or matched as text."
                ),
            })
    return out


def _basis_coverage(payload: Mapping) -> Dict:
    """How many rows each basis check could NOT read, per family.

    2026-12-11 SPCX: FMP-fallback rows carry no `form_type` (and its balance
    and cash rows no `filing_url`), so both checks above silently skip them
    and `statement_basis_boundaries == []` reads as "checked, clean". Absence
    is still not a boundary — this says how much was not looked at.
    """
    fams = ("income_statements", "balance_sheets", "cash_flows")
    return {
        "rows_without_form_type": {
            fam: sum(1 for r in _dict_rows(payload, fam)
                     if _base_form_type(r.get("form_type")) is None)
            for fam in fams
        },
        "rows_without_filer_cik": {
            fam: sum(1 for r in _dict_rows(payload, fam)
                     if _filer_cik(r) is None)
            for fam in fams
        },
        "note": (
            "Rows the `statement_basis_boundaries` checks could not read: "
            "without `form_type` a registration-statement row cannot be "
            "told from a periodic one, and without a filer CIK a "
            "predecessor entity's row cannot be told from the current "
            "registrant's. A non-zero count means an empty "
            "`statement_basis_boundaries` is NOT evidence the series is "
            "clean for those rows — it was not checked. Treat a trend "
            "across them as unverified."
        ),
    }


def _detect_net_income_bridge_gaps(payload: Mapping) -> tuple:
    """Rows whose own components do not reach their `net_income`.

    Evidence, not a verdict: the residual can be a disclosed one-time item
    the provider left out of `nonoperating_income_expense`, a discontinued
    operation, or a mis-mapped field, and which it is cannot be settled from
    the row. What the row CAN say is that its net income contains something
    its operating and non-operating lines do not — so any ratio built on it
    (ROE, net margin, EPS growth, P/E, an EPS surprise) carries that item.
    Threshold and measurement: `_NI_BRIDGE_GAP_SHARE_OF_REVENUE`.

    Returns (gaps, coverage). Coverage counts the rows the bridge could not
    compute: FMP-fallback rows carry no `nonoperating_income_expense`, and on
    rows converted in part (`_mixes_currencies`) the components are in different
    currencies — an empty `gaps` must not read as "checked, clean" there.
    """
    out: List[Dict] = []
    rows = [r for r in _chronological(_dict_rows(payload, "income_statements"))
            if _as_date(r.get("report_period")) is not None]
    if _mixes_currencies(payload):
        return [], _bridge_coverage(0, len(rows), mixed_currency=True)
    from scripts.schemas.quarter_window import row_matches_period
    checked = 0
    for r in rows:
        # The gaps are read as QUARTERS; an annual or TTM row sharing Q4's
        # date would list a second gap under the same report_period. Only
        # rows known to be quarterly are bridged; the rest are unchecked.
        if not row_matches_period(r, "quarterly"):
            continue
        ni = _finite(r.get("net_income"))
        oi = _finite(r.get("operating_income"))
        nonop = _finite(r.get("nonoperating_income_expense"))
        tax = _finite(r.get("income_tax_expense"))
        rev = _finite(r.get("revenue"))
        if None in (ni, oi, nonop, tax, rev) or rev <= 0:
            continue
        bridge = oi + nonop - tax
        gap = ni - bridge
        share = abs(gap) / rev
        pct = round(share * 100, 2)
        # Scale the threshold by the larger of revenue and the operating
        # line: on a 2M-revenue, 60M-loss quarter a routine 0.6M minority
        # interest is 30% of revenue. Corpus: the same 12 rows flag.
        scaled = abs(gap) / max(rev, abs(oi))
        if not all(math.isfinite(x) for x in (bridge, gap, share, pct,
                                                 scaled)):
            continue
        checked += 1
        if scaled <= _NI_BRIDGE_GAP_SHARE_OF_REVENUE:
            continue
        out.append({
            "report_period": r.get("report_period"),
            "net_income": ni,
            "bridge": bridge,
            "gap": gap,
            "gap_pct_of_revenue": pct,
            "note": (
                "`operating_income + nonoperating_income_expense - "
                "income_tax_expense` does not reach this row's "
                f"`net_income`; the gap is above "
                f"{_NI_BRIDGE_GAP_SHARE_OF_REVENUE:.0%} of the quarter's "
                "revenue or operating income, whichever is larger. Net income carries an item its components do not "
                "show — often a one-time gain or loss (IRDM 2026-09-30: an "
                "after-tax remeasurement gain of 103.9M on 106.9M of net "
                "income), sometimes a row that does not tie at all. Find "
                "the item in the filing before quoting any figure built on "
                "this quarter's net income: ROE, net margin, EPS and EPS "
                "growth, P/E, PEG, the earnings surprise, and the provider's "
                "`metrics_snapshot` ratios. If it is non-recurring, say so "
                "and use the figure without it, tagged [Filing:] / [Calc:] "
                "— except an EPS surprise, which is judged only on an actual "
                "and a consensus of one basis."
            ),
        })
    return out, _bridge_coverage(checked, len(rows) - checked)


def _bridge_coverage(checked: int, unchecked: int, *,
                     mixed_currency: bool = False) -> Dict:
    return {
        "rows_checked": checked,
        "rows_unchecked": unchecked,
        "note": (
            ("Statement rows mix currencies (converted to USD in part), so "
             "no row's bridge was computed. "
             if mixed_currency else "")
            + "`rows_unchecked` rows are rows not known to be quarterly, "
            "rows without positive "
            "revenue, or rows lacking a bridge component (FMP-fallback "
            "rows carry no `nonoperating_income_expense`) or a usable "
            "value. A non-zero count means an empty "
            "`net_income_bridge_gaps` is NOT evidence those quarters' net "
            "income ties — they were not checked."
        ),
    }


def _detect_debt_field_dropouts(payload: Mapping) -> List[Dict]:
    """`total_debt` null on the latest row(s) after a non-zero value.

    2026-12-11 PL: 462,480,000 through 2026-01-31, null on the three later
    rows while a $460M convertible was still outstanding — null read as zero
    overstates net cash by the whole convertible. Measured over the 74 stored
    artifacts: 6 carry a trailing null after a populated value; SAIL's
    earlier value is 0.0 (nothing to lose) and is excluded, the other five
    (PL, TWST, TXG, two P) are reported. `current_debt` /
    `non_current_debt` are deliberately not scanned on their own: they drop
    out beside a still-populated `total_debt` on CRWD, OKTA, RKLB, ATI and
    EME, where nothing a net-debt computation reads is missing.
    """
    # Several rows can share a date (an annual and a quarterly row, FDS page
    # duplicates). Judge each DATE, and where its rows disagree — two
    # registrants, or two different debt values — assert nothing: input
    # order must never decide which one the result reports.
    groups: Dict[Any, List[Dict]] = {}
    for r in _dict_rows(payload, "balance_sheets"):
        d = _as_date(r.get("report_period"))
        if d is not None:
            groups.setdefault(d, []).append(r)
    if not groups:
        return []

    def _one(values):
        s = set(values)
        return s.pop() if len(s) == 1 else None

    dates = sorted(groups)
    # A second filer CIK anywhere in the family is the evidence that a
    # predecessor exists; without it, unattributed rows (FMP backfill beside
    # FDS) are this registrant's own history (stored P/20260810).
    family_ciks = {c for g in groups.values()
                   for c in (_filer_cik(r) for r in g) if c is not None}
    null_periods: List[Any] = []
    last = None
    anchor_cik = None
    for d in reversed(dates):
        g = groups[d]
        ciks = {c for c in (_filer_cik(r) for r in g) if c is not None}
        if len(ciks) > 1:
            return []
        # Walk back through one registrant only — the nearest known filer
        # CIK: a predecessor entity's debt is not this company's gone missing.
        if ciks:
            cik = next(iter(ciks))
            if anchor_cik is None:
                anchor_cik = cik
            elif cik != anchor_cik:
                break
        # Where the date names its registrant, only that registrant's rows
        # speak for its debt; an unattributed row beside them does not.
        speakers = [r for r in g if _filer_cik(r) is not None] or g
        vals = {v for v in (_finite(r.get("total_debt")) for r in speakers)
                if v is not None}
        if len(vals) > 1:
            return []
        if not vals:
            null_periods.append(d.isoformat())
            continue
        if anchor_cik is not None and not ciks and len(family_ciks) > 1:
            # A value no filer CIK vouches for, behind a known registrant,
            # may be a predecessor's: assert nothing.
            return []
        last = (d.isoformat(), vals.pop())
        break
    if not null_periods or null_periods[0] != dates[-1].isoformat():
        return []
    if last is None or last[1] == 0:
        return []

    # On such rows total_debt is USD and the liabilities columns are native: their residual has no currency to state.
    mixed_currency = _mixes_currencies(payload)

    def _unallocated(r):
        tl, cl, ncl = (_finite(r.get(f)) for f in (
            "total_liabilities", "current_liabilities",
            "non_current_liabilities"))
        if None in (tl, cl, ncl):
            return None
        if mixed_currency:
            return None
        u = tl - cl - ncl
        # Non-finite residuals are unknown, and -0.0 is written as 0.0 so
        # the JSON does not depend on which row came first.
        # Negative = the provider double-counts a line: not an amount.
        return (u + 0.0) if math.isfinite(u) and u >= 0 else None
    latest_g = groups[dates[-1]]
    unallocated = _one(_unallocated(r) for r in (
        [r for r in latest_g if _filer_cik(r) is not None] or latest_g))
    return [{
        "field": "total_debt",
        "last_reported_period": last[0],
        "last_reported_value": last[1],
        "null_periods": list(reversed(null_periods)),
        "latest_unallocated_liabilities": unallocated,
        "note": (
            "`total_debt` was reported as non-zero and is null on the "
            "latest row(s). A null is NOT zero: do not compute net cash, "
            "enterprise value or leverage as if the debt were repaid. "
            "`latest_unallocated_liabilities` is total_liabilities minus "
            "current and non-current liabilities on the latest row — an "
            "amount the provider did not place in either (PL: 449.5M, the "
            "carrying value of its convertible); null means unknown. "
            "Take the debt from the "
            "filing, tagged [Filing:], or mark leverage `unknown`."
        ),
    }]


def _mixes_currencies(payload: Mapping) -> bool:
    """Files written before 2026-12-25: the fetch layer's ADR step converted
    some columns of a saved row and tagged the whole row USD.
    `currency_consistency` says how that ended, but its detector needs a gross
    profit: for a bank or an insurer it says nothing, and only the row tag is
    left."""
    ccy = payload.get("currency_consistency")
    status = ccy.get("status") if isinstance(ccy, Mapping) else None
    if status == "repaired":
        return False
    return status == "mixed_unrepairable" or any(
        r.get("_pre_conversion_currency")  # pre-conversion-currency-read-ok: a check that must not compare two currencies; reads no amount
        for family in ("income_statements", "balance_sheets")
        for r in _dict_rows(payload, family))


def debt_contradictions(payload: Mapping) -> List[Dict]:
    """Balance rows whose debt fields cannot all be true, one entry per row
    period, with the amount in dispute. Also read by `historical_multiples`,
    which withholds EV multiples when the amount is material.

    Three kinds (corpus, 2026-12-23): `sum` — ATI's `total_debt` 33M equals
    its current part while `non_current_debt` says 1,795M (a total ABOVE its
    parts is no conflict: Yahoo's and FMP's total counts leases, 23bn of WMT's
    74bn, and their parts do not); `non_current_missing` — ATI's next row has
    that field null, still with `total_debt` equal to the current part, and its
    other liabilities did not fall by it on any later row of the same registrant
    (growth of the current debt releases nothing: new short-term borrowing looks
    the same as debt that fell due);
    `exceeds_liabilities` — non-current debt above ALL non-current
    liabilities (BKNG, MRAAY), of which only the excess is provable.
    """
    if _mixes_currencies(payload):
        return []
    # Sorted by content first: among rows of one date, input order decides nothing.
    rows = [r for r in _chronological(
                sorted(_dict_rows(payload, "balance_sheets"), key=repr))
            if _as_date(r.get("report_period")) is not None]

    def _non_current_liabilities(r):
        tl = _finite(r.get("total_liabilities"))
        cl = _finite(r.get("current_liabilities"))
        return None if tl is None or cl is None else tl - cl

    worst: Dict[str, Dict] = {}
    for r in rows:
        total = _finite(r.get("total_debt"))
        current = _finite(r.get("current_debt"))
        non_current = _finite(r.get("non_current_debt"))
        room = _non_current_liabilities(r)
        found = []
        if None not in (total, current, non_current):
            parts = current + non_current
            if parts - total > _DEBT_TOLERANCE * max(abs(total), abs(parts)):
                found.append(("sum", parts - total))
        if (non_current is not None and room is not None and room >= 0
                and non_current > room * (1 + _DEBT_TOLERANCE)):
            found.append(("exceeds_liabilities", non_current - room))
        if (non_current is None and None not in (total, current, room) and room >= 0
                and abs(total - current) <= _DEBT_TOLERANCE * abs(total)):
            # (date, non-current debt, other liabilities) up to this date,
            # without rows known to be another registrant's.
            day, cik = _as_date(r["report_period"]), _filer_cik(r)
            own = [(_as_date(x["report_period"]), _finite(x.get("non_current_debt")),
                    _non_current_liabilities(x))
                   for x in rows if _as_date(x["report_period"]) <= day
                   and (cik is None or _filer_cik(x) in (None, cik))]
            last = max((d for d, debt, _ in own if d < day and debt is not None),
                       default=None)
            if last is not None:
                # A fall on any later row is a repayment: other liabilities
                # that grow back do not bring the debt back. An amount below
                # zero is a provider error and proves nothing.
                lowest = min(left for d, _, left in own
                             if d > last and left is not None and left >= 0)
                found += [("non_current_missing", was) for d, was, left in own
                          if d == last and None not in (was, left)
                          and was > 0 and left >= 0 and left - lowest < was / 2]
        found = [f for f in found if math.isfinite(f[1])]
        if not found:
            continue
        kind, amount = max(found, key=lambda f: f[1])
        rp = r["report_period"]
        if rp in worst and worst[rp]["disputed_amount"] >= amount:
            continue
        worst[rp] = {
            "report_period": rp, "kind": kind, "disputed_amount": amount,
            "total_debt": total, "current_debt": current,
            "non_current_debt": non_current,
            "non_current_liabilities": room,
            "note": (
                "This row's debt fields contradict each other; "
                "`disputed_amount` is the size of the conflict, in this "
                "row's currency. When that amount matters to a figure built "
                "on the debt (net debt, enterprise value, leverage), take the "
                "debt from the filing, tagged [Filing:], or leave the figure "
                "out."
            ),
        }
    return list(worst.values())


def nonoperating_dominated_quarters(payload: Mapping) -> tuple:
    """(quarters, coverage): quarters with a non-operating result large
    against operating income and revenue. Thresholds: `_NONOP_SHARE_OF_*`."""
    rows = [r for r in _chronological(_dict_rows(payload, "income_statements"))
            if _as_date(r.get("report_period")) is not None]
    mixed = _mixes_currencies(payload)
    from scripts.schemas.quarter_window import row_matches_period
    out: List[Dict] = []
    checked = 0
    for r in rows if not mixed else ():
        nonop = _finite(r.get("nonoperating_income_expense"))
        oi = _finite(r.get("operating_income"))
        rev = _finite(r.get("revenue"))
        if (not row_matches_period(r, "quarterly")
                or None in (nonop, oi, rev) or rev <= 0):
            continue
        checked += 1
        if (abs(nonop) <= _NONOP_SHARE_OF_OPERATING_INCOME * abs(oi)
                or abs(nonop) <= _NONOP_SHARE_OF_REVENUE * rev):
            continue
        out.append({
            "report_period": r["report_period"],
            "nonoperating_income_expense": nonop,
            "operating_income": oi,
            "revenue": rev,
            "note": (
                "This quarter carries a non-operating result large against "
                "its operating income and revenue; net income, EPS, ROE, P/E "
                "and PEG include it. The size is a fact, whether it recurs is "
                "not known from the row: find the item in the filing and "
                "follow scoring-calibration.md §5 before scoring on operating "
                "income."
            ),
        })
    return out, {"rows_checked": checked, "rows_unchecked": len(rows) - checked}


def detect_statement_integrity(
    financial_output: Mapping, *, ticker: str,
) -> Dict:
    """Surface statement-integrity evidence for one ticker's fetched
    financials. Never raises on malformed input; never mutates it.

    `ticker` is accepted for parity with the other detectors' call shape and
    for future message text; the result does not depend on it.
    """
    if not isinstance(financial_output, Mapping):
        financial_output = {}
    bridge_gaps, bridge_coverage = _detect_net_income_bridge_gaps(
        financial_output)
    nonoperating, nonoperating_coverage = nonoperating_dominated_quarters(
        financial_output)
    return {
        # Rows whose `report_period` will not parse, per family. They are
        # excluded from every dated check (signs, snapshot lag, bridge, debt
        # dropout, duplicate labels)
        # (they cannot be ordered), so say how many rather than dropping
        # them silently.
        "undateable_rows": {
            fam: sum(1 for r in _dict_rows(financial_output, fam)
                     if _as_date(r.get("report_period")) is None)
            for fam in ("income_statements", "balance_sheets", "cash_flows")
        },
        "sign_inconsistencies": _detect_sign_inconsistencies(financial_output),
        "sparse_ttm_inputs": _detect_sparse_ttm_inputs(financial_output),
        "snapshot_period_alignment": _detect_snapshot_alignment(
            financial_output),
        "statement_basis_boundaries": _detect_basis_boundaries(
            financial_output),
        "statement_basis_coverage": _basis_coverage(financial_output),
        "net_income_bridge_gaps": bridge_gaps,
        "net_income_bridge_coverage": bridge_coverage,
        "debt_field_dropouts": _detect_debt_field_dropouts(financial_output),
        "debt_contradictions": debt_contradictions(financial_output),
        "nonoperating_dominated_quarters": nonoperating,
        "nonoperating_coverage": nonoperating_coverage,
    }
