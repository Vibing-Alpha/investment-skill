"""The deterministic half of `/score-business`: one subcommand per point where
the skill hands control to an agent and takes it back.

    begin      validate the ticker, name this run's directory and its prior
    probe      fetch what the tier decision needs; build the classifier's window
    tier       decide full, partial or no_op
    data       fetch or copy the rest of the data; clear the scores to regenerate
    context    tier_context for the synthesis agent; clear its old output
    assemble   the synthesis deliverables; build and validate bq_analysis.json
    record     run_meta and the changelog

`<run>/.run_state.json` keeps the decided tier. The rest of the contract is in
`scripts/skill_step.py`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts import skill_step
from scripts.assemble import _CLEAN_CATEGORY_STATUSES
from scripts.score_business.fetch_gate import fault
from scripts.skill_step import (Stop, ask as _ask, call as _call, clear as _clear,
                                run_dir as _run_dir)

SKILL = "score-business"
_PROBED = ["01_price_data", "02_financial_data", "03_company_news", "04_insider_data",
           "06_analyst_estimates", "07_earnings", "09_macro_rates"]
_PHASE_2 = ["05_filing_summary", "08_institutional"]
_DIMENSIONS = ("fundamental", "forward", "industry")
# Per tier: the dimensions an agent scores in this run. The others are copied.
_SCORED = {"full": _DIMENSIONS, "partial": ("forward", "industry"), "no_op": ()}


def _prior(ticker: str) -> str:
    return skill_step.prior_run(ticker, SKILL)


def _tier(run: Path) -> str:
    tier = skill_step.state(run).get("tier")
    if tier not in _SCORED:
        raise Stop(f"no decided tier in {run.as_posix()}/.run_state.json ({tier!r}). "
                   "Run `tier` first")
    return tier


def _lost(prior: Path, decided: str) -> list[str]:
    """What this tier copies from the prior run and can no longer read there: a
    rerun that stopped halfway clears files of a run that stays completed."""
    names = [f"scores/{d}.json" for d in _DIMENSIONS if d not in _SCORED[decided]]
    if decided == "no_op":
        names += ["synthesis.json", *(f"data/{name}.json" for name in _PHASE_2)]
    lost = []
    for name in names:
        try:
            usable = isinstance(_read(prior / name), dict)
        except (OSError, ValueError):
            usable = False
        if not usable:
            lost.append(name)
    return lost


def _save_tier(run: Path, **tier) -> None:
    """The other keys are those of a same-day /investment-thesis."""
    others = {k: v for k, v in skill_step.state(run).items() if k != "tier"}
    skill_step.save_state(run, {**others, **tier})


def _set_tier(run: Path, tier: str) -> None:
    _save_tier(run, tier=tier)
    print(f"TIER={tier}")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------- subcommands

def begin(ticker: str) -> None:
    print(f"REPORT_DIR={_run_dir(ticker).as_posix()}")
    print(f"PRIOR_DIR={_prior(ticker)}")


def probe(ticker: str) -> None:
    run, prior = _run_dir(ticker), _prior(ticker)
    # An earlier run's tier must not answer for a `tier` that this run skips.
    _save_tier(run)
    if _call("scripts.fetch", "-t", ticker, "-o", f"{run.as_posix()}/data/",
             "--categories", ",".join(_PROBED), "--news-limit", "10",
             "--tier-decided", "probe"):
        raise Stop("the probe fetch failed")
    if not prior:
        _set_tier(run, "full")
        return
    # Cleared, a missed classifier write reads as "no classifier" and the tier
    # decision takes at least partial. Left, an earlier output would drive it.
    _clear(run / ".classifier_output.json", run / ".news_window.json")
    if _call("scripts.delta.news_window", "--ticker", ticker, "--report-dir", run,
             "--leg", "bq", "--prior-dir", prior):
        raise Stop("the news window could not be built")


def tier(ticker: str) -> None:
    run, prior = _run_dir(ticker), _prior(ticker)
    decided = _ask("scripts.delta.probe", "decide-bq-tier", "--report-dir", run,
                   "--prior-dir", prior,
                   "--classifier-output", run / ".classifier_output.json")
    if decided not in _SCORED:
        raise Stop(f"decide-bq-tier returned an unexpected tier: {decided!r}")
    while lost := _lost(Path(prior), decided):
        larger = {"no_op": "partial", "partial": "full"}[decided]
        print(f"NOTE: {larger} instead of {decided}: {prior} has no usable {', '.join(lost)}")
        decided = larger
    _set_tier(run, decided)


def data(ticker: str) -> None:
    from scripts.delta.calendar import today_et
    from scripts.delta.copy_data import copy_data_categories, copy_dimension_scores

    run, prior = _run_dir(ticker), _prior(ticker)
    decided = _tier(run)
    fetch_rc = 0
    if decided == "no_op":
        copy_data_categories(Path(prior) / "data", run / "data",
                             ["05_filing_*", "08_institutional", "adr_profile"])
    else:
        fetch_rc = _phase_2(ticker, run, decided)
    copied = [d for d in _DIMENSIONS if d not in _SCORED[decided]]
    if copied:
        # The date is for a source score that carries none of its own.
        day = Path(prior).name
        copy_dimension_scores(Path(prior) / "scores", run / "scores", copied,
                              source_date=f"{day[:4]}-{day[4:6]}-{day[6:]}")
    if decided == "full" and _call(
            "scripts.indicators", "--price-json", run / "data" / "01_price_data.json",
            "--output", run / "data" / "indicators.json"):
        raise Stop("indicators could not be computed from 01_price_data.json; the thesis and "
                   "/portfolio read them for timing")
    if fetch_rc:
        _judge_fetch(run, fetch_rc)
    if decided != "no_op":
        # Left, an earlier score would pass for that of an agent that did not
        # write. A copied score stays: the copy above kept a fresher one.
        _clear(*(run / "scores" / f"{d}.json" for d in _SCORED[decided]))
    print(f"TODAY_ET={today_et().isoformat()}")


def _phase_2(ticker: str, run: Path, decided: str) -> int:
    """Fetch the categories the probe skipped and merge both validation
    records, before any agent reads them. Returns the fetch's exit code."""
    validation, phase_1 = run / "data" / "00_validation.json", run / ".validation_phase1.json"
    try:
        doc = _read(validation)
        first = doc.get("tier_decided") == "probe" or doc.get("two_phase_merged") is True
    except (OSError, ValueError, AttributeError):       # or not an object
        first = False
    if not first:
        # An earlier `data` was cut off before the merge.
        raise Stop("00_validation.json is not the probe's record, so what the probe lost would "
                   "read as clean: start again from Step 1")
    # An over-write can leave the old file's tail on some mounts. The other two
    # are phase 2's own, and the last one shows that the fetch finished.
    _clear(phase_1, *(run / "data" / f"{name}.json" for name in _PHASE_2))
    before = validation.read_bytes()
    phase_1.write_bytes(before)
    rc = _call("scripts.fetch", "-t", ticker, "-o", f"{run.as_posix()}/data/",
               "--categories", ",".join(_PHASE_2), "--tier-decided", decided)
    if rc and validation.read_bytes() == before:
        raise Stop(f"scripts.fetch exited {rc} and wrote no 00_validation.json")
    if _call("scripts.score_business.validation_merge", "--phase1", phase_1,
             "--phase2", validation):
        raise Stop("the validation merge failed, so phase 1's degradation record would be lost: "
                   "start again from Step 1, which writes it again")
    try:
        phase_1.unlink()
    except OSError:
        pass            # some mounts refuse; `two_phase_merged` is the evidence of the merge
    return rc


