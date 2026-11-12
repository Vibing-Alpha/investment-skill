"""Stamp the orchestrator-owned `meta` block onto investment_thesis.json.

`investment_thesis.json` is 100% LLM-authored (unlike `bq_analysis.json`,
which `scripts/assemble.py` assembles mechanically). The typed loader
`scripts/schemas/investment_thesis.py:_validate_meta` REQUIRES
`meta.{ticker, analysis_date, generated_at}` and the orchestration skill
fails closed (Step 6.4) if they are absent or malformed.

Leaving those required fields to the synthesis agent makes the contract
depend on probabilistic LLM compliance: a fresh /investment-thesis run on
2026-05-24 (LITE) produced an artifact with no `meta` at all and aborted
the run. This stamper makes the three fields DETERMINISTIC — the
orchestrator already owns ticker + run-date context, so it stamps them
authoritatively, mirroring:
  - `assemble.py` mechanically stamping `bq_analysis.json.meta`, and
  - `evaluate-events.md` delegating date-stamping to the orchestrator
    rather than the agent.

Idempotent + non-destructive: any agent-emitted `meta.*` extras
(`current_price`, `current_price_source`, …) are preserved; only the three
loader-required fields are set authoritatively.

Run in SKILL.md Step 6.3, AFTER synthesis writes investment_thesis.json and
BEFORE the Step 6.4 contract validation.

Usage:
    python3 -m scripts.thesis.stamp_thesis_meta \\
        --report-dir reports/AAPL/20260522 \\
        --ticker AAPL \\
        [--analysis-date 2026-05-24]   # default: today_et() = ET calendar run date (matches bq)
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import sys
from pathlib import Path
from typing import Any

from scripts.delta.calendar import today_et


def stamp_meta(
    thesis: dict[str, Any],
    *,
    ticker: str,
    analysis_date: str,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Return `thesis` with a loader-valid `meta` block.

    Sets `meta.{ticker, analysis_date, generated_at}` authoritatively while
    preserving any pre-existing `meta.*` keys the agent emitted (e.g.
    `current_price`, `current_price_source`). `generated_at` is the stamping
    time in UTC ISO-8601 with a `Z` suffix — guaranteed to satisfy the
    loader's timestamp regex regardless of what (if anything) the agent
    produced.
    """
    if now_utc is None:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
    generated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    existing = thesis.get("meta")
    meta: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    meta["ticker"] = ticker
    meta["analysis_date"] = analysis_date
    meta["generated_at"] = generated_at
    # Closing round-26: stamp the EXECUTING pipeline's contract version —
    # run_meta labels the completed chain SYSTEM_VERSION but the artifact
    # itself previously carried no version to cross-check (an artifact
    # produced under a skewed prompt/pipeline was laundered as current).
    # Stamped by CODE, not the prompt, so it attests the pipeline that
    # actually ran; the typed loader fail-closes on a mismatch.
    from scripts.delta.run_meta import SYSTEM_VERSION
    meta["output_version"] = SYSTEM_VERSION
    thesis["meta"] = meta
    return thesis


# Half a cent: the agent may round the snapshot to the cent, never more.
_PRICE_TOLERANCE = 0.005


def _is_price(x: Any) -> bool:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(x) and x > 0
    except OverflowError:  # fail-open-ok: an int too large for a float is not a price -> refused
        return False


