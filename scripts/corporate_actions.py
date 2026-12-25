"""Split detection between runs — the verdict.

A stock split (or reverse split) that takes effect between two runs can
leave pre-split share counts in ``portfolio-state.yaml`` and pre-split price
levels in a stored thesis. Both read as plausible numbers: a 3-for-1 split
turns an unsynced holding into a two-thirds "drawdown", and a level written
at ~480 reads as an invalidation at ~174 (SOXX, 2026-11-05).

This module turns ``macro.json["ticker_splits"]`` + the state file + the
stored artifacts into a verdict. It detects and refuses; it never rescales.

* D1 — a held (or order-only) ticker with a split effective on ``D`` is
  reconciled only by ``synced_as_of >= D``: the owner's statement that the
  count, the basis and the working orders were copied from the broker AFTER
  it applied the split. Nothing is inferred from matching arithmetic.
* D2 — a stored thesis is pre-split when a split is effective ON or after the
  day its consumed conditions were authored; an unreadable or >365-day-old
  authoring day is pre-split too.
* D3 — split history missing, ``None`` or malformed is UNKNOWN, never "no
  splits"; the map is required by name for every ticker checked.

Consumers: the ``check`` CLI (``/portfolio`` early stop), ``validate`` and
``portfolio_log`` (hard gates on ``cleared``), ``/monitor`` (evidence).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from scripts.cli_utils import normalize_ticker, write_output

_ET = ZoneInfo("America/New_York")

THESIS_MAX_AGE_DAYS = 365

UNKNOWN_REMEDY = (
    "split history is unknown (the chart failed or its split rows were "
    "unreadable) — re-run the macro fetch and this check; a state sync "
    "cannot clear it, because there is no split date to attest against")
NOT_FETCHED_REMEDY = (
    "is not in macro.json's ticker_splits — the macro fetch did not include "
    "it. Add it to that fetch's --tickers (holdings + watchlist + every "
    "open_orders ticker), then re-run the fetch and this check; a state sync "
    "cannot clear it")


def _et_date_iso(epoch):
    """ET calendar date (ISO) for an epoch-seconds timestamp, else None."""
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return None
    try:
        return (datetime.fromtimestamp(epoch, tz=timezone.utc)
                .astimezone(_ET).date().isoformat())
    except (OverflowError, OSError, ValueError):
        return None


def _parse_split_events(events):
    """Yahoo ``events`` block -> list of split rows, or None when unreadable.

    ``[]`` means the chart was read and reports no split in its window:
    the caller passes ``{}`` for an ABSENT events block, and an absent
    ``splits`` key is the same. ``None`` means unknown: a present-but-null
    block or key, or any malformed row (which poisons the whole list,
    because a partial list would read as "no further splits").
    """
    if not isinstance(events, dict):
        return None
    if "splits" not in events:
        return []
    splits = events["splits"]
    if not isinstance(splits, dict):
        return None
    rows = []
    for row in splits.values():
        if not isinstance(row, dict):
            return None
        num, den = row.get("numerator"), row.get("denominator")
        if (isinstance(num, bool) or isinstance(den, bool)
                or not isinstance(num, (int, float))
                or not isinstance(den, (int, float))
                or not math.isfinite(num) or not math.isfinite(den)
                or num <= 0 or den <= 0):
            return None
        session = _et_date_iso(row.get("date"))
        if session is None:
            return None
        rows.append({"date": session, "numerator": float(num),
                     "denominator": float(den)})
    rows.sort(key=lambda r: r["date"])
    return rows


def _chart_split_record(chart, source: str) -> dict:
    rec = {"rows": None, "covered_from": None, "source": source}
    if not isinstance(chart, dict):
        return rec
    rec["rows"] = _parse_split_events(chart.get("events", {}))
    ts = chart.get("timestamp")
    if isinstance(ts, list) and ts:
        days = [_et_date_iso(t) for t in ts]
        if all(d is not None for d in days):
            rec["covered_from"] = min(days)
    return rec


def build_split_record(raw_daily_chart, raw_weekly_chart=None) -> dict:
    """The split record persisted in ``01_price_data.json["splits"]``.

    ``rows``: ``_parse_split_events`` of the chart's ``events`` block — ``[]``
    when the chart was read and carries no split (Yahoo omits the key then,
    verified live 2026-11-12), ``None`` when the block is unreadable.
    ``covered_from``: ET session of the EARLIEST timestamp — the record is
    complete only from there on. ``min``, not ``[0]``: the source adapter
    accepts reverse-ordered responses and sorts only its own output bars.
    Any unreadable timestamp makes the coverage unknown (``None``).

    The 2-year weekly chart (same ``events=split`` request) is preferred
    when it is readable: a TTM EPS window reaches ~15 months back, beyond
    the daily chart's 6, and a split inside that window must be visible
    (codex R 2026-11-12). The daily chart is the fallback.
    """
    weekly = _chart_split_record(raw_weekly_chart, "yahoo_chart_2y_weekly")
    daily = _chart_split_record(raw_daily_chart, "yahoo_chart_6mo_daily")
    if weekly["rows"] is None or weekly["covered_from"] is None:
        return daily
    if daily["rows"] is None:
        return weekly
    # Both readable: the UNION of their events (codex R 2026-11-12 — taking
    # the weekly record alone dropped a split only the daily chart showed).
    # Two sources naming the same day with different ratios are unknown.
    by_day = {}
    for row in weekly["rows"] + daily["rows"]:
        prior = by_day.get(row["date"])
        if prior is not None and (prior["numerator"], prior["denominator"]) != (
                row["numerator"], row["denominator"]):
            return {"rows": None, "covered_from": weekly["covered_from"],
                    "source": "yahoo_chart_2y_weekly+6mo_daily"}
        by_day[row["date"]] = row
    return {"rows": [by_day[d] for d in sorted(by_day)],
            "covered_from": weekly["covered_from"],
            "source": "yahoo_chart_2y_weekly+6mo_daily"}


def _unknown_remedy(ticker: str, not_fetched: bool) -> str:
    """Re-running the same fetch never converges for a ticker it left out,
    so the two causes of unknown history name different remedies."""
    if not_fetched:
        return f"{ticker} {NOT_FETCHED_REMEDY}"
    return f"{ticker}: {UNKNOWN_REMEDY}"


@dataclass(frozen=True)
class SplitVerdict:
    unreconciled: tuple[dict, ...]
    pre_split_thesis: tuple[dict, ...]
    unknown: tuple[str, ...]
    reconciled: tuple[dict, ...]
    cleared: frozenset[str]
    # Every checked ticker with a split in the window -> its split dates.
    # A CLEARED ticker can still have prior-run price levels (decision-log
    # triggers, orders) written before the split; consumers need the dates.
    split_dates: dict


# ---------------------------------------------------------------- parsing

def _as_date(value: Any) -> Optional[_dt.date]:
    """ISO date (str / date / datetime, the forms YAML hands back) or None."""
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        # The WHOLE string must parse: a prefix cut would read
        # "2026-11-06-typo" as 2026-11-06 and reconcile a split with it.
        # A datetime keeps its own calendar day (etf/stamp.py writes
        # "<as_of>T00:00:00Z"; a trailing Z needs 3.11 fromisoformat).
        text = value.strip()
        try:
            if len(text) == 10:
                return _dt.date.fromisoformat(text)
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            return _dt.datetime.fromisoformat(text).date()
        except ValueError:  # fail-open-ok: None = unreadable date, which every caller treats as unreconciled / pre-split
            return None
    return None


def _pos_num(x: Any) -> bool:
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and math.isfinite(x) and x > 0)


def _split_rows(entry: Any) -> Optional[list[dict]]:
    """Validated split rows sorted by date, or None (unknown)."""
    if not isinstance(entry, list):
        return None
    rows = []
    for row in entry:
        if not isinstance(row, dict):
            return None
        day = _as_date(row.get("date"))
        num, den = row.get("numerator"), row.get("denominator")
        if day is None or not _pos_num(num) or not _pos_num(den):
            return None
        rows.append({"date": day, "ratio": float(num) / float(den),
                     "numerator": float(num), "denominator": float(den)})
    rows.sort(key=lambda r: r["date"])
    return rows


def _ratio(rows: list[dict]) -> float:
    r = 1.0
    for row in rows:
        r *= row["ratio"]
    return r


def _fmt(x: float) -> str:
    return f"{x:,.6g}"


# ------------------------------------------------------------ D1: positions

SHARE_BASIS_UNVERIFIED = "share_count_basis_unverified"
# `reason` of the price file's cap record when fetch took the company's own cap
# because the reported count reaches less than 80% of it.
SHARE_COUNT_BELOW_COMPANY_CAP = "share_count_below_company_cap"
SPLIT_HISTORY_UNKNOWN = "split_history_unknown"
_REFETCH_REMEDY = (
    "python3 -m scripts.fetch -t <TICKER> -o <SCRATCH_DIR> --categories "
    "01_price_data, then copy only <SCRATCH_DIR>/01_price_data.json over "
    "<REPORT_DIR>/data/01_price_data.json (a fetch also rewrites "
    "00_validation.json, so never run it in the analysed directory)")

_BALANCE_SHARE_KEYS = ("outstanding_shares", "shares_outstanding",
                       "common_shares_outstanding")
_INCOME_SHARE_KEYS = ("weighted_average_shares_diluted", "weighted_average_shares")


def latest_share_row(financials) -> Optional[tuple]:
    """``(share_count, report_period)`` of the most current share count, or None.

    Same priority as market-cap reconciliation has always used: the newest
    balance sheet's point-in-time count, else the newest income statement's
    weighted-average count. The DATE of the row the count came from travels
    with it — a split verdict taken against the newest balance-sheet date
    would wave through an older income-statement count (plan review
    2026-11-12, round 1 H2). Statement arrays are newest-first.
    """
    fin = financials if isinstance(financials, dict) else {}
    for rows_key, keys in (("balance_sheets", _BALANCE_SHARE_KEYS),
                           ("income_statements", _INCOME_SHARE_KEYS)):
        rows = fin.get(rows_key) or []
        if not (isinstance(rows, list) and rows and isinstance(rows[0], dict)):
            continue
        for key in keys:
            if _pos_num(rows[0].get(key)):
                return float(rows[0][key]), rows[0].get("report_period")
    return None


def _name_splits(rows) -> str:
    return ", ".join(f"{r['date'].isoformat()} "
                     f"{_fmt(r['numerator'])}:{_fmt(r['denominator'])}"
                     for r in rows)


def splits_after(split_record, day: str) -> str:
    """The known splits dated after `day`, as `2026-07-02 4:1, ...`."""
    rows = _split_rows(split_record.get("rows")) if isinstance(split_record, dict) else None
    since = _as_date(day)
    return _name_splits(r for r in rows or () if since and r["date"] > since)


def share_basis_verdict(split_record, shares_as_of):
    """``(verdict, detail)`` — may a price be multiplied by a share count
    dated ``shares_as_of``?

    ``ok``: the split record is readable, complete from on or before
    ``shares_as_of``, and has no split dated after it.
    ``share_count_basis_unverified``: a split is dated after the share count,
    wherever the history starts: a gap before a known split does not hide it.
    Price history is retroactively split-adjusted; the count may or may not
    be restated (NOW: not, ANET: yes), and nothing here can tell which, so
    the product is refused rather than rescaled (loop-20261111 ISS-081: P/E
    median 5.0 -> 2.5, FCF/share 8.0 -> 16.0, both status ok).
    ``split_history_unknown``: the record or the date is unreadable, or the
    record shows no later split but does not reach back to the share count.
    Unknown is not "no split".
    A split ON the share-count date is treated as reflected in it.
    """
    as_of = _as_date(shares_as_of) if isinstance(shares_as_of, str) else None
    if as_of is None:
        return SPLIT_HISTORY_UNKNOWN, (
            f"the share count's report_period {shares_as_of!r} is not a date, "
            "so no split can be placed before or after it")
    if not isinstance(split_record, dict):
        return SPLIT_HISTORY_UNKNOWN, (
            "01_price_data.json carries no split record (written before "
            f"2026-11-12). Remedy: {_REFETCH_REMEDY}")
    rows = _split_rows(split_record.get("rows"))
    cov = split_record.get("covered_from")
    covered = _as_date(cov) if isinstance(cov, str) else None
    if rows is None or covered is None:
        return SPLIT_HISTORY_UNKNOWN, (
            "the split record is unreadable (rows or covered_from). "
            f"Remedy: {_REFETCH_REMEDY}")
    later = [r for r in rows if r["date"] > as_of]
    if later:
        named = _name_splits(later)
        return SHARE_BASIS_UNVERIFIED, (
            f"split(s) {named} after the share count dated "
            f"{as_of.isoformat()}: price history is split-adjusted, the "
            "reported share count may not be, so price x shares is refused "
            "until a filing dated after the split")
    if covered > as_of:
        return SPLIT_HISTORY_UNKNOWN, (
            f"split history starts {covered.isoformat()}, after the share "
            f"count dated {as_of.isoformat()}: a split in between would be "
            "invisible")
    return "ok", None


def _prior_log_hint(reports_root: Path, ticker: str, split_day: _dt.date,
                    rows: list[dict]) -> tuple[Optional[dict], float]:
    """Arithmetic HINT from the newest decision log dated before the split,
    with the ratio it applied (product of the splits after that log)."""
    logs_dir = reports_root / "portfolio"
    if not logs_dir.is_dir():
        return None, 1.0
    for d in sorted((p for p in logs_dir.iterdir()
                     if p.is_dir() and len(p.name) == 8 and p.name.isdigit()),
                    key=lambda p: p.name, reverse=True):
        try:
            log_day = _dt.datetime.strptime(d.name, "%Y%m%d").date()
        except ValueError:
            continue
        if log_day >= split_day:
            continue
        try:
            doc = json.loads((d / "decisions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        holdings = (doc.get("portfolio_before") or {}).get("holdings") \
            if isinstance(doc, dict) else None
        if not isinstance(holdings, list):
            continue
        for h in holdings:
            if not isinstance(h, dict) or not isinstance(h.get("ticker"), str):
                continue
            try:
                if normalize_ticker(h["ticker"]) != ticker:
                    continue
            except ValueError:
                continue
            shares = h.get("shares")
            if not _pos_num(shares):
                return None, 1.0
            r = _ratio([row for row in rows if row["date"] > log_day])
            basis = h.get("cost_basis")
            return {
                "prior_log_date": log_day.isoformat(),
                "prior_shares": shares,
                "hint_shares": round(shares * r, 6),
                "prior_cost_basis": basis if _pos_num(basis) else None,
                "hint_cost_basis": round(basis / r, 6) if _pos_num(basis) else None,
            }, r
        return None, 1.0   # newest pre-split log does not list the ticker
    return None, 1.0


def _position_entry(ticker, rows, attestations, held, reports_root):
    """None when reconciled-or-no-split; else (kind, payload)."""
    if not rows:
        return None
    split_day = rows[-1]["date"]
    attested = [_as_date(a) for a in attestations]
    if attestations and all(a is not None and a >= split_day for a in attested):
        return ("reconciled", {
            "ticker": ticker, "split_date": split_day.isoformat(),
            "ratio": rows[-1]["ratio"],
            "synced_as_of": min(attested).isoformat()})
    # Splits not yet covered by a valid attestation.
    floor = min((a for a in attested if a is not None), default=None) \
        if attestations and all(a is not None for a in attested) else None
    pending = [r for r in rows if floor is None or r["date"] > floor]
    ratio = _ratio(pending)
    hint, hint_ratio = (_prior_log_hint(reports_root, ticker, split_day, rows)
                        if held else (None, 1.0))
    where = ("the holding" if held
             else "each working order on it (the ticker is not held)")
    msg = (f"{ticker}: split ratio {_fmt(ratio)} effective "
           f"{split_day.isoformat()} — the share count, the per-share "
           f"cost_basis and any working order in portfolio-state.yaml may "
           f"still be pre-split. Copy them from the broker, then set "
           f"`synced_as_of: <date>` (on or after {split_day.isoformat()}) on "
           f"{where} — set it only once the broker shows the adjusted "
           f"position.")
    if hint is not None:
        msg += (f" Hint, not a verdict: the {hint['prior_log_date']} decision "
                f"log had {_fmt(hint['prior_shares'])} shares")
        if hint["prior_cost_basis"] is not None:
            msg += f" at {_fmt(hint['prior_cost_basis'])}"
        msg += f"; x{_fmt(hint_ratio)} gives {_fmt(hint['hint_shares'])} shares"
        if hint["hint_cost_basis"] is not None:
            msg += f" at {_fmt(hint['hint_cost_basis'])}"
        msg += " — any trade since that log changes it."
    return ("unreconciled", {
        "ticker": ticker, "split_date": split_day.isoformat(), "ratio": ratio,
        "failed": "not_attested" if held else "order_not_attested",
        "hint": hint, "message": msg})


# --------------------------------------------------------------- D2: theses

def _thesis_anchors(ticker: str, reports_root: Path) -> list[tuple[str, Any, bool]]:
    """[(artifact_path, raw_anchor, carried_by_refusal)] for each stored thesis."""
    from scripts.delta.constants import SKILL_ETF, SKILL_THESIS
    from scripts.delta.resolver import find_latest_prior
    from scripts.delta.run_meta import RunMeta

    out = []
    d = find_latest_prior(ticker, SKILL_THESIS, reports_root=reports_root,
                          include_today=True)
    if d is not None:
        rm = RunMeta.load_or_none(d / "run_meta.json")
        out.append(((d / "investment_thesis.json").as_posix(),
                     rm.et_trading_day if rm is not None else None, False))
    d = find_latest_prior(ticker, SKILL_ETF, reports_root=reports_root,
                          include_today=True)
    if d is not None:
        # A fund thesis means the ticker is a fund: the fund path consumes
        # only etf_thesis.json, and an investment_thesis.json left from
        # before the forwarding detector can never be refreshed (the stock
        # skill forwards funds), so checking it would block forever.
        out = []
        path = d / "etf_thesis.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if not isinstance(doc, dict):
            out.append((path.as_posix(), None, False))
        elif "refusal_kind" in doc:
            ctx = doc.get("held_exit_context")
            if ctx is not None:
                authored = ctx.get("conditions_authored_at") \
                    if isinstance(ctx, dict) else None
                out.append((path.as_posix(), authored, True))
            # an unheld refusal carries no conditions: nothing consumed
        else:
            out.append((path.as_posix(), doc.get("as_of"), False))
    return out


def _thesis_message(ticker, reason, split_day, anchor_day, not_fetched=False):
    if reason == "unknown_history":
        return (f"{_unknown_remedy(ticker, not_fetched)}; a thesis refresh "
                f"does not touch macro.json.")
    if reason == "unreadable_anchor":
        return (f"{ticker}: the stored thesis has no readable authoring day, "
                f"so it cannot be shown to postdate any split — refresh the "
                f"thesis before an exposure-changing decision.")
    if reason == "anchor_older_than_365d":
        return (f"{ticker}: the stored thesis was authored {anchor_day}, more "
                f"than {THESIS_MAX_AGE_DAYS} days ago — older than the split "
                f"window can vouch for; refresh it before an exposure-changing "
                f"decision.")
    base = (f"{ticker}: split effective {split_day} is on or after the day the "
            f"stored thesis conditions were authored ({anchor_day}) — their "
            f"price levels are pre-split.")
    if reason == "carried_by_refusal":
        return (base + " They are carried by a refusal (held_exit_context), so "
                "a refresh that refuses again cannot clear them. To clear: "
                "renew the approval to obtain a fresh thesis; or exit at the "
                "broker, sync the state, and then either refresh the fund "
                "while unheld or drop it from the watchlist. No order is "
                "proposed on it meanwhile; a watchlist `skip` still logs.")
    return base + (" Refresh the thesis on a session after the split before an "
                   "exposure-changing decision (a thesis authored on the split "
                   "day itself counts as pre-split).")


def _thesis_entry(ticker, rows, reports_root, today):
    """First pre-split finding for this ticker's stored thesis, or None."""
    for artifact, raw, carried in _thesis_anchors(ticker, reports_root):
        anchor = _as_date(raw)
        entry = {"ticker": ticker, "split_date": None, "ratio": None,
                 "artifact": artifact,
                 "anchor_day": anchor.isoformat() if anchor else None}
        # An anchor after today is no more an anchor than an unparseable one:
        # read as post-split it would clear the gate (loop-20261111 ISS-056,
        # sibling of the synced_as_of rule).
        if anchor is None or anchor > today:
            reason = "unreadable_anchor"
        elif (today - anchor).days > THESIS_MAX_AGE_DAYS:
            reason = "anchor_older_than_365d"
        else:
            after = [r for r in rows if r["date"] >= anchor]
            if not after:
                continue
            reason = "carried_by_refusal" if carried else "split_on_or_after_anchor"
            entry["split_date"] = after[-1]["date"].isoformat()
            entry["ratio"] = _ratio(after)
        entry["reason"] = reason
        entry["message"] = _thesis_message(ticker, reason, entry["split_date"],
                                           entry["anchor_day"])
        return entry
    return None


