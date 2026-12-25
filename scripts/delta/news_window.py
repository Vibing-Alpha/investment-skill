"""Build the news window a rerun's `no_op` / `reuse` verdict rests on.

Usage: python3 -m scripts.delta.news_window --ticker T --report-dir D --leg bq --prior-dir P
       python3 -m scripts.delta.news_window --ticker T --report-dir D --leg thesis --since YYYY-MM-DD

`03_company_news.json` holds the 10 newest articles, which for a covered name
is one afternoon. Classifying it alone reported "no material news" over
windows nobody had read (feedback 2026-12-19: 4 of 9 reruns, among them PANW
with an acquisition and an officer departure). This module gathers everything
dated on or after `since_date` and states whether that is all of it.
`covered` is computed here and never reported by the classifier.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import re
import sys
import textwrap
import time
from pathlib import Path

from scripts.delta.materiality import (
    WINDOW_FILES,
    article_date_usable,
    load_classifier,
    prepare_classifier_input,
)
from scripts.delta.run_meta import RunMeta
from scripts.sources.common import FINNHUB_POLICY
from scripts.sources.financial_datasets import finnhub_articles, finnhub_rows
from scripts.sources.sec_edgar import list_filings_since

# A gap costs a rerun; a shell that hits its time limit (120 s by default)
# stops the skill. A healthy 14 days took 3 s and 7 calls (MU, 2026-12-24).
_FINNHUB_POLICY = dataclasses.replace(FINNHUB_POLICY, max_retries=2, retry_after_cap_s=10.0)
_FINNHUB_SECONDS = 20
# Finnhub silently keeps the newest ~250 rows of a range (measured 2026-12-23:
# 247 returned of 879). At this many raw rows, assume it cut.
_TRUNCATION_ROWS = 200
# A cut day can still start in hour 0. Measured the same day: cut answers held
# 246 to 249 rows, complete days up to 234.
_DAY_CAP_ROWS = 240
# At 14 days the BQ tier is `partial` whatever the news says, and the events
# ceiling is 7, so a longer look-back would decide nothing.
_MAX_DAYS = 14
# Above this many news rows the bodies are shortened; above the second, filings
# included, the window is not worth reading (NVDA: 2,321 titles in 12 days,
# ~110k tokens). Capping it costs a `partial` on a name that has material news
# in any such window.
_BODY_LIMIT = 200
_SHORT_BODY = 200           # characters
_PART = 1500                # some hosts' readers cut a line at 2,000 characters
_FILE_ROWS = 10             # what a fetch puts in the 03 file at most
_MAX_ARTICLES = 400


def today_utc() -> datetime.date:
    return datetime.datetime.now(datetime.timezone.utc).date()


def _finnhub(ticker: str, start: datetime.date, end: datetime.date) -> tuple[list, list[str]]:
    """Raw rows for the range, newest first, and the reasons it is incomplete.
    The rows of a split range stay, for a part that fails or loses some."""
    out, gaps, ranges = [], [], [(start, end, [])]
    began = time.monotonic()
    while ranges:
        lo, hi, wider = ranges.pop()    # per range split to get here, the days of its rows
        if time.monotonic() - began > _FINNHUB_SECONDS:
            gaps.append(f"Finnhub {start}..{hi}: not asked for, the feed was too slow")
            break
        rows, status = finnhub_rows(ticker, lo, hi, _FINNHUB_POLICY)
        if status != "ok":
            gaps.append(f"Finnhub {lo}..{hi}: {status}")
            if status == "no_api_key":
                break
            continue
        if len(rows) >= _TRUNCATION_ROWS and lo < hi:
            out += rows
            mid = lo + (hi - lo) // 2
            days = [(a["published_at"] or "")[:10] for a in finnhub_articles(rows)]
            wider = [*wider, days]
            ranges += [(lo, mid, wider), (mid + datetime.timedelta(days=1), hi, wider)]
            continue
        # A busy name is not silent for half of its range: a provider fault.
        # Today alone can be empty, just after 00:00 UTC.
        known = [sum(str(lo) <= day <= str(hi) for day in days) for days in wider]
        if len(rows) < max(known, default=0):
            gaps.append(f"Finnhub {lo}..{hi}: fewer rows than a wider range showed")
        elif not rows and wider and lo != end:
            gaps.append(f"Finnhub {lo}..{hi}: no rows in a part of a busy range")
        # One day cannot be split. The provider drops the OLDEST rows, so a
        # day below the cap that still starts at midnight was not cut.
        first = min((a["published_at"] for a in finnhub_articles(rows) if a["published_at"]),
                    default="")
        if len(rows) >= _DAY_CAP_ROWS or (
                len(rows) >= _TRUNCATION_ROWS and first[:13] != f"{lo}T00"):
            gaps.append(f"Finnhub {lo}: {len(rows)} rows, the start of the day may be missing")
        out += rows
        if ranges and len(_merge(finnhub_articles(out))) > _MAX_ARTICLES:
            gaps.append(f"more than {_MAX_ARTICLES} articles; those before {lo} were not fetched")
            break
    return out, gaps


def _news_file(report_dir: Path) -> tuple[list, bool, str | None]:
    """(articles, is a complete primary-source answer, fetch timestamp)."""
    def load(name):
        try:
            doc = json.loads((report_dir / "data" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    news = load("03_company_news.json").get("news")
    news = news if isinstance(news, dict) else {}
    validation = load("00_validation.json")
    category = validation.get("categories")
    category = category.get("news") if isinstance(category, dict) else None
    category = category if isinstance(category, dict) else {}
    raw = news.get("articles")
    raw = raw if isinstance(raw, list) else []
    articles = [a for a in raw if isinstance(a, dict)]
    intact = (category.get("status") == "PASSED"
              and news.get("source") != "finnhub_fallback"   # that feed stops at 7 days
              and len(articles) == len(raw)
              and all(article_date_usable(a.get("published_at"))
                      and str(a.get("title") or "").strip() for a in articles))
    return articles, intact, validation.get("validated_at")


def _merge(articles: list[dict]) -> list[dict]:
    """One row per outlet, day and title. Different outlets stay: they
    corroborate. Different days stay: "Why X Stock Is Falling Today" recurs."""
    seen: dict[tuple, dict] = {}
    for a in articles:
        key = (" ".join(re.findall(r"\w+", str(a.get("title")).lower())),
               str(a.get("source")), str(a.get("published_at"))[:10])
        if key not in seen or (a.get("summary") and not seen[key].get("summary")):
            seen[key] = a
    return list(seen.values())


def _short(body: str) -> str:
    return body if len(body) <= _SHORT_BODY else body[:_SHORT_BODY] + " [cut]"


def build(ticker: str, report_dir: Path, since: str, session_date: str, leg: str,
          unread: str | None = None) -> dict:
    """Write the leg's window file and return its document. `unread` is a gap
    the caller knows of before the window starts."""
    today = today_utc()
    start = datetime.date.fromisoformat(since)
    gaps = [unread] if unread else []
    if (today - start).days > _MAX_DAYS:
        start = today - datetime.timedelta(days=_MAX_DAYS)
        gaps.append(f"the prior run is more than {_MAX_DAYS} days back; "
                    f"news before {start} was not read")

    file_articles, file_intact, fetched_at = _news_file(report_dir)
    rows, news_gaps = _finnhub(ticker, start, today)
    live = finnhub_articles(rows)
    if not rows and not news_gaps:
        news_gaps = ["Finnhub returned no rows, which a wrong symbol also does"]
    if len(live) < len(rows):
        news_gaps.append("Finnhub: a row without a usable title")
    if any(not a["published_at"] for a in live):
        news_gaps.append("Finnhub: a row without a usable date")
    # A full 03 file is the newest articles of another feed. When even its
    # oldest is newer than all of Finnhub's, neither read the days between.
    newest = max((a["published_at"][:10] for a in live if a["published_at"]), default=None)
    dated = [a["published_at"][:10] for a in file_articles
             if article_date_usable(a.get("published_at")) and str(a.get("title") or "").strip()]
    if newest and len(dated) >= _FILE_ROWS and newest < min(dated):
        news_gaps.append(f"Finnhub ends at {newest}, before all {len(dated)} articles of the "
                         "primary feed")
    if not news_gaps:
        fetched_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    # The 03 file can stand in for a Finnhub that gave nothing, never for days
    # an answer shows are missing. Only the bq leg: it runs right after the
    # fetch of that file, which on the thesis leg can end days earlier.
    elif not (not rows and leg == "bq" and file_intact and file_articles
              and min(a["published_at"][:10] for a in file_articles) < since):
        gaps += [g + "; set FINNHUB_API_KEY to read a whole window"
                 if g.endswith("no_api_key") else g for g in news_gaps]

    unusable = sum(1 for a in file_articles if not article_date_usable(a.get("published_at"))
                   or a["published_at"][:10] >= since and not str(a.get("title") or "").strip())
    if unusable:
        gaps.append(f"03_company_news: {unusable} article(s) without a usable title or date")

    filed = list_filings_since(ticker, start.isoformat())
    filings = (filed.data or {}).get("filings") or []
    if not filed.ok:
        gaps.append(f"SEC filings: {filed.error.detail if filed.error else filed.status}")
    gaps += [f"SEC filing not readable: {f['title']} ({f['published_at']})"
             for f in filings if not f["summary"]]

    # Merge inside the window only, or an older row can displace one in it.
    # Filings carry an accession number and are never merged: four 6-Ks can
    # share one title.
    window = prepare_classifier_input(live + file_articles, since, session_date, fetched_at)
    news = sorted(_merge(window["articles"]), key=lambda a: a["published_at"], reverse=True)
    total = len(filings) + len(news)
    if total > _MAX_ARTICLES:
        gaps.append(f"{total} articles; only the filings and the newest news "
                    f"up to {_MAX_ARTICLES} are kept")
        news = news[:max(_MAX_ARTICLES - len(filings), 0)]
    if len(news) > _BODY_LIMIT:
        news = [{**{k: a.get(k) for k in ("title", "source", "published_at")},
                 "summary": _short(str(a.get("summary") or ""))} for a in news]
    articles = [{**f, "summary": textwrap.wrap(f["summary"], _PART)} for f in filings] + news
    # No article count, here or on stdout: a copied one proves no reading. `n` is
    # the row's own number, so the last one read is an exact count of them.
    articles = [{"n": n, **a} for n, a in enumerate(articles, 1)]
    doc = {"ticker": ticker, **window, "covered": not gaps, "gaps": gaps,
           "articles": articles}
    # "replace": a provider can cut an emoji in half, and UTF-8 has no form for that.
    (report_dir / WINDOW_FILES[leg]).write_text(
        json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8", errors="replace")
    return doc


def _unread_before(meta: RunMeta, prior_dir: Path) -> str | None:
    """What a `no_op` skipped is older than the window that starts at its date,
    so its directory must hold a classifier output that read all of a covered
    window and found nothing material. A covered window alone proves no reading.
    Only a `no_op` rests on the window: the agents of a `partial` search for
    news themselves, so its unread days are not carried forward."""
    if meta.bq is None or meta.bq.tier != "no_op":
        return None
    try:
        if load_classifier(prior_dir / ".classifier_output.json").material_count == 0:
            return None
    except ValueError:
        pass
    return f"the no_op of {prior_dir.name} did not read all news before it"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--report-dir", required=True, type=Path)
    ap.add_argument("--leg", required=True, choices=sorted(WINDOW_FILES))
    since = ap.add_mutually_exclusive_group(required=True)
    since.add_argument("--since", help="ISO day the window starts on, inclusive")
    since.add_argument("--prior-dir", type=Path,
                       help="prior run directory; its et_trading_day starts the window")
    args = ap.parse_args(argv)
    try:
        unread, since_date = None, args.since
        if args.prior_dir:
            meta = RunMeta.load(args.prior_dir / "run_meta.json")
            since_date, unread = meta.et_trading_day, _unread_before(meta, args.prior_dir)
        datetime.date.fromisoformat(since_date)
        session = datetime.datetime.strptime(args.report_dir.name, "%Y%m%d").date().isoformat()
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"FATAL: cannot resolve the news window: {e}", file=sys.stderr)
        return 1
    doc = build(args.ticker, args.report_dir, since_date, session, args.leg, unread)
    print(f"NEWS_WINDOW={(args.report_dir / WINDOW_FILES[args.leg]).as_posix()} "
          f"since={since_date} "
          f"covered={str(doc['covered']).lower()}")
    for gap in doc["gaps"]:
        print(f"[WARN] news window not covered, so this run re-analyses: {gap}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