def _judge_fetch(run: Path, rc: int) -> None:
    last = run / "data" / f"{_PHASE_2[-1]}.json"
    if not last.exists() or not last.stat().st_size:
        raise Stop(f"scripts.fetch exited {rc} and wrote no {last.name}, its last file: it did "
                   "not finish")
    doc = _read(run / "data" / "00_validation.json")
    why = fault(doc)
    if why:
        raise Stop(f"scripts.fetch exited {rc}: {why}")
    degraded = ", ".join(
        f"{name}: {rec['status']}" for name, rec in doc["categories"].items()
        if rec["status"] not in _CLEAN_CATEGORY_STATUSES)
    print("NOTE: the company has no annual filing on file, so the run goes on without one. "
          f"Tell the user, with every degraded category: {degraded}")


def context(ticker: str) -> None:
    run = _run_dir(ticker)
    decided = _tier(run)
    _clear(run / ".tier_context.yaml")
    if _call("scripts.delta.tier_context", run, decided, _prior(ticker), ticker):
        raise Stop("no tier_context, so synthesis cannot start")
    _clear(run / "synthesis.json", run / "summary.md")


def _binding_marked(path: Path) -> bool:
    try:
        return _read(path).get("_websearch_binding_version") == 1
    except (OSError, ValueError, AttributeError):       # or not an object
        return False