# ------------------------------------------------------------------ verdict

def check_splits(state: dict, macro: dict, *, reports_root: Path,
                 today: Optional[_dt.date] = None) -> SplitVerdict:
    """Verdict over holdings ∪ watchlist ∪ open_orders. See module docstring.

    Raises ValueError when ``macro["ticker_splits"]`` is absent or not a
    mapping, or a ticker fails ``normalize_ticker``.
    """
    if not isinstance(macro, dict) or not isinstance(macro.get("ticker_splits"), dict):
        raise ValueError(
            "macro.json has no `ticker_splits` mapping — it predates split "
            "detection or the fetch failed; re-run the macro fetch")
    if today is None:
        from scripts.delta.calendar import today_et
        today = today_et()
    reports_root = Path(reports_root)

    history: dict[str, Any] = {}
    for k, v in macro["ticker_splits"].items():
        history[normalize_ticker(k)] = v

    state = state if isinstance(state, dict) else {}
    holdings_raw = state.get("holdings") or {}
    holdings = {normalize_ticker(k): v for k, v in holdings_raw.items()} \
        if isinstance(holdings_raw, dict) else {}
    watchlist = [normalize_ticker(t) for t in (state.get("watchlist") or [])
                 if isinstance(t, str)]
    orders_by_ticker: dict[str, list[dict]] = {}
    for o in state.get("open_orders") or []:
        if isinstance(o, dict) and isinstance(o.get("ticker"), str):
            orders_by_ticker.setdefault(normalize_ticker(o["ticker"]), []).append(o)

    positions = list(dict.fromkeys(list(holdings) + list(orders_by_ticker)))
    universe = list(dict.fromkeys(positions + watchlist))
    rows_by = {t: _split_rows(history.get(t)) if t in history else None
               for t in universe}
    unknown = tuple(t for t in universe if rows_by[t] is None)

    unreconciled, reconciled, pre_split = [], [], []
    for t in positions:
        rows = rows_by[t]
        if rows is None:
            unreconciled.append({
                "ticker": t, "split_date": None, "ratio": None,
                "failed": "unknown_history", "hint": None,
                "message": _unknown_remedy(t, t not in history) + "."})
            continue
        held = t in holdings
        if held:
            h = holdings[t]
            attest = [h.get("synced_as_of")] if isinstance(h, dict) else [None]
        else:
            attest = [o.get("synced_as_of") for o in orders_by_ticker[t]]
        # A sync dated after today attests nothing: a typo such as 2099
        # would otherwise reconcile this split and every later one
        # (loop-20261111 ISS-051). It counts as no valid attestation.
        attest = [None if (_as_date(a) or today) > today else a for a in attest]
        found = _position_entry(t, rows, attest, held, reports_root)
        if found is not None:
            (reconciled if found[0] == "reconciled" else unreconciled).append(found[1])

    flagged_positions = {u["ticker"] for u in unreconciled}
    for t in universe:
        rows = rows_by[t]
        if rows is None:
            if t not in flagged_positions:
                pre_split.append({
                    "ticker": t, "split_date": None, "ratio": None,
                    "artifact": None, "anchor_day": None,
                    "reason": "unknown_history",
                    "message": _thesis_message(t, "unknown_history", None, None,
                                               not_fetched=t not in history)})
            continue
        entry = _thesis_entry(t, rows, reports_root, today)
        if entry is not None:
            pre_split.append(entry)

    blocked = flagged_positions | {p["ticker"] for p in pre_split}
    return SplitVerdict(
        unreconciled=tuple(unreconciled),
        pre_split_thesis=tuple(pre_split),
        unknown=unknown,
        reconciled=tuple(reconciled),
        cleared=frozenset(t for t in universe if t not in blocked),
        split_dates={t: [r["date"].isoformat() for r in rows_by[t]]
                     for t in universe if rows_by[t]},
    )


