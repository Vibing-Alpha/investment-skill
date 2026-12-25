---
name: monitor
description: |
  Daily entry-point / triage-router for the stock system. Run it each day: it
  assesses cross-system state (holdings + watchlist) and produces a ranked action
  plan, routing each flagged item to the right existing skill, then triggers the
  selected one(s) on your confirmation. It states facts and routes — it does NOT
  decide or place trades.
  Trigger phrases: "monitor", "/monitor", "daily check", "what should I look at
  today", "what needs attention", "morning check", "any alerts", "run my daily
  monitor", "what's new on my holdings/watchlist".
  Requires portfolio-state.yaml (holdings + watchlist). Reuses prior
  /score-business + /investment-thesis artifacts; does not itself analyze.
  NOT for making portfolio/allocation decisions (it routes to portfolio).
  NOT for discovering new tickers (it routes to screen-stocks).
  NOT for writing reports (use write-report).
user_invocable: true
---

# /monitor — Daily Entry-Point / Triage-Router

Orchestration only. This skill runs the deterministic `scripts.monitor` CLI and the
router prompt, then routes you to the right skill. It owns NO analysis logic and makes
NO trade decisions.

## Repo-root prelude (fresh-shell — run first)

Every Bash block in this skill may run in a **fresh shell with an ephemeral cwd**
(Cowork): variables `export`ed in one block do NOT survive into the next, and the
harness Read tool does NOT follow a bash `cd`. So the repo root is resolved exactly
ONCE, here.

Run this block first and **CAPTURE the `STOCK_V7_ROOT=...` value it prints**. Substitute
that absolute path for the literal `<captured-abs-ROOT>` in every later Bash block, every
harness Read path, and every subagent-dispatch path in this skill. If this block exits
non-zero (multiple candidate roots, or no repo found), show its stderr to the user and
**STOP** — run nothing else.

If it prints a `stock-v7: WARNING — version skew` line, relay that warning to the user verbatim and continue — it is advisory only (the installed plugin and the clone are at different versions; it tells the user which half to update), never a stop. When it says `plugin STALE`, the body you are running is older than the scripts: Read the clone's `.claude/skills/monitor/SKILL.md` and follow it for the remaining steps.

```bash
# --- resolver-core ---   (byte-identical to scripts/templates/root_resolver.sh — Task 5 enforces)
# cwd-or-ancestor: if cwd (or ANY parent) is the repo, USE IT — CC-CLI/Codex/Cursor/OpenCode run from the
# repo (or a subdir), so this is a TRUE no-op (covers subdir runs + multi-worktree dev: always the clone
# you're in). Composite marker = scripts/ + prompts/ + strategy.example.yaml (the last is the
# stock-v7-specific tracked file; tighter than CLAUDE.md/VERSION alone).
ROOT=""; d="$PWD"
while [ "$d" != "/" ]; do                # cwd-or-ancestor; marker = scripts/ + prompts/ + strategy.example.yaml
  if [ -d "$d/scripts" ] && [ -d "$d/prompts" ] && [ -f "$d/strategy.example.yaml" ]; then ROOT="$d"; break; fi
  d=$(dirname "$d")
done
case "${STOCK_V7_HOME:-}" in /*) [ -z "$ROOT" ] && ROOT="$STOCK_V7_HOME";; esac   # env override seam — ABSOLUTE only (relative/~ is ignored, mirroring resolve_root's fail-closed; nothing can set it persistently in Cowork)
if [ -z "$ROOT" ]; then
  # Cowork (ephemeral cwd): glob the clone under USER mounts only (exclude outputs/uploads + dot-folders),
  # verify the composite repo marker (a stray dir merely NAMED stock-v7 must not count),
  # then realpath-dedup (symlinked mounts → same real dir must NOT count as multiple roots).
  # TWO layouts, because a mount is whatever HOST FOLDER the user picked: the repo may be the mount
  # ITSELF (they picked the clone: /sessions/<id>/mnt/stock-v7) or a child of it (they picked the parent:
  # /sessions/<id>/mnt/<sel>/stock-v7). At mount depth the NAME is not required — it is the user's
  # folder name, not ours (a clone of the published `investment-skill` repo is not called stock-v7);
  # the composite marker is the identity check, and it is what makes dropping the name safe.
  # Two separate `ls` calls, NOT one two-glob command: under a nomatch shell an unmatched pattern
  # kills the whole command, so the layout that does not apply would take the one that does with it.
  HITS=$({ ls -d /sessions/*/mnt/*; ls -d /sessions/*/mnt/*/stock-v7; } 2>/dev/null \
    | grep -vE '/mnt/(outputs|uploads|\.[^/]*)(/|$)' \
    | while IFS= read -r h; do (cd "$h" 2>/dev/null && [ -d scripts ] && [ -d prompts ] \
        && [ -f strategy.example.yaml ] && pwd -P); done | sort -u || true)
  if [ "$(printf '%s\n' "$HITS" | grep -c .)" -gt 1 ]; then
    echo "stock-v7: multiple stock-v7 roots in mounts — keep ONE:" >&2; printf '%s\n' "$HITS" >&2; exit 1
  fi
  ROOT=$(printf '%s\n' "$HITS" | head -1)   # the sole hit, or EMPTY — the consumer tail handles empty
fi
# --- end resolver-core ---
# BUSINESS tail (the setup skill replaces everything below the end-marker with its clone/pull tail):
if [ -z "$ROOT" ]; then                                   # CC-CLI marker fallback (rare: not-in-repo + no env)
  ROOT=$(cat "$HOME/.stock-v7-home" 2>/dev/null | tr -d '\r')   # strip CRLF if the marker was hand-edited on Windows
  ROOT="${ROOT:-$HOME/Claude/stock-v7}"
fi
cd "$ROOT" 2>/dev/null || { echo "stock-v7: run the setup skill first" >&2; exit 1; }
printf 'STOCK_V7_ROOT=%s\n' "$PWD"   # Step 0 EMITS the resolved abs root (post-cd $PWD) for the agent to capture
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
"$PYBIN" -m scripts.version_skew --expected-min "__BAKED_AT_SYNC__" || true   # skew WARNING only (installed plugin vs clone) — never gates; placeholder baked to the release VERSION by the publish-time sync. Run this line VERBATIM — never substitute a version for the placeholder: unsubstituted it exits 0 silently, a guessed one prints a real-looking skew WARNING built from nothing, and the clone's OWN VERSION is the worst of the three — it compares equal by construction, so it exits 0 with no output and reads exactly like a clean check
```