def _provenance(run: Path) -> dict:
    from scripts.delta.calendar import today_et

    out = {}
    for d in _DIMENSIONS:
        doc = _read(run / "scores" / f"{d}.json")
        # A copied score names the day it was fresh, which on a chain of
        # copies is older than the prior directory.
        out[f"dimensions.{d}"] = {
            "source_date": doc.get("_source_date", today_et().isoformat()),
            "reason": doc["_reason"] if "_source_date" in doc else "fresh"}
    return out


def assemble(ticker: str) -> None:
    run, prior = _run_dir(ticker), _prior(ticker)
    decided = _tier(run)
    skill_step.require_deliverables(run, "summary.md", "synthesis.json")
    validation = run / "data" / "00_validation.json"
    doc = _read(validation)
    if decided != "no_op" and doc.get("two_phase_merged") is not True:
        raise Stop("00_validation.json is not merged (no two_phase_merged): start again "
                   "from Step 1")
    doc["tier_decided"] = decided       # a no_op ran no phase 2, so it still says "probe"
    skill_step.write_json(validation, doc)

    ctx = run / ".tier_context.json"
    _clear(ctx)
    ctx.write_text(json.dumps({
        "tier_this_run": decided,
        "component_provenance": _provenance(run),
        # Copied content carries the WebSearch binding only if its source did.
        "prior_websearch_binding_marked": (
            _binding_marked(run / "bq_analysis.json")
            or bool(prior) and _binding_marked(Path(prior) / "bq_analysis.json")),
    }, indent=2), encoding="utf-8")
    rc = _call("scripts.assemble", "--report-dir", run, "--tier-context-json", ctx)
    try:
        ctx.unlink()
    except OSError:
        pass
    if rc:
        raise Stop("scripts.assemble refused this run. A bq_analysis.json in the directory is a "
                   "PRIOR run's. Fix the score or synthesis it names; after a change to a score, "
                   "start again from Step 4 (the stored score sets the band)")


def record(ticker: str, tokens, duration_s) -> None:
    from scripts.cli_utils import count_word_equivalents

    run, prior = _run_dir(ticker), _prior(ticker)
    decided = _tier(run)
    note = skill_step.note_from_stdin()
    agents = [*_SCORED[decided], "synthesis"] if decided != "no_op" else ["synthesis_light"]
    if prior:
        agents.insert(0, "classifier")
    fetched, copied = (_PROBED + _PHASE_2, []) if decided != "no_op" else (
        _PROBED, [*_PHASE_2, "adr_profile"])
    # Not `wc -w`: the default output language has no spaces between words.
    words = count_word_equivalents((run / "summary.md").read_text(encoding="utf-8"))
    if _call("scripts.delta.run_meta", "write", "--run-dir", run, "--ticker", ticker,
             "--skill", SKILL, "--tier", decided, "--agents-run", ",".join(agents),
             "--data-fetched", ",".join(fetched),
             "--data-copied-from-prior", ",".join(copied), "--prior-source", prior,
             "--cost-json", skill_step.write_costs(run, tokens, duration_s),
             *(["--warning", "summary.md exceeded 800 words"] if words > 800 else [])):
        raise Stop("run_meta was not written, so the resolver will not serve this run")
    skill_step.append_changelog(run, prior, ticker, "summary.changelog.md",
                                f"tier: {decided}", note)


# ----------------------------------------------------------------------- CLI

_STEPS = {"begin": begin, "probe": probe, "tier": tier, "data": data, "context": context,
          "assemble": assemble, "record": record}


def main(argv: list[str] | None = None) -> int:
    return skill_step.main("scripts.score_business.step", __doc__, _STEPS,
                           {"record": skill_step.cost_options}, argv)


if __name__ == "__main__":
    sys.exit(main())