EXPOSURE_ACTIONS = frozenset({"buy", "add", "reduce", "exit"})


def not_cleared_message(v: SplitVerdict, raw_ticker: Any) -> Optional[str]:
    """Why an order / exposure change on ``raw_ticker`` must not pass, or
    None when the check cleared it. An ALLOW-list: a ticker the check never
    looked at is refused too, because nothing proved it is on today's basis.
    Shared by ``validate`` and ``portfolio_log`` so the two cannot drift."""
    try:
        t = normalize_ticker(raw_ticker)
    except ValueError:
        return f"{raw_ticker!r} is not a valid ticker; the split check cannot clear it."
    if t in v.cleared:
        return None
    for u in v.unreconciled:
        if u["ticker"] == t:
            return u["message"]
    for p in v.pre_split_thesis:
        if p["ticker"] == t:
            return p["message"]
    return (f"{t}: not covered by the split check — add it to the watchlist, "
            f"then re-run the macro fetch and the check.")


def to_json(v: SplitVerdict) -> dict:
    return {
        "unreconciled": [dict(u) for u in v.unreconciled],
        "pre_split_thesis": [dict(p) for p in v.pre_split_thesis],
        "unknown": list(v.unknown),
        "reconciled": [dict(r) for r in v.reconciled],
        "cleared": sorted(v.cleared),
        "split_dates": {t: list(d) for t, d in sorted(v.split_dates.items())},
    }