> **Single-writer note (concurrency probe):** same-day monitor runs
> share one run dir (`monitor_probe.json` + digest) with NO session
> lock — a second session overwriting the probe mid-run can pair one
> session's routing reasons with another's market facts. Do not run
> /monitor in two sessions at once; sequential same-day reruns are fine.

## Preflight: Money-path config

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
"$PYBIN" -m scripts.config_gate check --portfolio
```

If it exits non-zero, STOP and show its stderr to the user (config not confirmed / API
key missing / portfolio-state malformed) — do NOT run any analysis or produce numbers.
Then continue below.

## Step 0: Resolve the run directory

The run dir is `reports/monitor/{YYYYMMDD}` — a pure function of the ET session date,
so each later block **re-derives it in-block** (a fresh shell loses these variables;
re-deriving returns the same dir all day).

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
RUN_DATE=$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y-%m-%d'))")
[ -n "$RUN_DATE" ] || { echo "FATAL: could not resolve RUN_DATE — every path below would be built from an EMPTY variable, collapsing the dated run directory the delta resolver keys on (a silently relocated artifact, .claude/rules/skill-architecture.md #9)" >&2; exit 1; }
REPORT_DIR="reports/monitor/$(echo "$RUN_DATE" | tr -d '-')"
printf 'RUN_DATE=%s\nREPORT_DIR=%s\n' "$RUN_DATE" "$REPORT_DIR"
```

Note the printed `REPORT_DIR` (relative to the repo root) — you will substitute the
absolute form `<captured-abs-ROOT>/<REPORT_DIR>` into the subagent dispatch in Step 2.

If any block in this step exits non-zero, **STOP** and surface the error. A failed path resolution in particular must not be worked around: the paths below would be built from an empty variable, and a run written outside its dated directory is one the delta layer can never find again.

## Step 1: Probe (deterministic facts)

