"""The deterministic half of `/investment-thesis`: one subcommand per point
where the skill hands control to an agent and takes it back.

    begin         validate the ticker, name this run's directory and its priors
    probe-fetch   raw data only, when the user declined a full BQ refresh
    news          persist the events anchor; build the classifier's window
    events        decide reuse or rerun, and carry it out
    events-check  stamp and validate the new events.json; put it in place
    inputs        compute the valuation inputs; clear this run's agent outputs
    agents-check  valuation.json and technical.json are present and whole
    thesis-check  the synthesis deliverables; stamp meta and CE; validate
    record        run_meta and the changelog

`<run>/.run_state.json` keeps what a later step cannot re-derive: the events
anchor (reuse rewrites the document it comes from), the reuse decision, and
that the user declined the BQ refresh. `<run>/.new/` holds the output of the
events agent until it has passed its check: a run that stops before that leaves
an earlier analysis of the session whole, unless the agent wrote over it.
The rest of the contract is in `scripts/skill_step.py`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts import skill_step
from scripts.clear_stale import main as clear_stale
from scripts.skill_step import (Stop, ask as _ask, call as _call, clear as _clear,
                                run_dir as _run_dir)

SKILL = "investment-thesis"
_NOT_COMPLETED = ("run_meta.thesis was ASKED to stamp NOT-completed. That command cannot mask "
                  "this failure, so it may itself have failed: read its stderr above.")
_PROBE_CATEGORIES = ("01_price_data,02_financial_data,03_company_news,04_insider_data,"
                     "06_analyst_estimates,07_earnings,08_institutional,09_macro_rates")
# Parseable is not enough: a hollow response parses too. This is a floor, not
# a schema; the synthesis agent reads both files in depth.
_AGENT_FLOOR = {
    "valuation.json": ("method_screen", "multiples", "scenarios", "convergence",
                       "valuation_stance"),
    "technical.json": ("trend", "momentum", "timing_assessment"),
}


def _prior(ticker: str, skill: str = SKILL, include_today: bool = False) -> str:
    return skill_step.prior_run(ticker, skill, include_today)


def _update_state(run: Path, **fields) -> None:
    """Merge: a same-day /score-business keeps its tier in the same file."""
    skill_step.save_state(run, {**skill_step.state(run), **fields})


def _mark_not_completed(run: Path, ticker: str) -> int:
    return _call("scripts.delta.run_meta", "write", "--run-dir", run, "--ticker", ticker,
                 "--skill", SKILL, "--no-completed")


# --------------------------------------------------------------- subcommands

def begin(ticker: str) -> None:
    run = _run_dir(ticker)
    _update_state(run, bq_refresh_declined=False)       # an earlier run's answer
    print(f"REPORT_DIR={run.as_posix()}")
    print(f"PRIOR_THESIS_DIR={_prior(ticker)}")
    print(f"BQ_DIR={_prior(ticker, 'score-business', include_today=True)}")


def probe_fetch(ticker: str) -> None:
    run = _run_dir(ticker)
    if _call("scripts.fetch", "-t", ticker, "-o", f"{run.as_posix()}/data/",
             "--categories", _PROBE_CATEGORIES, "--news-limit", "10",
             "--tier-decided", "probe"):
        raise Stop("the probe-level fetch failed")
    _update_state(run, bq_refresh_declined=True)


def news(ticker: str) -> None:
    run, prior = _run_dir(ticker), _prior(ticker)
    anchor = _ask("scripts.delta.probe", "canonical-events-anchor",
                  "--prior-events", f"{prior}/events.json" if prior else "")
    _update_state(run, canonical_anchor=anchor)
    print(f"CANONICAL_ANCHOR={anchor}")
    _clear(run / ".classifier_output.thesis.json", run / ".news_window.thesis.json")
    if not anchor:
        return
    if _call("scripts.delta.news_window", "--ticker", ticker, "--report-dir", run,
             "--leg", "thesis", "--since", anchor):
        raise Stop("the news window could not be built")


def _events_status(run: Path) -> str:
    return json.loads((run / ".events_reuse.json").read_text(encoding="utf-8"))["status"]


def _refused_earlier(run: Path, prior: str) -> bool:
    """The gates of an earlier run, of this session or the prior one, refused the
    events.json that a reuse would take, and nothing replaced it. This run's gates
    can pass it: the classifier can differ, and a declined refresh is no gate."""
    from scripts.thesis.reuse_events import own_events

    pending = skill_step.state(run).get("events_pending")
    if pending:
        return True
    if pending is False and own_events(run / "events.json")[1]:
        return False        # the reuse keeps this session's checked file
    if not prior:
        return False
    try:
        return bool(skill_step.state(Path(prior)).get("events_pending"))
    except Stop:            # damaged: nobody can tell
        return True


def events(ticker: str) -> None:
    from scripts.delta.probe_inputs import (_unsearched, changed_since_written,
                                            events_written_from)

    run, prior = _run_dir(ticker), _prior(ticker)
    decision = _ask("scripts.delta.probe", "decide-events-reuse", "--report-dir", run,
                    "--prior-thesis-dir", prior,
                    "--classifier-output", run / ".classifier_output.thesis.json")
    from scripts.thesis.reuse_events import REFUSED_PRIOR

    kind, passed, failed, override, anchor = (decision.split("|") + [""] * 5)[:5]
    if kind not in ("reuse", "rerun"):
        raise Stop(f"decide-events-reuse returned an unexpected decision: {decision!r}")
    print(f"DECISION={decision}")
    if skill_step.state(run).get("bq_refresh_declined"):
        kind, override = "rerun", "bq_refresh_declined"
    if kind == "reuse" and _refused_earlier(run, prior):
        kind, failed = "rerun", "prior_refused"
    if kind == "reuse":
        rc = _call("scripts.thesis.reuse_events", "--decision-kind", "reuse",
                   "--report-dir", run, "--prior-thesis-dir", prior,
                   "--canonical-anchor", anchor, "--gates-passed", passed)
        if rc == REFUSED_PRIOR:     # the prior events.json is an aborted partial
            kind, failed = "rerun", "prior_incomplete"
        elif rc:
            raise Stop("the prior events.json could not be carried forward")
        # Not "reused": this session's own file is kept, which no gate has read.
        elif _events_status(run) != "reused":
            own = json.loads((run / "events.json").read_text(encoding="utf-8"))
            estimates, new_quarter = changed_since_written(own, run)
            failed = ",".join(gate for gate, fails in (
                ("estimates", estimates), ("new_quarter", new_quarter),
                ("searched", _unsearched(own))) if fails)
            if failed:
                kind = "rerun"
    _update_state(run, decision_kind=kind, gates_passed=passed, gates_failed=failed,
                  override_reason=override, decision_anchor=anchor,
                  events_pending=kind == "rerun")
    if kind == "rerun":
        # The gates ruled events.json stale. It stays, because a completed
        # thesis rests on it; `inputs` goes no further until it is replaced.
        _clear(_new(run) / "events.json")
        # Before the events agent reads the data, and after the clear: an analysis
        # still staged keeps the note of its own data.
        _update_state(run, events_written_from=events_written_from(run))
        if _call("scripts.thesis.reuse_events", "--decision-kind", "rerun",
                 "--report-dir", run, "--gates-failed", failed,
                 "--override-reason", override):
            raise Stop("the events audit record could not be written")
        print("EVENTS=rerun")
        return
    print("EVENTS=reused" if _events_status(run) == "reused" else "EVENTS=kept")


def _new(run: Path) -> Path:
    path = run / ".new"
    path.mkdir(exist_ok=True)
    return path


def _events_defect(path: Path) -> str | None:
    """Why a freshly written events.json cannot be used, or None."""
    from scripts.delta.run_meta import SYSTEM_VERSION
    from scripts.schemas.source_tag import validate_source_tags
    from scripts.thesis.reuse_events import EVENTS_STRUCTURAL_FLOOR

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"unreadable: {e}"
    if not isinstance(doc, dict):
        return "not a JSON object"
    meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    # A missing catalyst_calendar reads as "no catalysts" for the next 7 days.
    missing = [k for k in EVENTS_STRUCTURAL_FLOOR if k not in doc]
    if missing:
        return f"missing required sections {missing}"
    if meta.get("output_version") != SYSTEM_VERSION:
        return (f"output_version is {meta.get('output_version')!r}; the current contract is "
                f"{SYSTEM_VERSION!r}")
    try:
        validate_source_tags(doc, artifact="events", strict_websearch=True)
    except ValueError as e:
        return f"WebSearch source binding: {e}"
    return None


def _is_unchecked(path: Path) -> bool:
    """Neither the stamp nor a reuse wrote this file, so the events agent did."""
    from scripts.schemas.source_tag import (WEBSEARCH_BINDING_MARKER,
                                            WEBSEARCH_BINDING_VERSION)

    if not path.exists():
        return False
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(doc, dict):
        return True
    meta = doc.get("meta")
    return (doc.get(WEBSEARCH_BINDING_MARKER) != WEBSEARCH_BINDING_VERSION
            and not (isinstance(meta, dict) and "reuse_meta" in meta))


def events_check(ticker: str) -> None:
    run = _run_dir(ticker)
    new = _new(run) / "events.json"
    unstamped = _call("scripts.thesis.stamp_events_meta", "--report-dir", new.parent)
    defect = _events_defect(new)
    # Without the stamp's marker the thesis is held to the older web-source rule too.
    if unstamped and not defect:
        defect = "it could not be stamped (reason above)"
    if not defect:
        doc = json.loads(new.read_text(encoding="utf-8"))
        # What the reuse gates of the next sessions compare their data with.
        doc["meta"]["written_from"] = skill_step.state(run).get("events_written_from")
        skill_step.write_json(run / "events.json", doc)
        _update_state(run, events_pending=False)
        return
    print(f"FATAL: events.json: {defect}", file=sys.stderr)
    # Left in place, it would answer for a second agent that does not write.
    bad, final = [str(new)], run / "events.json"
    if _is_unchecked(final):
        # /portfolio and /monitor would read it under a completed thesis.
        _mark_not_completed(run, ticker)
        print(f"The events agent wrote {final.as_posix()}, not {new.as_posix()}. "
              + _NOT_COMPLETED, file=sys.stderr)
        bad.append(str(final))
    if clear_stale(bad):
        print("The invalid events.json could NOT be cleared: delete it by hand before any "
              "retry today.", file=sys.stderr)
    raise Stop(f"the events agent's output in {new.as_posix()} is not usable")


def inputs(ticker: str) -> None:
    run = _run_dir(ticker)
    if skill_step.state(run).get("events_pending"):
        raise Stop("events.json is the one that the reuse gates refused: run the events agent and "
                   "`events-check` (Step 4) first")
    data = run / "data"
    price, financials = data / "01_price_data.json", data / "02_financial_data.json"
    # Always from the current price file: a refreshed price series beside
    # indicators of an older one gave a wrong RSI and ATR stop.
    if _call("scripts.indicators", "--price-json", price, "--output", data / "indicators.json"):
        raise Stop("indicators could not be computed from 01_price_data.json; an earlier "
                   "indicators.json would survive as current. Re-run the fetch")
    _clear(*(data / f for f in ("historical_multiples.json", "fcf_inputs.json",
                                "peer_multiples.json", "reverse_dcf.json",
                                "share_basis.json")))

    # These two exit 1 after writing `status: error` when the quarters do not
    # line up (DL4). That is data for the valuation agent, not a failure. A
    # crash leaves no file, which the check below catches.
    _call("scripts.historical_multiples", "--ticker", ticker, "--financial-json", financials,
          "--price-json", price, "--output", data / "historical_multiples.json")
    _call("scripts.extract_fcf", "--ticker", ticker, "--financial-json", financials,
          "--price-json", price, "--macro-json", data / "09_macro_rates.json",
          "--output", data / "fcf_inputs.json")
    if _call("scripts.corporate_actions", "share-basis", "--ticker", ticker,
             "--price-json", price, "--financial-json", financials,
             "--output", data / "share_basis.json"):
        raise Stop("share-basis producer crash: no verdict for the hand multiples")
    for name in ("historical_multiples.json", "fcf_inputs.json", "share_basis.json"):
        try:
            doc = json.loads((data / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Stop(f"{name} is missing or unparseable: a producer crash, not a DL4 "
                       f"fail-close ({e})") from e
        if not isinstance(doc, dict) or "status" not in doc:
            raise Stop(f"{name} has no status: a producer crash, not a DL4 fail-close")

    # Not `run`: after a declined refresh the BQ is in an earlier directory.
    bq = _prior(ticker, "score-business", include_today=True)
    if not bq:
        raise Stop(f"no valid bq_analysis.json (run /score-business {ticker} first)")
    print(f"BQ_DIR={bq}")
    _peers(ticker, Path(bq), data)
    _reverse_dcf(data)

    # Before the old thesis is cleared: every later failure then leaves a run
    # the resolver skips. `record` restores completed.
    if _mark_not_completed(run, ticker):
        raise Stop("could not mark the thesis section not-completed; nothing was cleared. "
                   "Fix run_meta.json first")
    _clear(*(run / f for f in ("valuation.json", "technical.json", "investment_thesis.json",
                               "thesis_summary.md", "alpha_scan.json", ".alpha_status.json",
                               "alpha_advocate.json", "alpha_prosecutor.json",
                               "alpha_verdict.json")))


def _peers(ticker: str, bq: Path, data: Path) -> None:
    industry = json.loads((bq / "bq_analysis.json").read_text(encoding="utf-8")).get(
        "dimensions", {}).get("industry", {})
    # The subject in its own peer set moves the median and pads the count.
    peers = [t for t in industry.get("peer_tickers", [])
             if isinstance(t, str) and t.upper() != ticker]
    if peers and _call("scripts.peers", "--tickers", *peers, "--subject", ticker,
                       "--output", data / "peer_multiples.json"):
        # One missing lens: the valuation agent marks it UNAVAILABLE.
        print("WARN: scripts.peers failed; there are no peer multiples", file=sys.stderr)


def _reverse_dcf(data: Path) -> None:
    """A non-error status means FCF per share is in USD (native or converted).
    A non-positive FCF goes through: the producer records why it skips."""
    inp = json.loads((data / "fcf_inputs.json").read_text(encoding="utf-8"))
    fcf, price = inp.get("fcf_per_share"), inp.get("current_price")
    if inp.get("status") == "error" or fcf is None or not price or price < 0:
        return
    quote = json.loads((data / "01_price_data.json").read_text(encoding="utf-8")).get("snapshot")
    currency = quote.get("currency") if isinstance(quote, dict) else None
    if currency != "USD":
        print(f"WARN: the quote is not in USD ({currency!r}), so there is no reverse DCF",
              file=sys.stderr)
        return
    if _call("scripts.reverse_dcf", "--price", price, "--fcf-per-share", fcf,
             "--discount-rate", inp.get("discount_rate", 0.10),
             "--output", data / "reverse_dcf.json"):
        raise Stop("scripts.reverse_dcf failed")


def agents_check(ticker: str) -> None:
    run, bad = _run_dir(ticker), []
    for name, keys in _AGENT_FLOOR.items():
        try:
            doc = json.loads((run / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            bad.append(f"{name} is missing or unparseable ({type(e).__name__})")
            continue
        missing = [k for k in keys if not isinstance(doc, dict) or k not in doc]
        if missing:
            bad.append(f"{name} is missing {missing}")
    if bad:
        raise Stop("; ".join(bad) + ". Re-dispatch that agent")


def thesis_check(ticker: str) -> None:
    from scripts.cli_utils import count_word_equivalents

    run = _run_dir(ticker)
    skill_step.require_deliverables(run, "investment_thesis.json", "thesis_summary.md")
    # Not `wc -w`: the default output language has no spaces between words.
    if count_word_equivalents((run / "thesis_summary.md").read_text(encoding="utf-8")) > 600:
        print("WARN: thesis_summary.md exceeded 600 words", file=sys.stderr)
    if _call("scripts.thesis.stamp_thesis_meta", "--report-dir", run, "--ticker", ticker):
        raise Stop("stamp_thesis_meta failed (reason above): invalid meta, or ER and CE rest "
                   "on a price that is not this run's snapshot price")
    # Pure arithmetic of two fields the agent emits; an agent's own CE drifted.
    if _call("scripts.thesis.compute_thesis_ce", "--report-dir", run):
        raise Stop("compute_thesis_ce failed: there is no capital_efficiency to validate")
    if _call("scripts.schemas.investment_thesis", run / "investment_thesis.json"):
        _mark_not_completed(run, ticker)
        raise Stop("investment_thesis.json failed contract validation (SchemaError above). "
                   + _NOT_COMPLETED)


def _agents_run(run: Path, alpha_scan_agent: bool) -> str:
    """The agents that ran, from recorded state."""
    state = skill_step.state(run)
    agents = ["classifier"] if state["canonical_anchor"] else []
    agents += ["valuation", "technical"]
    if state["decision_kind"] != "reuse":
        agents.append("events")
    agents.append("synthesis")
    if alpha_scan_agent:
        agents.append("alpha_scan")
    status = run / ".alpha_status.json"
    # `inputs` leaves an empty file where the mount refuses the delete.
    if status.is_file() and status.stat().st_size:
        try:
            doc = json.loads(status.read_text(encoding="utf-8"))
            tested = "phase_3" in doc.get("phases_completed", [])
        except (ValueError, AttributeError, TypeError) as e:
            raise Stop(f"{status.as_posix()} cannot be used ({e}). Write it again as Step 6.5 "
                       "says") from e
        if tested:
            agents += ["alpha_advocate", "alpha_prosecutor"]
    return ",".join(agents)


def record(ticker: str, tokens, duration_s, alpha_scan_agent: bool) -> None:
    note = skill_step.note_from_stdin()
    run, prior = _run_dir(ticker), _prior(ticker)
    if _call("scripts.delta.run_meta", "write", "--run-dir", run, "--ticker", ticker,
             "--skill", SKILL, "--agents-run", _agents_run(run, alpha_scan_agent),
             "--events-reuse-json", run / ".events_reuse.json",
             "--cost-json", skill_step.write_costs(run, tokens, duration_s)):
        raise Stop("run_meta was not written, so the resolver will not serve this run")
    skill_step.append_changelog(run, prior, ticker, "thesis_summary.changelog.md",
                                "thesis", note)


# ----------------------------------------------------------------------- CLI

def _record_options(parser) -> None:
    skill_step.cost_options(parser)
    parser.add_argument("--alpha-scan-agent", action="store_true",
                        help="alpha Phase 1 ran as a subagent")


_STEPS = {"begin": begin, "probe-fetch": probe_fetch, "news": news, "events": events,
          "events-check": events_check, "inputs": inputs, "agents-check": agents_check,
          "thesis-check": thesis_check, "record": record}


def main(argv: list[str] | None = None) -> int:
    return skill_step.main("scripts.thesis.step", __doc__, _STEPS,
                           {"record": _record_options}, argv)


if __name__ == "__main__":
    sys.exit(main())