# ---------------------------------------------------------------------- CLI

def _cmd_check(args) -> int:
    import yaml
    try:
        state = yaml.safe_load(Path(args.state).read_text(encoding="utf-8"))
        macro = json.loads(Path(args.macro).read_text(encoding="utf-8"))
        verdict = check_splits(state, macro, reports_root=Path(args.reports_root))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"[split-check] FATAL: {exc}", file=sys.stderr)
        return 2
    out = Path(args.output)
    write_output(to_json(verdict), out)
    for u in verdict.unreconciled:
        print(f"[split-check] UNRECONCILED {u['message']}", file=sys.stderr)
    for p in verdict.pre_split_thesis:
        print(f"[split-check] PRE-SPLIT THESIS ({p['reason']}) {p['message']}",
              file=sys.stderr)
    print(out.as_posix())
    return 1 if verdict.unreconciled else 0


TTM_EPS_UNAVAILABLE = "ttm_eps_unavailable"


def share_count_verdict(price_doc, shares_as_of):
    """``share_basis_verdict`` for a price file, plus the second reason its
    share count may not be used: it is not the whole company.

    COHR 20260807: 155.5M shares x 379 = 59.0bn beside a company cap of 74.2bn;
    six days later the provider served 195.6M for the same date. `scripts.fetch`
    measures that gap and records it; this reads the record. A split is named
    first: the next filing cures it.
    """
    doc = price_doc if isinstance(price_doc, dict) else {}
    verdict, detail = share_basis_verdict(doc.get("splits"), shares_as_of)
    if verdict != "ok":
        return verdict, detail
    snapshot = doc.get("snapshot")
    record = (snapshot.get("market_cap_reconciliation")
              if isinstance(snapshot, dict) else None)
    if not (isinstance(record, dict)
            and record.get("reason") == SHARE_COUNT_BELOW_COMPANY_CAP):
        return verdict, detail
    refused = record.get("refused")
    detail = refused.get("detail") if isinstance(refused, dict) else None
    return SHARE_BASIS_UNVERIFIED, (
        (detail if isinstance(detail, str) else None)
        or "price x the reported share count is far below the company's own cap")