**First, archive any earlier run of the same ET day.** Every artifact below is
written to a directory named for the calendar day, so a second run overwrites
the first in place — and the SKILL says sequential reruns are fine. The morning
run then no longer exists anywhere, which is exactly what a later run needs to
answer "what changed since this morning". This
COPIES, never moves: the rerun's own new/seen baseline is today's existing
`action_plan.json`, read under its canonical name.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
RUN_DATE=$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y-%m-%d'))")
[ -n "$RUN_DATE" ] || { echo "FATAL: could not resolve RUN_DATE" >&2; exit 1; }
REPORT_DIR="reports/monitor/$(echo "$RUN_DATE" | tr -d '-')"
mkdir -p "$REPORT_DIR"
"$PYBIN" -c '
import datetime, pathlib, sys
from scripts.cli_utils import copy_file_atomic
d = pathlib.Path(sys.argv[1])
names = ("monitor_probe.json", "action_plan.json", "digest.md")
live = [d / n for n in names if (d / n).is_file() and (d / n).stat().st_size > 0]
# Each file stamped from its OWN mtime, and with the full UTC DATE. One
# shared stamp taken from the earliest mtime mis-labels any run that
# straddles UTC midnight - routine here, the evening runs are ET 22:0x -
# and mis-groups a leftover from an earlier run as part of this one. A
# date-less name also let two artifacts a day apart collide, and the
# collision guard below then skipped the NEWER file, which this run goes
# on to overwrite. A zero-byte file is skipped: clear_stale EMPTIES rather
# than deletes on a delete-restricted mount, and archiving one would
# manufacture a run that produced nothing.
for p in live:
    stamp = datetime.datetime.fromtimestamp(
        p.stat().st_mtime, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dst = p.with_name(p.stem + "." + stamp + p.suffix)
    if dst.exists():
        continue          # same file, same mtime - already archived
    # Atomic: an interrupted copy leaves nothing at dst, so the exists()
    # skip above can never adopt a half-written archive on retry.
    copy_file_atomic(p, dst)
    print("archived " + p.name + " -> " + dst.name)
' "$REPORT_DIR" \
  || { echo "FATAL: could not archive the earlier same-day run; a rerun would destroy it. Fix what the error names and re-run this block." >&2; exit 1; }
```

The archived copies are inert — nothing reads them; they exist so a later run,
or you, can diff. `action_plan.raw.json` is deliberately not archived: it is
the pre-validation draft of the plan that IS archived.


```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
RUN_DATE=$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y-%m-%d'))")
[ -n "$RUN_DATE" ] || { echo "FATAL: could not resolve RUN_DATE — every path below would be built from an EMPTY variable, collapsing the dated run directory the delta resolver keys on (a silently relocated artifact, .claude/rules/skill-architecture.md #9)" >&2; exit 1; }
REPORT_DIR="reports/monitor/$(echo "$RUN_DATE" | tr -d '-')"
# Identity prepass first: the probe needs to know which tickers are funds.
# `--etf-identity` is REQUIRED — without it every ticker would read as
# unclassified, and a forgotten flag must not be indistinguishable from a
# deliberate empty map.
mkdir -p "$REPORT_DIR"
VENDOR_ALIASES=$("$PYBIN" -c "
import json, pathlib
from scripts.monitor import load_vendor_aliases
print(json.dumps(load_vendor_aliases(pathlib.Path('portfolio-state.yaml'))))
") || { echo "FATAL: symbol_aliases in portfolio-state.yaml is malformed" >&2; exit 1; }
ALL=$("$PYBIN" -c "
import pathlib, yaml
from scripts.cli_utils import normalize_ticker
state = yaml.safe_load(pathlib.Path('portfolio-state.yaml').read_text(encoding='utf-8')) or {}
seen = {}
for src in ((state.get('holdings') or {}), (state.get('watchlist') or [])):
    for raw in src:
        try:
            seen.setdefault(normalize_ticker(raw), None)
        except ValueError:
            pass
print(','.join(seen))
")
"$PYBIN" -m scripts.etf.detect --tickers "$ALL" --aliases "$VENDOR_ALIASES" \
  --output "$REPORT_DIR/.etf_identity.json" --root "$PWD" \
  || { echo "FATAL: identity prepass did not write its map" >&2; exit 1; }

"$PYBIN" -m scripts.monitor probe --state portfolio-state.yaml \
  --output "$REPORT_DIR/monitor_probe.json" --run-date "$RUN_DATE" \
  --etf-identity "$REPORT_DIR/.etf_identity.json"
```
If any command here **exits non-zero** — an empty universe (no holdings or
watchlist, or a missing `portfolio-state.yaml`), a malformed alias map, or an
identity prepass that wrote nothing — there is nothing usable to monitor: tell
the user and **STOP**. Do not proceed to Step 2.

A ticker the prepass cannot classify still gets a probe row, priced and
visible, carrying `identity_unavailable` evidence. That is a fact about the
RUN, not a reason to drop the position from the digest — and the router is
told not to send it down a stock path, because nothing established it is a
stock.

## Step 2: Dispatch the router (judgment → raw plan)

First clear any stale raw plan. The date directory is reused on a same-day rerun, so without
this a router that fails to write would leave the existence gate below satisfied by an EARLIER
run's `action_plan.raw.json`, and the pipeline would go on to validate/render stale router
output. Removing it first makes the gate prove THIS run produced a fresh plan:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
REPORT_DIR="reports/monitor/$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y%m%d'))")"
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/action_plan.raw.json" || exit 1
```

Dispatch a subagent with `<captured-abs-ROOT>/prompts/monitor-route.md` as its
instructions and the **concrete resolved, absolute** probe path as its sole input.
**A subagent does not inherit this shell's `$REPORT_DIR` or its cwd**
(`.claude/rules/skill-architecture.md` #8): when you compose the dispatch prompt,
SUBSTITUTE the literal absolute paths — e.g.
`<captured-abs-ROOT>/reports/monitor/20260601/monitor_probe.json` as the input and
instruct it to WRITE `<captured-abs-ROOT>/reports/monitor/20260601/action_plan.raw.json`
— never a literal `$REPORT_DIR/...` string or a bare relative `reports/...` path (the
subagent's shell would resolve those against ITS ephemeral cwd). Writing `.json` is
allowed for subagents (only the `.md`-write tool is blocked) — but on a BRIDGED host a
permitted Write still lands in the subagent's own container, so name the bridged Bash tool
+ heredoc in the dispatch prompt too (`.claude/rules/skill-architecture.md` #8). The router reads ONLY the
probe (no other files, no WebSearch). After dispatch, HARD existence gate — if it exits
non-zero the router produced nothing: re-dispatch ONCE with the same inputs; if the gate
fails a second time, surface the error and STOP:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
REPORT_DIR="reports/monitor/$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y%m%d'))")"
[ -s "$REPORT_DIR/action_plan.raw.json" ] || { echo "FATAL: router produced no action_plan.raw.json" >&2; exit 1; }
```

## Step 3: Validate + stamp (HARD gate)

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
REPORT_DIR="reports/monitor/$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y%m%d'))")"
"$PYBIN" -m scripts.monitor validate \
  --raw "$REPORT_DIR/action_plan.raw.json" \
  --probe "$REPORT_DIR/monitor_probe.json" \
  --output "$REPORT_DIR/action_plan.json"
```
If this exits non-zero, the router produced an invalid or boundary-violating plan
(e.g. an order/advice in a reason, a dangling evidence_ref, a `status` field). Do NOT
render or trigger. **Exactly ONE repair attempt:** re-dispatch the SAME router prompt with
the SAME concrete absolute probe path + the validator's stderr appended ("your previous plan
failed validation: <stderr> — fix and re-emit to the same path"), then re-run `validate`
once. If it fails the SECOND time, surface the stderr and STOP (no further retries —
escalate to the user). This bounds the loop and never renders an unvalidated plan.

## Step 4: Render the digest (deterministic)

> If any Bash block in this section exits non-zero, **STOP** and show its stderr to the
> user. That now includes a failed `cd` to the repo root: the root has moved or vanished,
> and continuing from whatever directory the shell is left in can write this run into a
> different clone.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
REPORT_DIR="reports/monitor/$("$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().strftime('%Y%m%d'))")"
"$PYBIN" -m scripts.monitor render-digest \
  --plan "$REPORT_DIR/action_plan.json" \
  --probe "$REPORT_DIR/monitor_probe.json" \
  --output "$REPORT_DIR/digest.md"
```

## Step 5: Present + choose

Show the user the digest at `<captured-abs-ROOT>/reports/monitor/{YYYYMMDD}/digest.md`
(use the absolute path — the harness Read tool does not follow the bash `cd`). Then use
AskUserQuestion to ask which item(s) to act on — options are the plan's items (each shown
as `<ticker> — <priority> → <route>`) plus "none". The plan is a triage; the user decides
what to run.

## Step 6: Trigger the selected skill(s)

For each item the user selected, invoke its `route` skill **sequentially** (never in
parallel), passing the ticker where applicable:
- `/investment-thesis <ticker>` · `/portfolio` · `/score-business <ticker>` ·
  `/screen-stocks` · `/etf-thesis <ticker>`

`/etf-thesis` is the ETF counterpart of `/investment-thesis` and takes a
ticker. An ETF routed to `/score-business` by mistake is stopped by that
skill's own forwarding detector, so nothing is scored wrongly — the item is
simply wasted.

Invoke one, let it complete (it owns its own cascades), then the next. If one stops on
`cannot complete: WebSearch budget used up`, stop the sequence there, `/portfolio`
included, tell the user how the host says to get more searches (often a new
message), and list the items still to run. Put the item that stopped first: after
its new BQ, the old thesis looks fresh to `/portfolio`. Do NOT trigger
anything the user did not select. `/monitor` itself decides nothing about the trades —
the target skill does.

**`/portfolio` goes LAST, after every per-ticker item, whatever order the plan
lists them in.** It is the only route that READS what the others WRITE, and the
dependency is invisible at the moment it matters: `find_latest_prior` skips a run
whose `run_meta` is not yet `completed`, so a `/portfolio` invoked first falls
back to YESTERDAY's `bq_analysis.json` / `investment_thesis.json` — for exactly
the tickers this run flagged as needing a refresh — and `/portfolio` Step 3's
`stale_thesis` threshold is >7 ET days, so a one-day-old artifact classifies
`fresh` and nothing warns. Priority does not decide this: `/portfolio` is emitted
at `critical` when a holding needs a position decision, so the plan will often
list it above the refreshes it depends on. Run it last anyway, and if a
per-ticker item FAILED, say so to the user before invoking it — its decisions
will rest on that ticker's prior artifact.
