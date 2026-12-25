"""Fetch peer valuation multiples via yfinance batch query.

Takes a list of peer tickers (from bq_analysis.json → peer_tickers)
and fetches key valuation multiples in a single batch call.

Same data source (yfinance) ensures consistent accounting basis across peers.
"""

import json
import math
import re
import sys
from typing import Dict, Final, List, Optional

from scripts.sources.common import normalize_currency
from scripts.sources.yahoo_finance import _yahoo_ticker
from scripts.sources.yfinance_guard import YfRateLimitError, yfinance_call

# DL3b §3.1: producer USD-uniformity certificate.
#
# Per-line audit suppression [Cx-R10-G9]: the constant name contains the
# "currency" substring that Pattern W AST Form 1 (AnnAssign with currency-
# identifier target + Constant("USD") value) would otherwise flag. This
# is the canonical sanctioned hardcoded-USD location for the producer's
# USD-uniformity contract — Pattern W AST is forward-looking hardening
# AGAINST accidental hardcodes in OTHER producers, not against this one
# declared certificate. The trailing `# fail-open-ok:` annotation is
# the established suppression mechanism (matched by _line_has_allowlist_comment).
# v6/v7's earlier `_MEDIANS_BASE_CCY` naming-workaround was reverted in
# Cycle 2 — naming-as-suppression is an anti-pattern.
_MEDIANS_BASE_CURRENCY: Final[str] = "USD"  # fail-open-ok: dl3b-base-currency-constant


def _has_consensus(info: Dict) -> bool:
    """At least two analysts. Yahoo keeps a stale or lone forward EPS on a
    second share class (2026-12-24: LEN-B 16.2, no analyst count, LEN 5.69 with
    15; HEI-A 4.31 with 1, HEI 8.32 with 20). No count is no consensus."""
    n = info.get("numberOfAnalystOpinions")
    return isinstance(n, int) and not isinstance(n, bool) and n >= 2


