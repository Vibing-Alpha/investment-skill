"""What the step CLIs of the skills share (`scripts.thesis.step`,
`scripts.score_business.step`, `scripts.portfolio_step`).

Each subcommand runs in a new shell, so it re-derives the run directory from
the ticker and the current session (`/portfolio`: from the ET day). State that
cannot be re-derived is in `<run>/.run_state.json`.

Exit 0 = go on; 1 = stop, with the reason on stderr.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from scripts.clear_stale import main as clear_stale
from scripts.cli_utils import write_output

TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,9}")


class Stop(Exception):
    """The run cannot go on. The message is for the operator."""


def call(module: str, *args) -> int:
    """Run a CLI of this repo with the terminal attached; return its exit code."""
    sys.stdout.flush()
    return subprocess.run([sys.executable, "-m", module, *map(str, args)]).returncode


def ask(module: str, *args) -> str:
    """One line of answer from a CLI of this repo."""
    r = subprocess.run([sys.executable, "-m", module, *map(str, args)],
                       stdout=subprocess.PIPE, encoding="utf-8")
    if r.returncode:
        raise Stop(f"{module} {args[0]} exited {r.returncode}")
    return r.stdout.strip()


def run_dir(ticker: str) -> Path:
    path = ask("scripts.delta.resolver", "allocate-bq-run", "--ticker", ticker)
    if not path:
        raise Stop("could not resolve this run's directory")
    return Path(path)


def prior_run(ticker: str, skill: str, include_today: bool = False) -> str:
    """The newest completed run's directory, or "" when there is none."""
    return ask("scripts.delta.resolver", "find-latest-prior", "--ticker", ticker,
               "--skill", skill, *(["--include-today"] if include_today else []))


def state(run: Path) -> dict:
    p = run / ".run_state.json"
    # Not "delete it": the file also says that the gates refused the events.
    remedy = ('replace its whole content with {"events_pending": true} and start again from the '
              "first step")
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Stop(f"{p.as_posix()} is damaged ({type(e).__name__}): {remedy}") from e
    if not isinstance(doc, dict):
        raise Stop(f"{p.as_posix()} is not an object: {remedy}")
    return doc


def write_json(path: Path, doc) -> None:
    """Whole or not at all. An overwrite in place can also be cut to the old
    file's length on some mounts."""
    write_output(doc, path)


def save_state(run: Path, doc: dict) -> None:
    write_json(run / ".run_state.json", doc)


def clear(*paths) -> None:
    if clear_stale([str(p) for p in paths]):
        raise Stop("a stale artifact could not be cleared (REFUSED above), so an earlier "
                   "run's file could be read as this run's output")


def require_deliverables(run: Path, *names: str) -> None:
    for name in names:
        if not (run / name).is_file() or not (run / name).stat().st_size:
            raise Stop(f"synthesis produced no {name}. Re-dispatch the synthesis agent")


def note_from_stdin() -> str:
    note = sys.stdin.buffer.read().decode("utf-8")
    if not note.strip():
        raise Stop("no delta note on stdin; nothing was recorded")
    return note


def write_costs(run: Path, tokens, duration_s) -> Path:
    costs = run / ".delta_costs.json"
    write_json(costs, {"tokens": tokens, "duration_s": duration_s})
    return costs


def append_changelog(run: Path, prior: str, ticker: str, name: str, label: str,
                     note: str) -> None:
    from scripts.delta.calendar import session_et

    section = run / ".delta_section.md"
    clear(section)      # an over-write can leave the old file's tail on some mounts
    section.write_text(f"## Update {session_et().isoformat()} ({label})\n\n{note}",
                       encoding="utf-8")
    if call("scripts.delta.append_changelog",
            *(["--prior", f"{prior}/{name}"] if prior else []),
            "--current", run / name, "--ticker", ticker, "--delta-section", section):
        raise Stop(f"{name} was NOT updated. The note is still in {section.as_posix()}. "
                   "Read it first if you no longer have the note: the next run overwrites it. "
                   "Fix the error above, then run this step again")
    if clear_stale([str(section)]):
        raise Stop(f"the changelog is correct, but {section.as_posix()} could be neither "
                   "deleted nor emptied. Clean it up by hand before the next run")


def _number_or_null(s: str):
    return None if s == "null" else (float(s) if "." in s else int(s))


def cost_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tokens", type=_number_or_null, required=True)
    parser.add_argument("--duration-s", type=_number_or_null, required=True)


def main(prog: str, doc: str, steps: dict, options: dict, argv: list[str] | None,
         per_ticker: bool = True) -> int:
    """`steps`: name -> function(ticker, **options), without `ticker` when not
    `per_ticker`. `options`: name -> a function that adds that step's own
    arguments to its parser."""
    p = argparse.ArgumentParser(prog=prog, description=doc,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="step", required=True)
    for name in steps:
        s = sub.add_parser(name)
        if per_ticker:
            s.add_argument("--ticker", required=True)
        options.get(name, lambda _parser: None)(s)
    args = vars(p.parse_args(argv))
    step = args.pop("step")
    if per_ticker and not TICKER.fullmatch(args["ticker"]):
        print(f"FATAL: invalid ticker {args['ticker']!r} (expected [A-Z][A-Z0-9.-]{{0,9}})",
              file=sys.stderr)
        return 1
    try:
        steps[step](**args)
    except Stop as e:
        print(f"FATAL: {e}", file=sys.stderr)
        return 1
    return 0
