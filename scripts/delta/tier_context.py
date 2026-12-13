"""Write the score-business synthesis agent's ``.tier_context.yaml``.

Usage: python3 -m scripts.delta.tier_context REPORT_DIR TIER PRIOR_DIR TICKER

Written by a YAML serializer, never a shell heredoc: the classifier's
headlines are external news text, and an unquoted heredoc runs any $(...)
in them. ``bq_score_overall`` is the score assemble will store, by
assemble's own code (weights from strategy.yaml, half-up rounding, the same
dimension exclusions), so the band never rests on the agent's arithmetic.
"""

from __future__ import annotations

import json
import os
import sys

import yaml

from scripts.assemble import DIMENSIONS, _load_strategy_weights, build_scores
from scripts.delta.calendar import today_et
from scripts.delta.materiality import validate_classifier_output

_COPIED = {"full": [], "partial": ["fundamental"],
           "no_op": ["fundamental", "forward", "industry"]}


def build(report_dir: str, tier: str, prior_dir: str, ticker: str) -> dict:
    """Return the tier_context mapping; raise SystemExit on a stop condition."""
    if tier not in _COPIED:
        raise SystemExit(f"FATAL: unexpected tier {tier!r}")
    # First run: no classifier ran, so there is nothing to count (0 / []).
    # A rerun whose classifier output is missing, malformed or unhealthy has
    # an UNKNOWN count: null, never 0, which would read as "no news".
    count, headlines = (0, []) if not prior_dir else (None, None)
    try:
        if not prior_dir:
            raise ValueError("first run: no classifier ran")
        path = os.path.join(report_dir, ".classifier_output.json")
        with open(path, encoding="utf-8") as f:
            out = validate_classifier_output(json.load(f))
        if not out.input_healthy:
            raise ValueError("classifier input unhealthy (stale fetch or no articles)")
        count, headlines = out.low_signal_count, out.low_signal_headlines
    except (OSError, ValueError, TypeError) as e:
        if tier == "no_op":
            raise SystemExit(f"FATAL: no_op needs a valid .classifier_output.json: {e}")
    docs = {}
    for d in DIMENSIONS:
        p = os.path.join(report_dir, "scores", f"{d}.json")
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    doc = json.load(f)
            except (OSError, ValueError) as e:
                fix = ("re-run the Step 3 copy from the prior run" if d in _COPIED[tier]
                       else f"re-dispatch the {d} agent (Step 3)")
                raise SystemExit(f"FATAL: scores/{d}.json is unreadable ({e}); {fix}")
            if isinstance(doc, dict):
                docs[d] = doc
    scores = build_scores(docs, _load_strategy_weights(), expected_ticker=ticker)
    if scores["overall"] is None or not all(d in scores for d in DIMENSIONS):
        raise SystemExit(
            "FATAL: no bq_score_overall: bq_analysis needs all 3 valid scores/*.json "
            f"(weighted: {[d for d in DIMENSIONS if d in scores]}); the 'assemble: "
            "WARNING' lines above (printed by the shared scorer, before assemble "
            "runs) say why a dimension was dropped; fix Step 3 first")
    return {
        "tier": tier,
        "today_et": today_et().isoformat(),
        "bq_score_overall": scores["overall"],
        # First run: no prior, so null, never the root path /synthesis.json.
        "prior_synthesis_path": (os.path.abspath(os.path.join(prior_dir, "synthesis.json"))
                                 if prior_dir else None),
        "low_signal_news_count": count,
        "low_signal_headlines": headlines,
        "dimensions_copied": _COPIED[tier],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    report_dir = argv[0]
    ctx = build(*argv)
    with open(os.path.join(report_dir, ".tier_context.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump({"tier_context": ctx}, f, allow_unicode=True, sort_keys=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