def _try_fetch(ticker: str, field_map: Dict, yf) -> tuple:
    """Try fetching multiples for a single ticker. Returns (multiples, info).

    Requires at least 2 valid multiples AND a non-null marketCap to
    count as a successful fetch — prevents false matches on wrong
    exchange suffixes.

    Logs the failure reason to stderr so operators can distinguish
    "ticker not on this exchange" (expected — tries next suffix) from
    "yfinance rate-limited us" (actionable) from "DNS failed" (retry).
    Silent bare-except previously reported both cases identically as
    "no valid multiples returned" at the caller — indistinguishable.
    """
    try:
        # yfinance Ticker() is lazy; HTTP fires on .info property access.
        # Wrap the full chain so rate-limit retry/translation actually applies.
        info = yfinance_call(lambda: yf.Ticker(ticker).info) or {}
        if not info.get("marketCap"):
            return {}, {}
        multiples = {}
        for short_name, yf_field in field_map.items():
            val = info.get(yf_field)
            # Round-18 F1: bool is an int subclass — a provider-drifted
            # `trailingPE: true` passed every numeric gate as 1.0 and
            # minted a fabricated 1x multiple into the peer median.
            if (val is not None and isinstance(val, (int, float))
                    and not isinstance(val, bool)):
                # Upper bound mirrors historical_multiples'
                # _ABSURD_MULTIPLE_CAP (probe-2 review round-7): a
                # near-zero-earnings peer's 15,000x P/E is
                # denominator-fragile noise, not a comparable — and two
                # such peers could mint an 'n=3 qualified' absurd median.
                if math.isfinite(val) and 0 < val <= 10_000:
                    # Probe-2 D1: a POSITIVE provider enterpriseToEbitda can
                    # be negative-EV ÷ negative-EBITDA (cash-rich loss-making
                    # issuers) — superficially "cheap", actually meaningless.
                    # Sign-gate on the provider's own ebitda field: absent or
                    # non-positive → drop the ratio (fail-closed; the other
                    # double-negative candidates are already filtered by the
                    # val > 0 gate since one negative factor makes the ratio
                    # negative).
                    if short_name == "ev_ebitda":
                        ebitda = info.get("ebitda")
                        if (ebitda is None or isinstance(ebitda, bool)
                                or not isinstance(ebitda, (int, float))
                                or not math.isfinite(ebitda) or ebitda <= 0):
                            continue
                    # A value that rounds to 0.00 is no multiple: it would be
                    # stored as 0.0 and divide the dispersion ratio by zero.
                    if round(val, 2) > 0:
                        multiples[short_name] = round(val, 2)
        if _reports_in_another_currency(info):
            for name in _CROSS_CURRENCY_MULTIPLES:
                multiples.pop(name, None)
        if len(multiples) < 2:
            return {}, {}
        if not _has_consensus(info):
            multiples.pop("forward_pe", None)
        return multiples, info
    except YfRateLimitError:
        raise  # not "absent on this exchange" -- the caller must not probe suffixes
    except Exception as exc:
        print(f"[WARN] peers._try_fetch({ticker}) failed: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return {}, {}


# Multiples that divide the quote (or an EV built from it) by statement
# figures. When the statements are in another currency they are off by the
# exchange rate: TM (JPY statements, USD quote) read P/S 0.0042, and SAP (EUR)
# carried an EV of 3.43T on a 241.5B market cap, moving the CRM 2026-10-01
# EV/EBITDA median from 33.3 to 50.5. Same set as the metrics fallback's
# cross-currency skip in scripts/sources/yahoo_finance.py, plus P/B, whose
# book value is a statement figure too (SAP 66, TM 14.8). pe / forward_pe /
# peg stay: yfinance quotes an ADR's EPS per ADR in the quote currency.
_CROSS_CURRENCY_MULTIPLES = ("ps", "pb", "ev_ebitda", "ev_revenue")


def _reports_in_another_currency(info: Dict) -> bool:
    """True when yfinance names a statement currency that is not the quote
    currency, or names one that cannot be recognised. An absent field is no
    evidence either way and leaves the multiples in place (yfinance sends it
    for every listed peer seen; the fixtures predating this rule omit it)."""
    raw = info.get("financialCurrency")
    if raw is None:
        return False
    fin = normalize_currency(raw)
    return fin is None or fin != normalize_currency(info.get("currency"))


def _aggregate(peer_recs: Dict, field_map: Dict) -> tuple:
    """Median, contributor count and spread per multiple over `peer_recs`.

    Returns `(medians, sample_size, dispersion)`. Dispersion is
    `{min, max, max_to_min_ratio}`; the ratio is None for a single
    observation — a spread over one peer is not a spread, and a 1.0 there
    would read as a perfectly tight cohort.

    Named failure mode for the dispersion block: SPCX 2026-08-11 published
    a `forward_pe` median of 270.72 over a cohort running 23.35 to
    1414.29, and `ps` 9.44 over 2.56 to 243.99. The median alone reads as
    an anchor; the spread says no peer is anywhere near it. NO verdict
    flag accompanies it (a `medians_usable` was proposed and refused):
    usability turns on identity, accounting basis and business
    comparability, none of which this producer can see.

    Only multiples are aggregated. `market_cap` is currency-bearing and is
    deliberately absent from every set here.
    """
    medians: Dict = {}
    sample_size: Dict = {}
    dispersion: Dict = {}
    for field in field_map:
        values = [
            rec["multiples"][field]
            for rec in peer_recs.values()
            if field in rec.get("multiples", {})
        ]
        if not values:
            continue
        ordered = sorted(values)
        n = len(ordered)
        sample_size[field] = n
        if n % 2 == 1:
            medians[field] = ordered[n // 2]
        else:
            medians[field] = round(
                (ordered[n // 2 - 1] + ordered[n // 2]) / 2, 2,
            )
        lo, hi = ordered[0], ordered[-1]
        dispersion[field] = {
            "min": lo,
            "max": hi,
            # _try_fetch admits only values that round to > 0 and <= 10_000,
            # so lo is positive and the ratio is well defined for n >= 2.
            "max_to_min_ratio": round(hi / lo, 2) if n >= 2 else None,
        }
    return medians, sample_size, dispersion


# A peer whose ps / ev_revenue sits this far (either way) from the median of
# the other peers' is listed. See _ps_to_ev_revenue.
_PS_EVR_OUTLIER_FACTOR = 1.5


def _ps_to_ev_revenue(peers: Dict, raw: Dict) -> tuple:
    """Per-peer ps / ev_revenue, and the peers far from the rest of the cohort.

    Over one revenue figure, ps / ev_revenue is market cap / EV: below 1 with
    net debt, above 1 with net cash. A value far from the cohort's is
    EVIDENCE that one of the two multiples is on another basis, or of a
    genuinely large net-cash position; the producer cannot tell which, so it
    lists the peer and excludes nothing (the medians are unchanged).

    Named failure mode: feedback 2026-12-10 TXG. WAT, just after a merger,
    read 16.65 / 9.20 = 1.81 against 0.84-0.97 for the other peers, and its
    values moved medians.ps 4.81 -> 5.93 with nothing said. Over the 61
    stored peer_multiples.json files (238 peer rows with >= 2 other peers)
    a 1.5x factor lists 10 rows: 3 are basis defects (WAT; TSM x2, whose
    statement currency is not its quote currency), 7 are real balance-sheet
    extremes (FCEL x2 net cash; VSAT x3, ON, LUNR net debt). So the list
    says "far from the cohort", never "distorted" -- the consumer adjudicates.
    """
    # `raw` is ps / ev_revenue from the provider's UNROUNDED values, keyed
    # like `peers`, for the peers whose two multiples both passed
    # _try_fetch. The published multiples are rounded to 2 places, and
    # 1.499 / 1.0 read as 1.50 crossed the 1.5x edge.
    exact: Dict = {t: r for t, r in raw.items() if t in peers}
    # The cohort is the identity-verified peers only: a `resolved_as` record
    # may be another company (excluded from every median), so it is
    # reported for audit but sets no one's band, its own included. Judged on
    # unrounded values (only float error is absorbed, below); the published
    # evidence is rounded to 2 places.
    cohort = {t: r for t, r in exact.items() if "resolved_as" not in peers[t]}
    outliers: List = []
    for t, r in cohort.items():
        others = sorted(v for k, v in cohort.items() if k != t)
        if len(others) < 2:
            continue
        n = len(others)
        med = others[n // 2] if n % 2 else (others[n // 2 - 1] + others[n // 2]) / 2
        # One distance for both sides (a ratio and its reciprocal are equally
        # far), rounded to 9 places only to absorb float error: 0.15 / 0.10
        # is 1.4999999999999998, and a peer exactly on the edge flags.
        if med > 0 and r > 0 and round(max(r / med, med / r), 9) \
                >= _PS_EVR_OUTLIER_FACTOR:
            outliers.append({"ticker": t, "ratio": round(r, 2),
                             "others_median": round(med, 2)})
    return {t: round(r, 2) for t, r in exact.items()}, outliers



def _subject_forward_eps(info: Dict) -> Optional[float]:
    """The analysed company's forward EPS from the source of the peers'
    forward P/E, so both sides of the comparison share one consensus. None
    unless it is a finite consensus on a USD quote (the run-day price is USD)."""
    eps = info.get("forwardEps")
    if (isinstance(eps, bool) or not isinstance(eps, (int, float))
            or not math.isfinite(eps) or not _has_consensus(info)
            or normalize_currency(info.get("currency")) != _MEDIANS_BASE_CURRENCY):
        return None
    return eps


def fetch_peer_multiples(tickers: List[str], subject: Optional[str] = None) -> Dict:
    """Fetch valuation multiples for a list of peer tickers.

    Args:
        tickers: List of ticker symbols (e.g., ["NVDA", "INTC", "AVGO"]).
        subject: The analysed company. Only its forward EPS is recorded; it
            enters no peer record and no median.

    Returns: Dict with per-ticker multiples, median, and metadata.
    """
    try:
        import yfinance as yf
    except ImportError:
        return {"error": "yfinance not installed", "peers": {}}

    if subject:
        own = _yahoo_ticker(subject.upper())
        tickers = [t for t in tickers if _yahoo_ticker(t.upper()) != own]
    # Yahoo spells a US share class BRK-B; any other suffix (.L, .T) is an
    # exchange and stays. Tickers with one Yahoo symbol are one peer, under the
    # first form requested: twice in a median it would be two companies.
    requests: Dict = {}
    for t in tickers:
        symbol = _yahoo_ticker(t) if re.search(r"\.[ABC]$", t, re.I) else t
        requests.setdefault(symbol.upper(), (t, symbol))
    tickers = [t for t, _ in requests.values()]
    if not tickers:
        return {"error": "No tickers provided", "peers": {}}

    # Fields to extract from yfinance .info
    field_map = {
        "pe": "trailingPE",
        "forward_pe": "forwardPE",
        "ps": "priceToSalesTrailing12Months",
        "pb": "priceToBook",
        "ev_ebitda": "enterpriseToEbitda",
        "ev_revenue": "enterpriseToRevenue",
        "peg": "pegRatio",
    }

    # Exchange suffixes to try when a bare ticker fails (non-US stocks)
    exchange_suffixes = [".L", ".TO", ".HK", ".T", ".KS", ".AX", ".DE", ".PA"]

    peers = {}
    errors = []

    # Company name -> its ticker, over the subject and the USD peers. Two share
    # classes are one company (GOOGL beside GOOG made two competitors three): the
    # subject stays, else the class with a forward P/E, else the first requested.
    companies: Dict = {}
    subject_forward_eps = None
    if subject:
        try:
            info = yfinance_call(lambda: yf.Ticker(_yahoo_ticker(subject)).info) or {}
            companies[info.get("longName")] = subject
            subject_forward_eps = _subject_forward_eps(info)
            if subject_forward_eps is None:
                errors.append(f"subject {subject}: no usable forward EPS consensus in USD")
        except Exception as exc:
            # Class name only: the text can carry a URL with a session crumb.
            # YfCallError is yfinance_call's wrapper; name what it wraps.
            if not isinstance(exc, YfRateLimitError):
                exc = exc.__cause__ or exc
            errors.append(f"subject {subject}: {type(exc).__name__}")

    raw_ps_evr: Dict = {}
    for ticker, symbol in requests.values():
        resolved_ticker = ticker
        try:
            multiples, info = _try_fetch(symbol, field_map, yf)

            # If bare ticker fails, try common exchange suffixes
            if not multiples and "." not in ticker:
                for suffix in exchange_suffixes:
                    candidate = ticker + suffix
                    multiples, info = _try_fetch(candidate, field_map, yf)
                    if multiples:
                        resolved_ticker = candidate
                        break
        except YfRateLimitError as exc:
            errors.append(f"{ticker}: rate_limited ({exc}); retry later")
            continue

        if multiples:
            name = info.get("longName")
            currency = normalize_currency(info.get("currency"))
            # Only a peer of the USD medians: a home line in JPY must not hide
            # the US listing.
            if name and currency == _MEDIANS_BASE_CURRENCY and resolved_ticker == ticker:
                kept = companies.get(name)
                if (kept in peers and "forward_pe" in multiples
                        and "forward_pe" not in peers[kept]["multiples"]):
                    del peers[kept]
                    raw_ps_evr.pop(kept, None)
                    errors.append(f"{kept}: same company as {ticker}")
                elif kept:
                    errors.append(f"{ticker}: same company as {kept}")
                    continue
                companies[name] = ticker
            if "ps" in multiples and "ev_revenue" in multiples:
                raw_ps_evr[ticker] = (info[field_map["ps"]]
                                      / info[field_map["ev_revenue"]])
            peers[ticker] = {
                "multiples": multiples,
                "market_cap": info.get("marketCap"),
                # HIGH-6 twin (P0-b): record currency faithfully so downstream
                # peer comparison can gate on `currency == "USD"`. DL3a §2
                # invariant 3 — normalize the raw yfinance value (collapses
                # lowercase / padded / unsupported drift to None so the
                # `!= "USD"` gate fails closed correctly).
                "currency": currency,
            }
            if resolved_ticker != ticker:
                peers[ticker]["resolved_as"] = resolved_ticker
        else:
            errors.append(f"{ticker}: no valid multiples returned")

    # DL3b §3.1: median pass restricted to currency == _MEDIANS_BASE_CURRENCY.
    # Non-USD peers remain in `peers` for audit (raw multiples preserved)
    # but are excluded from the median aggregation.
    #
    # Suffix-resolved peers are ALSO excluded from medians: the exchange-
    # suffix retry binds the first foreign listing that shares the symbol
    # with NO identity re-verification (there is no reference name to check
    # against), so a stale/renamed US peer can resolve to an UNRELATED
    # same-symbol foreign issuer. A USD-quoting foreign line (LSE USD
    # duals) would otherwise pass the currency gate and contaminate the
    # peer-band anchor with a different company's multiples. Audit-only.
    def _median_eligible(rec):
        return (rec.get("currency") == _MEDIANS_BASE_CURRENCY
                and "resolved_as" not in rec)

    usd_peers = {t: rec for t, rec in peers.items() if _median_eligible(rec)}
    # medians_excluded_tickers records the peers-dict KEY (requested ticker
    # form, NOT the suffix-resolved form). Order is fetch order via
    # peers.items() iteration. Cx-R1-M7.
    medians_excluded_tickers = [
        t for t, rec in peers.items() if not _median_eligible(rec)
    ]

    # Per-metric contributor count. A median over a single peer is NOT a peer
    # benchmark — e.g. in a pre-profit peer set only the lone profitable name
    # carries a P/E, so medians["pe"] would silently be that one ticker's value
    # presented identically to a robust N=5 median. Recording n lets the
    # consumer discount single-source medians, mirroring the medians_currency /
    # medians_excluded_tickers reliability metadata (DL3b). The producer only
    # reports N honestly; comparability judgment stays with the consumer.
    medians, medians_sample_size, medians_dispersion = _aggregate(
        usd_peers, field_map,
    )

    # Cross-currency RATIO medians (2026-08-28 thesis-layer report). On SNDK
    # the DL3b currency gate dropped all three non-USD peers and left
    # medians_sample_size == 1 for every metric. But every field in
    # field_map is DIMENSIONLESS — a KRW price over KRW earnings carries no
    # currency — so the units argument for excluding them does not hold.
    # Only `market_cap` is currency-bearing, and it is never aggregated
    # here (a cross-currency market-cap median would need FX conversion,
    # and no demonstrated failure asks for one).
    #
    # This is ADDITIVE. `medians` stays USD-only: it is the sanctioned DL3b
    # anchor and .claude/rules/scripts-contracts.md requires an RFC to change it. The two sets are
    # separately named so the consumer chooses explicitly; the valuation
    # prompt says which is which.
    #
    # `resolved_as` peers stay excluded from BOTH. That gate is an IDENTITY
    # argument, not a currency one: the exchange-suffix retry binds the
    # first foreign listing sharing the symbol with no name re-verification,
    # so the record may be a different company entirely.
    identified_peers = {
        t: rec for t, rec in peers.items() if "resolved_as" not in rec
    }
    (cross_currency_ratio_medians,
     cross_currency_ratio_sample_size,
     cross_currency_ratio_dispersion) = _aggregate(identified_peers, field_map)

    ps_to_ev_revenue, ps_to_ev_revenue_outliers = _ps_to_ev_revenue(peers, raw_ps_evr)

    import datetime as _dt

    result = {
        "peers": peers,
        "medians": medians,                                   # NOW: USD-only
        "medians_currency": _MEDIANS_BASE_CURRENCY,           # NEW
        "medians_excluded_tickers": medians_excluded_tickers, # NEW
        "medians_sample_size": medians_sample_size,           # NEW: per-metric n
        "medians_dispersion": medians_dispersion,
        "cross_currency_ratio_medians": cross_currency_ratio_medians,
        "cross_currency_ratio_sample_size": cross_currency_ratio_sample_size,
        "cross_currency_ratio_dispersion": cross_currency_ratio_dispersion,
        "ps_to_ev_revenue": ps_to_ev_revenue,
        "ps_to_ev_revenue_outliers": ps_to_ev_revenue_outliers,
        "tickers_requested": tickers,
        "tickers_succeeded": list(peers.keys()),
        "data_source": "yfinance",
        # Per-FIELD basis (probe 1G): a single global "TTM" string mislabeled
        # forward_pe (forward consensus) and peg (yfinance pegRatio uses a
        # 5-YEAR expected-growth horizon). The horizon must be visible at the
        # consumer so peer-median PEG is never crossed with a 1-year growth
        # rate (that mismatch produced AMD's $368.7 horizon-inflated anchor).
        "basis": {
            "pe": "TTM",
            "ps": "TTM",
            "pb": "MRQ book value",
            "ev_ebitda": "TTM",
            "ev_revenue": "TTM",
            "forward_pe": "FWD (next-FY consensus EPS)",
            "peg": "yfinance pegRatio — 5y expected growth horizon "
                   "(do NOT combine with a 1y growth rate)",
        },
        # As-of provenance (probe 5C): yfinance denominators (book value,
        # growth estimates) can jump far more than market cap across days;
        # without a stamp the jump is indistinguishable from stale reuse.
        "fetched_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    if subject:
        result["subject"] = {"ticker": subject, "forward_eps": subject_forward_eps}
    if errors:
        result["errors"] = errors

    return result


def _main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Fetch peer valuation multiples via yfinance."
    )
    parser.add_argument("--tickers", required=True, nargs="+",
                        help="Space-separated peer ticker symbols")
    parser.add_argument("--subject", default=None,
                        help="The analysed company: record its forward EPS "
                             "beside the peers, outside every median")
    parser.add_argument("--output", default=None,
                        help="Output file path (default: stdout)")
    args = parser.parse_args()

    result = fetch_peer_multiples(args.tickers, args.subject)

    from scripts.cli_utils import write_output
    write_output(result, args.output)
    if args.output:
        succeeded = result.get("tickers_succeeded", [])
        errors = result.get("errors", [])
        print(
            f"peers: {len(succeeded)}/{len(result.get('tickers_requested', args.tickers))} tickers OK"
            f"{f', {len(errors)} errors' if errors else ''}"
            f" → {args.output}",
            file=sys.stderr,
        )


if __name__ == "__main__":
    _main()