def current_price_mismatch(thesis: dict[str, Any], report_dir: Path) -> str | None:
    """Why `meta.current_price` is not the run's snapshot price, or None.

    The ER/CE anchor claims `[API: 01_price_data, snapshot.price]`; nothing
    else checks that claim, so a different price (an after-hours quote, a
    stale close) anchored the thesis while saying it was the snapshot
    (feedback 2026-11-11 #10). Absent → None: the key is optional to the
    loader. Present but uncheckable → a reason (fail-closed)."""
    meta = thesis.get("meta")
    if not isinstance(meta, dict) or "current_price" not in meta:
        return None
    cp = meta["current_price"]
    if not _is_price(cp):
        return f"meta.current_price {cp!r} is not a positive finite price"
    price_path = report_dir / "data" / "01_price_data.json"
    try:
        snap = json.loads(price_path.read_text(encoding="utf-8")).get("snapshot")
        sp = snap.get("price") if isinstance(snap, dict) else None
    except (OSError, ValueError, AttributeError) as e:  # fail-open-ok: returns a refusal reason, never a pass
        return f"cannot read {price_path.as_posix()} to check meta.current_price ({e})"
    if not _is_price(sp):
        return (f"{price_path.as_posix()} has no usable snapshot.price to check "
                f"meta.current_price {cp} against")
    if abs(cp - sp) > _PRICE_TOLERANCE:
        return (f"meta.current_price {cp} is not this run's snapshot.price {sp} "
                f"— ER and CE must be computed on the snapshot price; re-run "
                f"the synthesis step")
    return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report-dir", required=True, help="reports/{T}/{YYYYMMDD}/")
    p.add_argument("--ticker", required=True)
    p.add_argument(
        "--analysis-date",
        default="",
        help="ISO YYYY-MM-DD; defaults to today's ET CALENDAR date via "
        "today_et() (the run date, not the session being analyzed — that "
        "is market_asof_date=last_closed_trading_day in bq_analysis). This "
        "is the SAME source assemble.py stamps onto "
        "bq_analysis.json.meta.analysis_date, so the two artifacts in one "
        "run dir always agree (a UTC default diverged by a day near the "
        "ET/UTC midnight boundary).",
    )
    args = p.parse_args(argv)

    # Fail-closed on a missing/blank ticker rather than stamp an empty
    # meta.ticker that the loader would then reject with a less obvious
    # error. SKILL.md Step 0 already validates the ticker, but this keeps
    # the standalone CLI self-defending (producer-consumer rule #4).
    ticker = args.ticker.strip()
    if not ticker:
        print("FATAL: --ticker must be non-empty", file=sys.stderr)
        return 2

    report_dir = Path(args.report_dir)
    thesis_path = report_dir / "investment_thesis.json"
    if not thesis_path.is_file():
        print(f"FATAL: {thesis_path} not found", file=sys.stderr)
        return 1

    analysis_date = args.analysis_date or today_et().isoformat()

    try:
        thesis = json.loads(thesis_path.read_text(encoding="utf-8"))
        if not isinstance(thesis, dict):
            print(
                f"FATAL: {thesis_path} top-level is "
                f"{type(thesis).__name__}, expected object",
                file=sys.stderr,
            )
            return 1
        reason = current_price_mismatch(thesis, report_dir)
        if reason is not None:
            print(f"FATAL: stamp_thesis_meta: {reason}", file=sys.stderr)
            return 1
        stamp_meta(thesis, ticker=ticker, analysis_date=analysis_date)
        # WebSearch binding marker (Plan B Task 6): stamp iff the sibling
        # events.json is itself binding-marked. The thesis is always
        # freshly LLM-authored, but it quotes catalysts from events.json —
        # which on the REUSE path may be a pre-binding legacy artifact
        # whose [WebSearch: outlet] tags legitimately lack url/access-date.
        # Marking only when the events input is post-binding keeps such
        # runs loadable while making fully-post-binding runs strict at
        # Step 6.4 (load_investment_thesis dispatches on the marker).
        from scripts.schemas import SchemaError
        from scripts.schemas.source_tag import (
            WEBSEARCH_BINDING_MARKER,
            WEBSEARCH_BINDING_VERSION,
            websearch_binding_active,
        )
        events_path = report_dir / "events.json"
        events_marked = False
        if events_path.is_file():
            try:
                events = json.loads(events_path.read_text(encoding="utf-8"))
                events_marked = websearch_binding_active(
                    events, artifact="events")
            except SchemaError as e:
                # ILLEGAL marker (e.g. 2 / "1" / true) — fail-CLOSED, matching
                # websearch_binding_active's own contract. Swallowing it here
                # would write the thesis UNMARKED and make it load
                # legacy-lenient forever (codex post-impl Fix 1).
                print(
                    f"FATAL: stamp_thesis_meta: illegal WebSearch binding "
                    f"marker in {events_path}: {e}",
                    file=sys.stderr,
                )
                return 1
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                # missing/unreadable/unparseable file → lenient.
                # UnicodeDecodeError is listed explicitly: it is a ValueError
                # subclass that read_text(encoding="utf-8") can raise, and the
                # SchemaError fail-closed branch above must NOT absorb it
                # (codex post-impl regression check R1).
                events_marked = False
        if events_marked:
            thesis[WEBSEARCH_BINDING_MARKER] = WEBSEARCH_BINDING_VERSION
        # Atomic write (temp + os.replace) so a crash mid-write can't leave a
        # partial artifact for Step 6.4 to ingest — mirrors reuse_events.py.
        from scripts.cli_utils import write_output as _atomic_write
        _atomic_write(thesis, str(thesis_path))
    except (OSError, json.JSONDecodeError) as e:
        print(
            f"FATAL: stamp_thesis_meta failed: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return 1

    print(f"stamped meta: ticker={ticker} analysis_date={analysis_date}",
          file=sys.stderr)
    print(thesis_path.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