def share_basis_report(price_doc, financials, *, ticker: str,
                       report_dir: Optional[str] = None) -> dict:
    """The ``share_basis.json`` the valuation agent reads before any hand
    ``price x shares`` or ``price / TTM EPS`` (plan 2026-11-12, ISS-081).

    The producers can stop earlier for another reason (fewer than 4 aligned
    quarters), and then their failure codes do not say whether the share
    basis is safe — so the hand calculation gets its own answer, for the rows
    a hand calculation reads.

    ``verdict`` gates market cap / P/S / P/B / EV/EBITDA: the share count
    from ``latest_share_row``, by ``share_count_verdict``. ``pe_verdict`` gates
    P/E: the newest quarterly income row against the split record (a balance
    sheet already past a split does not certify pre-split EPS), plus a TTM
    EPS that ``normalize._compute_ttm_eps`` can form — it already refuses a
    gapped window and one that mixes share bases. A gapped TTM refuses only
    P/E (the common fiscal-Q4 gap must not take the cap multiples with it).
    ``status`` is ``ok`` only when both are.
    """
    from scripts.normalize import (_compute_ttm_eps, _filter_quarterly_stmts,
                                   _mixes_share_basis)
    record = price_doc.get("splits") if isinstance(price_doc, dict) else None
    fin = financials if isinstance(financials, dict) else {}
    row = latest_share_row(fin)
    shares_as_of = row[1] if row else None
    verdict, detail = share_count_verdict(price_doc, shares_as_of)
    income = fin.get("income_statements")
    quarters = [q for q in (_filter_quarterly_stmts(income)
                            if isinstance(income, list) else [])
                if _as_date(q.get("report_period")) is not None]
    eps_as_of = quarters[0].get("report_period") if quarters else None
    pe_verdict, pe_detail = share_basis_verdict(record, eps_as_of)
    window = quarters[:4]
    ttm = _compute_ttm_eps(quarters)
    if pe_verdict == "ok":
        # The split record must reach the OLDEST quarter of the TTM window
        # (~15 months back): a split inside the window can leave the four
        # per-share figures on two bases (codex R 2026-11-12).
        oldest = window[-1].get("report_period") if window else eps_as_of
        old_verdict, old_detail = share_basis_verdict(record, oldest)
        if old_verdict == SPLIT_HISTORY_UNKNOWN:
            pe_verdict, pe_detail = old_verdict, (
                f"the TTM EPS window starts {oldest}: {old_detail}")
        elif old_verdict == SHARE_BASIS_UNVERIFIED:
            # A split inside the window. No share-count heuristic can PROVE
            # the four per-share figures share one basis: a 1.25:1 split with
            # a 10% buyback leaves weighted shares under the detectable step,
            # and EPS 1, 1.25, 1.25, 1.25 summed to 4.75 against a single-basis
            # 4 (codex V 2026-11-12). Refuse until every TTM quarter postdates
            # the split.
            pe_verdict, pe_detail = SHARE_BASIS_UNVERIFIED, (
                f"the TTM EPS window ({oldest} .. {eps_as_of}) spans a split; "
                f"{old_detail}. Per-share figures across a split cannot be "
                "proven to share one basis")
        elif ttm is None and _mixes_share_basis(window):
            # Split-free window (the record proves it): a weighted-share step
            # is an issuance or buyback, not a basis change, so the heuristic
            # that refused the sum does not apply. Re-run the same TTM check
            # without the share counts it would compare.
            ttm = _compute_ttm_eps([
                {k: v for k, v in q.items()
                 if k not in ("weighted_average_shares",
                              "weighted_average_shares_diluted")}
                for q in quarters])
    if pe_verdict == "ok" and ttm is None:
        pe_verdict, pe_detail = TTM_EPS_UNAVAILABLE, (
            "no TTM EPS from 4 consecutive quarters with EPS (a gapped window "
            "or a missing EPS value)")

    def _fill(text):
        if not text:
            return text
        text = text.replace("<TICKER>", ticker)
        return text.replace("<REPORT_DIR>", report_dir) if report_dir else text

    return {
        "status": "ok" if verdict == "ok" and pe_verdict == "ok" else "error",
        "verdict": verdict, "detail": _fill(detail), "shares_as_of": shares_as_of,
        "pe_verdict": pe_verdict, "pe_detail": _fill(pe_detail), "eps_as_of": eps_as_of,
    }


def _cmd_share_basis(args) -> int:
    def _load(path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None              # unreadable -> unknown, never a pass

    price_path = Path(args.price_json)
    report_dir = (price_path.parent.parent.as_posix()
                  if price_path.parent.name == "data" else None)
    report = share_basis_report(_load(args.price_json), _load(args.financial_json),
                                ticker=args.ticker, report_dir=report_dir)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    for key in ("detail", "pe_detail"):
        if report[key]:
            print(f"[share-basis] {key}: {report[key]}", file=sys.stderr)
    print(out.as_posix())
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m scripts.corporate_actions")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="split verdict over the state file")
    c.add_argument("--state", required=True)
    c.add_argument("--macro", required=True)
    c.add_argument("--reports-root", default="reports")
    c.add_argument("--output", required=True)
    sb = sub.add_parser("share-basis",
                        help="may the valuation agent multiply price by shares / EPS")
    sb.add_argument("--ticker", required=True)
    sb.add_argument("--price-json", required=True)
    sb.add_argument("--financial-json", required=True)
    sb.add_argument("--output", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "share-basis":
        return _cmd_share_basis(args)
    return _cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
