"""The deterministic half of `/portfolio`: one subcommand per point where the
skill hands control to a judgement and takes it back.

    review     the prior run's log, and the tickers whose newest run is unfinished
    policy     compile strategy.yaml; show the constraints that are armed
    classify   how old each ticker's analysis is, and which tickers are funds
    market     fetch the macro snapshot, stop on evidence it lacks, check splits
    splits     the split check alone, after a thesis refresh
    prepare    identity, manifest, per-ticker evidence, and the two seals
    refresh    `prepare` again, after a new analysis in the middle of a run
    orders     validate the proposed orders (JSON array on stdin)
    blob       store the decisions blob (JSON on stdin); show the citation split
    log        write decisions.json and decisions.md

Every artifact is in `reports/portfolio/<ET day>/`. The rest of the contract is
in `scripts/skill_step.py`. `portfolio-state.yaml` is read here, never written.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import sys
from pathlib import Path

import yaml

from scripts import skill_step
from scripts.skill_step import Stop, call as _call, clear as _clear, clear_stale, write_json as _write

STATE, STRATEGY, POLICY = "portfolio-state.yaml", "strategy.yaml", "strategy.compiled.yaml"
# The three legs the regime classifier reads, required by name: an absent one
# is a missing close, not one index fewer to check.
_INDICES = ("SPY", "QQQ", "^DJI")
_BLOB_KEYS = ("decisions", "orders_proposed", "follow_ups", "candidate_scan",
              "principle_audit_interpretation", "notes")


def _run() -> Path:
    from scripts.delta.calendar import today_et

    run = Path("reports/portfolio") / today_et().strftime("%Y%m%d")
    run.mkdir(parents=True, exist_ok=True)
    return run


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _state() -> tuple[bytes, dict, dict]:
    """(the file's bytes, the parsed file, {ticker: "holding" | "watchlist"})."""
    from scripts.monitor import load_universe

    try:
        raw = Path(STATE).read_bytes()
        doc = yaml.safe_load(raw.decode("utf-8")) or {}
        rows, _cash = load_universe(Path(STATE), doc)
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise Stop(f"{STATE} cannot be used: {e}") from e
    if not rows:
        raise Stop(f"{STATE} has no holding and no watchlist ticker, so there is nothing to "
                   "decide. Add one first")
    return raw, doc, {r["ticker"]: r["source"] for r in rows}


def _aliases(doc: dict) -> str:
    from scripts.monitor import load_vendor_aliases

    try:
        return json.dumps(load_vendor_aliases(Path(STATE), doc))
    except ValueError as e:
        raise Stop(f"symbol_aliases in {STATE} is malformed, and without it the wrong "
                   f"symbol would be fetched: {e}") from e


# -------------------------------------------------------------------- review

def review() -> None:
    if _call("scripts.portfolio_log", "review"):
        raise Stop("the prior decision log could not be reviewed. Follow the remedy above; "
                   "do not use that log as evidence")
    from scripts.delta.calendar import session_et

    # The stock skills write to the session's directory, /etf-thesis to today's.
    # The later day wins: a complete run there supersedes an unfinished older one.
    day = _run().name
    newest = {d.parent.name: d for on in sorted({day, session_et().strftime("%Y%m%d")})
              for d in Path("reports").glob(f"*/{on}")}
    rows = [(ticker, why) for ticker, d in sorted(newest.items())
            if skill_step.TICKER.fullmatch(ticker) for why in _unfinished(d)]
    for ticker, why in rows:
        print(f"NOTE in-flight {ticker}: {why}. This run reads that ticker's EARLIER "
              "evidence; say so in decisions.md")
    print(f"IN_FLIGHT_CHECKED {day} ({len(rows)})")


def _unfinished(run_dir: Path) -> list[str]:
    path = run_dir / "run_meta.json"
    if not path.is_file():
        return ["no run_meta.json yet"]
    try:
        meta = _read(path)
    except (OSError, ValueError) as e:
        return [f"unreadable run_meta.json ({type(e).__name__})"]
    if not isinstance(meta, dict):      # the resolver rejects it too
        return ["unreadable run_meta.json (not an object)"]
    return [f"{s} section not completed" for s in ("bq", "thesis", "etf")
            if isinstance(meta.get(s), dict) and meta[s].get("completed") is not True]


# -------------------------------------------------------------------- policy

def policy() -> None:
    if _call("scripts.compile_strategy", "--strategy", STRATEGY, "--output", POLICY):
        raise Stop(f"{STRATEGY} did not compile. A {POLICY} on disk is a previous run's policy; "
                   "do not use it")
    armed = yaml.safe_load(Path(POLICY).read_text(encoding="utf-8")).get("hard_constraints") or {}
    print("CONSTRAINTS " + (" ".join(f"{k}={v}" for k, v in armed.items())
                            or "none: no numeric floors will be enforced this run"))


# ------------------------------------------------------------------ classify

def classify() -> None:
    from scripts.delta import portfolio_classify

    for ticker in _state()[2]:
        fund = " fund" if _registered_fund(ticker) else ""
        print(f"{ticker} {portfolio_classify.classify(ticker)}{fund}")


def _registered_fund(ticker: str) -> bool:
    """What an earlier identity lookup wrote. No entry reads as a stock: both
    stock skills settle identity first, and forward a fund."""
    try:
        doc = _read(Path("reports") / ticker / "instrument_type.json")
    except (OSError, ValueError):
        return False
    return _dict(doc).get("instrument_type") == "etf"


# ------------------------------------------------------------ market, splits

def market() -> None:
    from scripts.cli_utils import normalize_ticker

    run = _run()
    _raw, doc, universe = _state()
    try:
        ordered = [normalize_ticker(o.get("ticker")) for o in doc.get("open_orders") or []]
    except (AttributeError, ValueError) as e:
        raise Stop(f"open_orders in {STATE} cannot be used: {e}") from e
    # The order-only tickers too: the split check needs the history of each.
    if _call("scripts.macro", "--tickers", *dict.fromkeys([*universe, *ordered]),
             "--vendor-aliases", _aliases(doc), "--output", run / "macro.json"):
        raise Stop("the macro fetch failed")
    if _evidence_gaps(_read(run / "macro.json"),
                      {**dict.fromkeys(ordered, "order"), **universe}):
        raise Stop("the evidence above is missing. Author no decision on this snapshot")
    splits()


def splits() -> None:
    run = _run()
    if _call("scripts.corporate_actions", "check", "--state", STATE,
             "--macro", run / "macro.json", "--output", run / ".split_check.json"):
        raise Stop("the split check refused. Follow the remedy each line above names; "
                   "author no decision before it passes")


def _evidence_gaps(doc: dict, universe: dict) -> int:
    """Print what the snapshot lacks. A NOTE limits a ticker or a gauge; the
    return value counts the STOPs."""
    from scripts.validate import _usable_price

    regime = _dict(doc.get("regime_inputs"))
    anchor = regime.get("anchor_session")
    prices = _dict(doc.get("ticker_prices"))
    statuses = _dict(_dict(doc.get("chart_statuses")).get("ticker_prices"))
    structures = _dict(doc.get("ticker_price_structure"))
    stops = 0

    for ticker, source in universe.items():
        status, block = _dict(statuses.get(ticker)), _dict(structures.get(ticker))
        gaps = []
        if _usable_price(prices.get(ticker)) is None:
            gaps.append(f"has no usable price ({prices.get(ticker)!r})")
        if status.get("anchor_session_covered") is not True:
            gaps.append(f"does not cover the anchor session {anchor}: "
                        + _uncovered_why(status.get("last_bar_session"), anchor))
        for gap in gaps:
            if source == "holding":
                stops += 1
                print(f"STOP holding {ticker} {gap}", file=sys.stderr)
            else:
                print(f"NOTE {ticker} {gap}. It is unknown, not neutral, and can carry no "
                      "`buy` or `add` this run")
        # Coverage is a floor. A null close just before the anchor leaves it
        # true with every average null, and a holed window can still publish a
        # provable `below_prior_high`; hence two triggers.
        if block.get("anchor_session_covered") is True and (
                block.get("closing_high_status") in (None, "unknown")
                or block.get("interior_gap_trimmed") is True):
            missing = ", ".join(map(str, block.get("missing_sessions") or []))
            print(f"NOTE hollow structure {ticker}: closing_high_status is "
                  f"{block.get('closing_high_status')} on {block.get('bars_available')} gap-free "
                  f"bar(s) of {block.get('bars_total')}"
                  + (f", with no daily bar for {missing}" if missing else "")
                  + ". Its moving averages and drawdown are unknown, not neutral, and it can "
                  "carry no breakout-path entry")
        doubts = [words for flag, words in (
            ("stale_meta_quote", "the vendor sent a stale quote, so the last bar's close is used"),
            ("price_conflict_same_ts", "the quote and the bar disagree at the same timestamp, "
                                       "so the price is contested")) if status.get(flag) is True]
        as_of = status.get("price_as_of")
        if not as_of and _usable_price(prices.get(ticker)) is not None:
            doubts.append("it has no date, so its age is unknown")
        elif as_of and anchor and as_of < anchor:
            doubts.append(f"it is older than the anchor session {anchor}")
        if doubts:
            print(f"NOTE quote {ticker} (as of {as_of}): {'; '.join(doubts)}. Tell the user, "
                  "with every limit price set from it")

    indices, vix = _dict(regime.get("indices")), _dict(regime.get("vix"))
    gauges = []
    for index in _INDICES:
        leg = _dict(indices.get(index))
        if leg.get("close") is None:
            stops += 1
            print(f"STOP regime index {index} has no close", file=sys.stderr)
        else:
            gauges += [f"{index}.{k}" for k in ("ma50", "ma200", "high_52w") if leg.get(k) is None]
    gauges += [f"VIX.{k}" for k in ("close", "ma20") if vix.get(k) is None]
    for gauge in gauges:
        print(f"NOTE regime gauge {gauge} is null: unknown, not neutral")
    return stops


def _uncovered_why(last_bar, anchor) -> str:
    if last_bar is None:
        return "it has no usable daily close on or before it"
    if last_bar == anchor:
        return ("its own bars are complete, but the market calendar is unproven (fewer than "
                "three of SPY, QQQ and ^DJI returned bars)")
    return f"its own daily series ends at {last_bar}"


# ------------------------------------------------------------------- prepare

def prepare() -> None:
    run = _run()
    raw, doc, universe = _state()
    # An earlier run of the day may have left these; a step this run skips must
    # not log them as its own.
    _clear(run / ".proposed_orders.json", run / ".validator_output.json",
           run / ".decisions_blob.json")
    identity, manifest = run / ".etf_identity.json", run / ".etf_manifest.json"
    if _call("scripts.etf.detect", "--tickers", ",".join(universe), "--aliases", _aliases(doc),
             "--output", identity, "--root", Path.cwd()):
        raise Stop("the identity lookup wrote no map, so no buy could be validated")
    if _call("scripts.etf.manifest", "build", "--state", STATE, "--identity", identity,
             "--output", manifest, "--reports-root", "reports"):
        raise Stop("no manifest, so every buy would be blocked")
    if _call("scripts.etf.seal", "write", "--manifest", manifest,
             "--output", run / ".etf_decision_ctx.json"):
        raise Stop("no ETF seal, so every ETF buy would be blocked")
    try:
        compiled = yaml.safe_load(Path(POLICY).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise Stop(f"{POLICY} cannot be read ({e}). Run `policy` first") from e

    rows = _read(manifest)["rows"]
    evidence, generated_at = {}, {}
    for ticker in universe:
        evidence[ticker] = _ticker_evidence(ticker, rows[ticker]["row_kind"])
        path = _dict(evidence[ticker].get("thesis")).get("path")
        if path:
            meta = _dict(_dict(_read(Path(path))).get("meta"))
            generated_at[ticker] = meta.get("generated_at")
    _write(run / ".evidence.json", evidence)
    _seal(run, raw, doc, generated_at, compiled.get("source_hash"))
    print(f"EVIDENCE {(run / '.evidence.json').as_posix()}")
    print(f"MANIFEST {manifest.as_posix()}")


def refresh() -> None:
    """The decisions so far were made on the sealed state and policy. Sealing
    others over them would log them as made on these."""
    from scripts.portfolio_log import _verify_source_hash

    seal = _run() / ".decision_ctx.json"
    raw, _doc, _universe = _state()
    try:
        sealed = _dict(_read(seal))
        source_hash = yaml.safe_load(Path(POLICY).read_text(encoding="utf-8"))["source_hash"]
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as e:
        raise Stop(f"the seal of this run cannot be checked ({type(e).__name__}): "
                   "start the run over") from e
    if (sealed.get("state_file_sha256"), sealed.get("strategy_source_hash")) != (
            hashlib.sha256(raw).hexdigest(), source_hash):
        raise Stop(f"{STATE} or {POLICY} changed since the decisions of this run were made: "
                   "start the run over")
    try:
        Path(STRATEGY).stat()       # the check below passes a missing file
        _verify_source_hash(Path(STRATEGY), Path(POLICY))
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise Stop(f"{STRATEGY} is no longer what {POLICY} was compiled from "
                   f"({type(e).__name__}): start the run over") from e
    prepare()


def _seal(run: Path, raw: bytes, doc: dict, generated_at: dict, source_hash) -> None:
    """What the decisions are about to be authored against. `portfolio_log`
    refuses when the state or the policy moved before the log, and `review`
    names WHICH key of the state moved since."""
    from scripts.portfolio_log import state_key_hashes

    _write(run / ".decision_ctx.json", {
        "state_file_sha256": hashlib.sha256(raw).hexdigest(),
        "state_key_sha256": state_key_hashes(doc),
        "thesis_generated_at": generated_at,
        "strategy_source_hash": source_hash,
    })


def _ticker_evidence(ticker: str, row_kind: str) -> dict:
    from scripts.delta.constants import SKILL_BQ, SKILL_THESIS
    from scripts.delta.portfolio_classify import classify as state_of
    from scripts.delta.resolver import find_latest_prior

    out: dict = {"state": state_of(ticker)}
    if row_kind.startswith("etf_") and row_kind != "etf_unresolved":
        out["note"] = f"a fund: its manifest row ({row_kind}) is the evidence"
        return out
    bq, thesis = (find_latest_prior(ticker, s, include_today=True)
                  for s in (SKILL_BQ, SKILL_THESIS))
    if bq is None and thesis is None:
        out["note"] = "no analysis available"
        return out
    if bq is not None:
        out["bq"] = _bq_summary(ticker, bq)
        if out["bq"]["degraded_categories"] != []:
            print(f"NOTE {ticker}: the BQ run lost "
                  f"{out['bq']['degraded_categories'] or 'data that cannot be named'}")
    if thesis is not None:
        out["thesis"] = {"path": (thesis / "investment_thesis.json").as_posix(),
                         "age_days": _age(thesis)}
        lost = _source_degraded(thesis, bq)
        if lost:
            out["thesis"]["thesis_source_degraded"] = lost
            print(f"NOTE {ticker}: the run the thesis was built from lost {lost}")
        if _events_refused(thesis):
            out["thesis"]["events_refused"] = True
            print(f"NOTE {ticker}: the events of its thesis are out of date, the earnings date "
                  "included: a later run refused them and stopped before it had new ones")
    return out


def _events_refused(run_dir: Path) -> bool:
    try:
        return bool(skill_step.state(run_dir).get("events_pending"))
    except Stop:        # damaged: nobody can tell
        return True


def _age(run_dir: Path) -> int:
    from scripts.delta.calendar import today_et

    return (today_et() - datetime.datetime.strptime(run_dir.name, "%Y%m%d").date()).days


def _bq_summary(ticker: str, run_dir: Path) -> dict:
    """The fields `portfolio-decide.md` reads. The raw artifact is several
    times the size, and its degradation fields are not safe to read raw."""
    from scripts.delta.calendar import today_et
    from scripts.delta.portfolio_classify import _days_since_last_full_bq, degradation_summary
    from scripts.schemas.bq_analysis import load_bq_analysis

    path = run_dir / "bq_analysis.json"
    doc = _dict(_read(path))
    meta, synthesis = _dict(doc.get("meta")), _dict(doc.get("synthesis"))
    record = {k: meta.get(k) for k in ("validation_status", "degraded_categories")}
    try:
        load_bq_analysis(path)      # with a status, it requires the list of categories
        complete = isinstance(record["validation_status"], str)
    except (ValueError, OSError):
        complete = False
    if not complete:
        # Written before the fields existed, truncated, or refused by the
        # loader. `null` categories here mean the stored record is unreadable.
        record = {**degradation_summary(run_dir),
                  "degradation_source": "derived from stored validation"}
    out = {"dir": run_dir.as_posix(), "age_days": _age(run_dir),
           # What `stale_bq` counts from: a partial or no_op run does not reset it.
           "full_age_days": _days_since_last_full_bq(ticker, Path("reports"), today_et()),
           "scores": doc.get("scores"), **record, "data_freshness": meta.get("data_freshness"),
           "freshness_note": meta.get("freshness_note")}
    out["synthesis"] = {k: synthesis.get(k) for k in (
        "watchlist_recommendation", "conviction", "thesis", "key_strengths", "key_risks",
        "catalyst_calendar")}
    for k in ("key_strengths", "key_risks"):
        if isinstance(out["synthesis"][k], list):
            out["synthesis"][k] = out["synthesis"][k][:3]
    return out


def _source_degraded(thesis: Path, bq: Path | None):
    """What the run the thesis was BUILT from lost, when that is not the BQ
    beside it today. A clean re-score does not launder an older thesis."""
    from scripts.delta.portfolio_classify import degradation_summary, thesis_orphaned

    if bq is not None and thesis.name > bq.name:
        return None
    if thesis_orphaned(thesis):
        return "unreadable"
    if thesis == bq:
        return None
    lost = degradation_summary(thesis)["degraded_categories"]
    return "unreadable" if lost is None else lost or None


# -------------------------------------------------------------------- orders

def orders() -> None:
    run = _run()
    proposed, output = run / ".proposed_orders.json", run / ".validator_output.json"
    # Cleared first: a bad array must fail on a missing file, not validate the
    # orders of an earlier attempt, and an early validator exit writes nothing.
    _clear(proposed, output)
    doc = _stdin_json("the order set")
    if not isinstance(doc, list):
        raise Stop("the order set is not a JSON array. Nothing was validated")
    _write(proposed, doc)
    rc = _call("scripts.validate", "--state", STATE, "--prices", run / "macro.json",
               "--orders", proposed, "--constraints", POLICY,
               "--manifest", run / ".etf_manifest.json",
               "--decision-seal", run / ".etf_decision_ctx.json", "--output", output)
    try:
        verdict = _dict(_read(output))
    except (OSError, ValueError):
        verdict = {}
    # The validator can write before it fails, and can fail before it writes,
    # so neither the exit code nor the file is a verdict alone.
    if (rc == 0) is not (verdict.get("passed") is True) or (
            rc and verdict.get("passed") is not False):
        raise Stop(f"scripts.validate exited {rc} with no usable verdict. This is a tool "
                   "failure, not a rejection: read no violation from it")
    scenarios = _dict(verdict.get("stress_test"))
    for name, scenario in scenarios.items():
        failed = _dict(scenario).get("passed") is False
        print(f"{'FAILED SCENARIO' if failed else 'SCENARIO'} {name} {_line(scenario)}")
    for warning in verdict.get("warnings") or []:
        print(f"WARNING {_line(warning)}")
    if rc == 0:
        print("VERDICT=accepted")
        return
    for violation in verdict.get("violations") or []:
        print(f"VIOLATION {_line(violation)}")
    print("VERDICT=rejected")
    raise Stop("the order set did not clear. Resolve every VIOLATION and FAILED SCENARIO above, "
               "then run this step again with the whole revised array")


def _line(x) -> str:
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)


def _stdin_json(what: str):
    try:
        return json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except ValueError as e:
        raise Stop(f"{what} is not valid JSON ({e}). Nothing was written") from e


# ----------------------------------------------------------------- blob, log

def blob() -> None:
    run = _run()
    # Cleared first: after a refused resend `log` must not record the earlier one.
    _clear(run / ".decisions_blob.json")
    doc = _stdin_json("the decisions blob")
    if not isinstance(doc, dict):
        raise Stop("the decisions blob is not an object. Nothing was written")
    # All six: a heredoc cut at its delimiter loses trailing keys and still parses.
    missing = [k for k in _BLOB_KEYS if k not in doc]
    if missing:
        raise Stop(f"the decisions blob has no {', '.join(missing)}: truncated or malformed. "
                   "Nothing was written")
    for key in ("decisions", "orders_proposed"):
        if not isinstance(doc[key], list):
            raise Stop(f"the decisions blob's {key} is not a list. Nothing was written")
    _write(run / ".decisions_blob.json", doc)
    print(f"WROTE decisions={len(doc['decisions'])} orders_proposed={len(doc['orders_proposed'])}")
    if _call("scripts.portfolio_log", "audit", "--decisions-blob", run / ".decisions_blob.json",
             "--constraints", POLICY):
        raise Stop("the log would refuse this blob. Fix what is named above and send the whole "
                   "blob again")


def log() -> None:
    run = _run()
    if not (run / ".decision_ctx.json").exists():
        raise Stop("this run has no authoring seal, so nothing shows that the state did not move "
                   "while the decisions were made. No log was written; start the run over")
    verdict = run / ".validator_output.json"
    # An all-hold run needs one too: only the validator names a holding over its
    # cap. An emptied file is an absent one: some mounts refuse the delete.
    if not verdict.exists() or not verdict.stat().st_size:
        raise Stop("this run has no verdict on its orders. No log was written. Do Step 6, with "
                   "[] when there are no orders, then run this step again")
    if _call("scripts.portfolio_log", "write", "--decisions-blob", run / ".decisions_blob.json",
             "--state", STATE, "--macro", run / "macro.json", "--constraints", POLICY,
             "--stress-test", verdict,
             "--etf-manifest", run / ".etf_manifest.json",
             "--decision-seal", run / ".etf_decision_ctx.json", "--output-dir", run):
        raise Stop("decisions.json was NOT written, and the validator output is kept. See 'If the "
                   "log write refuses' in the skill; never write state to get past a refusal")
    clear_stale([str(verdict)])     # best effort: its content is in decisions.json now


# ----------------------------------------------------------------------- CLI

_STEPS = {"review": review, "policy": policy, "classify": classify, "market": market,
          "splits": splits, "prepare": prepare, "refresh": refresh, "orders": orders,
          "blob": blob, "log": log}


def main(argv: list[str] | None = None) -> int:
    return skill_step.main("scripts.portfolio_step", __doc__, _STEPS, {}, argv, per_ticker=False)


if __name__ == "__main__":
    sys.exit(main())
