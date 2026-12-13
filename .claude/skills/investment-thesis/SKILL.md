---
name: investment-thesis
description: |
  Generate an investment thesis for a US stock that already has a BQ analysis.
  Use this skill when the user wants to go beyond business quality assessment
  into investment analysis: valuation, technical timing, event catalysts, and
  an integrated investment thesis with entry/exit conditions.
  Trigger phrases: "investment thesis", "should I invest in", "valuation of",
  "what's the thesis for", "is TICKER worth buying", "analyze investment in",
  "thesis for TICKER", "evaluate TICKER as investment", or any request that
  goes beyond BQ into price/timing/catalyst analysis.
  Requires a prior /score-business run — will not work without bq_analysis.json.
  NOT for portfolio-level decisions (use portfolio).
  NOT for order generation (use portfolio).
user_invocable: true
---

# Investment Thesis — Investment Analysis

Build an integrated investment thesis by analyzing a stock across three
independent dimensions (valuation, technical, events) and synthesizing
them into a conviction-weighted thesis with entry conditions.

This skill answers: **Is this stock worth investing in, and under what
conditions?**

It does NOT answer: "How much to buy?" or "What order type?" — those
belong to the portfolio/decision layer.

## Repo-root prelude (fresh-shell — run first)

Every Bash block in this skill may run in a **fresh shell with an ephemeral cwd**
(Cowork): variables `export`ed in one block do NOT survive into the next, and the
harness Read tool does NOT follow a bash `cd`. So the repo root is resolved exactly
ONCE, here. `<TICKER>` below is likewise substituted by you into EACH block (never
carried as a shell variable across blocks); each block re-runs the idempotent
`allocate-bq-run` (current run dir) / `find-latest-prior` (prior dirs) to re-derive
its dirs; and the COMPUTED cross-step state — the Step-2 canonical events anchor
(which CANNOT be re-derived later: Step 4's reuse path mutates the events doc) plus
the Step-3 events-reuse decision fields — lives in the run-scoped state file
`$REPORT_DIR/.run_state.json`, written by Steps 2/3 and re-read by every later block.

Run this block first and **CAPTURE the `STOCK_V7_ROOT=...` value it prints**. Substitute
that absolute path for the literal `<captured-abs-ROOT>` in every later Bash block, every
harness Read path, and every subagent-dispatch path in this skill. If this block exits
non-zero (multiple candidate roots, or no repo found), show its stderr to the user and
**STOP** — run nothing else.

If it prints a `stock-v7: WARNING — version skew` line, relay that warning to the user verbatim and continue — it is advisory only (the installed plugin and the clone are at different versions; it tells the user which half to update), never a stop. When it says `plugin STALE`, the body you are running is older than the scripts: Read the clone's `.claude/skills/investment-thesis/SKILL.md` and follow it for the remaining steps.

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
  # verify the composite repo marker (a stray dir merely NAMED stock-v7 must not count — round-11),
  # then realpath-dedup (symlinked mounts → same real dir must NOT count as multiple roots).
  # TWO layouts, because a mount is whatever HOST FOLDER the user picked: the repo may be the mount
  # ITSELF (they picked the clone: /sessions/<id>/mnt/stock-v7 — field report 2026-09-07, which the
  # one-depth glob missed and cost every skill its root) or a child of it (they picked the parent:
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
"$PYBIN" -m scripts.version_skew --expected-min "__BAKED_AT_SYNC__" || true   # skew WARNING only (installed plugin vs clone) — never gates; placeholder baked to the release VERSION by the publish-time sync. Run this line VERBATIM — never substitute a version for the placeholder: unsubstituted it exits 0 silently, a guessed one prints a real-looking skew WARNING built from nothing, and the clone's OWN VERSION is the worst of the three — it compares equal by construction, so it exits 0 with no output and reads exactly like a clean check (feedback 2026-09-01)
```

> **Single-writer note (concurrency probe 2026-08-03):** run dirs are
> shared per ticker+day with NO session lock — two concurrent sessions
> running this skill for the SAME ticker will interleave score/state
> writes and can persist an artifact assembled from both sessions'
> halves. Do not run this skill for the same ticker in two sessions at
> once; a same-day RERUN after the earlier run finished is fine.

## Preflight: Money-path config

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
"$PYBIN" -m scripts.config_gate check
```

If it exits non-zero, STOP and show its stderr to the user (config not confirmed /
required API key missing) — do NOT run any analysis or produce numbers. Then continue
below.

## Instrument check (runs before any fetch or allocation)

An ETF has no business to score and no filings to read. Scoring one produces a
business-quality verdict for something with no business — plausible-looking and
meaningless. So identity is settled BEFORE anything is fetched or allocated.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
"$PYBIN" -m scripts.etf.detect --ticker "<TICKER>" --root "$PWD"
```

Read `instrument_type` from the printed JSON:

- `equity` → continue with this skill.
- `etf` → tell the user this is a fund and run **/etf-thesis <TICKER>** instead.
  **STOP** here: do not fetch, do not allocate a run directory.
- `unknown` → the two identity sources disagreed or one was unreachable. Show
  `source_verdicts` and **STOP** — do not fetch, do not allocate. An unresolved
  identity authorizes nothing, and guessing from the ticker's name is exactly
  the shortcut this check exists to remove.

## Prerequisites

> If any Bash block in this section exits non-zero, **STOP** and show its stderr to the
> user. That now includes a failed `cd` to the repo root: the root has moved or vanished,
> and continuing from whatever directory the shell is left in can write this run into a
> different clone.

A complete BQ analysis must exist. Use the delta-aware resolver — NOT
raw `ls | sort -r | head -1`. Per CLAUDE.md, raw glob sort returns
same-day not-yet-assembled dirs and failed-tier runs, silently
picking broken data.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"   # agent-substituted (e.g. AAPL) — substituted into every block, never exported across them
# delta-aware: skips corrupt / same-day-not-assembled / failed-tier dirs
"$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business --include-today
```

If it prints nothing, no valid BQ analysis exists. Inform the user
and suggest running `/score-business TICKER` first. Step 0 below does
the authoritative probe (it uses the same resolver) and handles
cascading to /score-business if needed.

## Output

- `investment_thesis.json` — Integrated thesis with conviction, ER/CE,
  entry and invalidation conditions (canonical machine output)
- `thesis_summary.md` — Human-readable summary (in output_language)

Intermediate files (`valuation.json`, `technical.json`, `events.json`)
are working artifacts kept for traceability.

## Scripts Available

Every Bash block below first `cd`s to the captured root and runs scripts via
`"$PYBIN" -m scripts.<module>` (venv-or-python3 indirection).

| Script | Purpose | CLI |
|--------|---------|-----|
| `scripts.indicators` | Technical indicators (if not already computed) | `--price-json PATH --output PATH` |
| `scripts.historical_multiples` | 2Y historical P/E, P/S, P/B, EV/EBITDA range | `--ticker $TICKER --financial-json PATH --price-json PATH --output PATH` |
| `scripts.peers` | Peer valuation multiples via yfinance batch | `--tickers T1 T2 T3 --output PATH` |
| `scripts.extract_fcf` | Extract TTM FCF/share + WACC from data files | `--ticker $TICKER --financial-json PATH --price-json PATH --macro-json PATH --output PATH` |
| `scripts.reverse_dcf` | Implied growth rate from current price | `--price PRICE --fcf-per-share FCF --discount-rate RATE --output PATH` |

## Execution (delta-era)

A dispatch the harness refuses for its concurrency limit is not an agent
failure: wait for a running agent to finish and retry it. Never do an agent's
work inline instead (the Step 6.5 automatic alpha scan, which may run inline
by design, is the one exception).

### Step 0: Resolve + cheap-read probe (no LLM yet)

**Validate the ticker symbol before anything else.** `$TICKER` and
values derived from it ($REPORT_DIR, $PRIOR_THESIS_DIR) are interpolated
into `"$PYBIN" -c '...'` snippets in later steps. An unsanitized ticker
containing quotes / path separators could escape the single-quoted
snippet and execute arbitrary Python. Restrict to the actual US ticker
vocabulary (letters + dot, 1-10 chars). If this block exits non-zero
(invalid ticker), STOP and tell the user.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
echo "$TICKER" | grep -Eq '^[A-Z][A-Z0-9.-]{0,9}$' \
  || { echo "FATAL: invalid ticker format: '$TICKER' (expected [A-Z][A-Z0-9.-]{0,9})" >&2; exit 1; }

# allocate-bq-run is session_et-anchored (not today_et) — the directory anchor
# is the trading day whose close is being analyzed. Stable across ET midnight
# for one continuous session, so consecutive /score-business +
# /investment-thesis invocations land in the same date dir.
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }

# Find prior thesis (for events reuse decision)
PRIOR_THESIS_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill investment-thesis)

# Find same-day BQ (for cascade decision — uses include-today)
SAME_DAY_BQ_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business --include-today)
printf 'REPORT_DIR=%s\nPRIOR_THESIS_DIR=%s\nSAME_DAY_BQ_DIR=%s\n' \
  "$REPORT_DIR" "$PRIOR_THESIS_DIR" "$SAME_DAY_BQ_DIR"
```

Note the printed `REPORT_DIR` (relative to the repo root), `PRIOR_THESIS_DIR`
(possibly empty = first thesis run), and `SAME_DAY_BQ_DIR` (for the Step 1
cascade decision). Later blocks RE-RUN the same idempotent commands rather
than relying on these variables (fresh shells lose them); you use the printed
values for (1) the Step 1 cascade comparison and (2) composing absolute
subagent-dispatch paths as `<captured-abs-ROOT>/<REPORT_DIR>/...`.

### Step 1: Ensure same-day BQ exists (cascade if not)

If the printed `SAME_DAY_BQ_DIR` is empty OR it differs from the printed
`REPORT_DIR`, invoke `/score-business TICKER` as a cascade before
proceeding. The cascade will decide its own tier (full / partial / no_op).

Compare against `REPORT_DIR` (the `session_et` directory anchor from
Step 0), NOT against the `today_et` calendar date. Both dirs are
`session_et`-anchored, so on a weekend/holiday `today_et` (e.g.
2026-05-25) legitimately differs from the session dir (e.g. 20260522);
a `today_et` comparison would force a spurious cascade for a BQ that is
in fact current for the session being analyzed. Equal paths ⇒ the latest
valid BQ is for this session ⇒ no cascade.

- If cascade's tier is `full` and requires confirmation, prompt the
  user: "`/score-business $TICKER` needs full refresh (new 10-Q;
  ~45s, ~20k tokens). Continue? [Y/n]".
- User declines: skip the cascade. Run probe-level fetch alone so
  events has fresh data:
  ```bash
  cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
  PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
  TICKER="<TICKER>"
  REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
  [ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
  "$PYBIN" -m scripts.fetch -t "$TICKER" -o "$REPORT_DIR/data/" \
    --categories 01_price_data,02_financial_data,03_company_news,04_insider_data,06_analyst_estimates,07_earnings,08_institutional,09_macro_rates \
    --news-limit 10 \
    --tier-decided probe
  ```
  Events agent runs fresh on this data. Note in thesis_summary that
  full BQ re-analysis was declined.
- User accepts or cascade tier < full: `/score-business` completes,
  producing same-day run_meta.bq + fresh data.
- If cascade fails (API outage, circuit breaker): abort thesis with
  error message pointing at the cascade failure (spec §7.4).

If any block in this step exits non-zero, **STOP** and surface the error. A failed path resolution in particular must not be worked around: the paths below would be built from an empty variable, and a run written outside its dated directory is one the delta layer can never find again.

### Step 2: Gate 1 — classifier (prior-events-scoped), ONE call

Extract the canonical anchor from prior events.json **ONCE, BEFORE any
mutation**, then use it as `since_date`. This Step-2-extracted value is
the run's must-not-re-derive state: the block below persists it into
`$REPORT_DIR/.run_state.json`, and later fresh-shell blocks (Step 7's
classifier gate) re-read it from there instead of re-deriving it.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_THESIS_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill investment-thesis)
PRIOR_EVENTS=""
if [ -n "$PRIOR_THESIS_DIR" ]; then
    PRIOR_EVENTS="$PRIOR_THESIS_DIR/events.json"
fi
CANONICAL_ANCHOR=$("$PYBIN" -m scripts.delta.probe canonical-events-anchor \
    --prior-events "$PRIOR_EVENTS" 2>/dev/null)

# Persist the Step-2-extracted anchor (pre-mutation truth, spec R11/R12) into
# the run-scoped state file. MERGE-write: a same-day /score-business cascade
# writes {'tier': ...} into the same file and must not be clobbered.
"$PYBIN" -c "
import json, pathlib
p = pathlib.Path('$REPORT_DIR/.run_state.json')
s = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}
s['canonical_anchor'] = '$CANONICAL_ANCHOR'
p.write_text(json.dumps(s, indent=2), encoding='utf-8')
"
printf 'CANONICAL_ANCHOR=%s\n' "$CANONICAL_ANCHOR"
```

If the printed `CANONICAL_ANCHOR` is empty (first run, pre-delta artifact,
malformed meta): skip the classifier entirely (no prior to diff
against); tier will be fresh-events.

Otherwise: first clear any stale same-session classifier artifact. Its own
block — this shell inherits nothing from the last one. If it exits non-zero,
**STOP** and surface the error: the guard could not be honoured, so an
earlier same-session output could drive the reuse gates.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/.classifier_output.thesis.json" || exit 1
```

(cold-round 7: a reused
session dir + a missed classifier write would silently drive the reuse
gates with the EARLIER invocation's counts; cleared, a missed write reads
as classifier-absent → fail-open to rerun).

**`.classifier_output.thesis.json`, not `.classifier_output.json`** — this leg
classifies a DIFFERENT window from the `/score-business` leg (the events
anchor, not the prior BQ run day) over the same `03_company_news.json`. Under
one name a cascade run had the thesis leg clear and overwrite the BQ leg's
product, so `run_meta.bq.agents_run` recorded a `classifier` whose output no
longer existed and an auditor read the wrong window's classification back as
the basis for the BQ tier (feedback 2026-09-03 monitor-b ③). Two windows are
two artifacts. The second call is not waste and cannot be saved: this leg runs
after that one and needs the wider window. Then spawn a subagent with
`<captured-abs-ROOT>/prompts/delta/classify-news.md` as its instructions,
passing articles from `<captured-abs-ROOT>/<REPORT_DIR>/data/03_company_news.json`
with `since_date = <the printed CANONICAL_ANCHOR>` and `session_date = <the run's session_et date as ISO `YYYY-MM-DD` — the run DIRECTORY spells that same session without separators, so a directory `<YYYYMMDD>` becomes `<YYYY>-<MM>-<DD>`; NOT the calendar date>` and `fetch_timestamp = <the `validated_at` string from `<REPORT_DIR>/data/00_validation.json` — the classifier cannot see the fetch time, the news file carries only `{company, news}`>`. `session_date` is what `fetch_timestamp_today` is judged against: a calendar comparison is false on every non-trading day and fail-opened the gate for a batch with no new article in it (2026-08-29). The rubric is at
`<captured-abs-ROOT>/.claude/rules/delta-materiality.md`. Instruct it to WRITE
its output to `<captured-abs-ROOT>/<REPORT_DIR>/.classifier_output.thesis.json` —
substitute the concrete absolute path into the dispatch prompt (the subagent
inherits neither this shell's variables nor its cwd; `.json` writes are
allowed for subagents).

This single call drives Gate 1 (material_count==0) AND supplies
`low_signal_news_since` + `low_signal_headlines` for §7.5 synthesis
context. Do NOT call the classifier a second time.

If classifier output fails `validate_classifier_output` (garbled JSON)
or `input_healthy` is False: fail-open → events rerun. Log to
`run_meta.warnings`.

### Step 3: Gates 2-5 (estimates, catalysts, schema, ceiling)

Build gate inputs via the pure helper and call `decide_events_reuse`.
The helper extracts `canonical_events_anchor_et` BEFORE any mutation
of the prior events doc (spec R11/R12) and enforces the 3-condition
classifier health check. Do NOT reimplement these inline.

The decision's 5 cut-fields are cross-step state: this block persists them
into `$REPORT_DIR/.run_state.json`, and Steps 4/7 re-read them from there
(fresh shells lose variables). If the block exits non-zero (unexpected
decision kind), STOP and surface the error.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_THESIS_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill investment-thesis)

# DECISION format: "reuse|gates_passed|gates_failed|override_reason|anchor"
DECISION=$("$PYBIN" -m scripts.delta.probe decide-events-reuse \
    --report-dir "$REPORT_DIR" \
    --prior-thesis-dir "$PRIOR_THESIS_DIR" \
    --classifier-output "$REPORT_DIR/.classifier_output.thesis.json")

DECISION_KIND=$(echo "$DECISION" | cut -d'|' -f1)
GATES_PASSED=$(echo "$DECISION" | cut -d'|' -f2)
GATES_FAILED=$(echo "$DECISION" | cut -d'|' -f3)
OVERRIDE=$(echo "$DECISION" | cut -d'|' -f4)
DECISION_ANCHOR=$(echo "$DECISION" | cut -d'|' -f5)

# Validate capture before persisting (guards against silent empty/garbled DECISION)
case "$DECISION_KIND" in
    reuse|rerun) ;;
    *) echo "FATAL: decide-events-reuse returned unexpected kind: '$DECISION_KIND'" >&2; exit 1 ;;
esac

# Persist the decision fields for later fresh-shell blocks (Steps 4 + 7).
# decision_anchor is the helper's re-derivation of Step 2's CANONICAL_ANCHOR —
# the same value, since read_prior_events_run_date is pure and runs BEFORE any
# mutation; Step 4's reuse_meta stamping uses it. canonical_anchor (written in
# Step 2) stays untouched as the classifier-dispatch predicate Step 7 gates on.
"$PYBIN" -c "
import json, pathlib
p = pathlib.Path('$REPORT_DIR/.run_state.json')
s = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}
s.update({
    'decision_kind': '$DECISION_KIND',
    'gates_passed': '$GATES_PASSED',
    'gates_failed': '$GATES_FAILED',
    'override_reason': '$OVERRIDE',
    'decision_anchor': '$DECISION_ANCHOR',
})
p.write_text(json.dumps(s, indent=2), encoding='utf-8')
"
printf 'DECISION=%s\n' "$DECISION"
```

### Step 4: Events — reuse or rerun

Branch on the printed `DECISION` kind (re-read in-block from
`.run_state.json` — fresh shells lose the Step 3 variables). Both paths
write the audit-trail JSON consumed by Step 7's `run_meta write
--events-reuse-json` — on `reuse` it records what was reused from where;
on `rerun` it records why the gates failed.

If `reuse`: copy prior events.json forward with prune + stale-date
rewrite + reuse_meta stamping via the dedicated CLI:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_THESIS_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill investment-thesis)
# decision_anchor = Step 2's canonical anchor re-derived by the pure helper
# (same value); reuse_meta is stamped with it.
CANONICAL_ANCHOR=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['decision_anchor'])")
GATES_PASSED=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['gates_passed'])")
"$PYBIN" -m scripts.thesis.reuse_events \
    --decision-kind reuse \
    --report-dir "$REPORT_DIR" \
    --prior-thesis-dir "$PRIOR_THESIS_DIR" \
    --canonical-anchor "$CANONICAL_ANCHOR" \
    --gates-passed "$GATES_PASSED"
```

If this command exits non-zero with `REFUSED: prior events.json … is
binding-marked but missing sections`, the prior is an aborted partial
artifact (round-24) — do NOT treat the run as failed: switch to the
`rerun` branch below exactly as if the decision had been `rerun`
(clear `events.json`, dispatch the events agent, write the rerun
audit).

If `rerun`: FIRST clear the stale destination, in its own block:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/events.json" || exit 1
```

(cold-round 7: the session dir is reused, so
if the events agent fails to write, an earlier same-session events.json
would otherwise be stamped and validated as freshly regenerated; with the
file cleared, a missed write fails the stamp step loudly instead). The
rerun decision means the gates ruled the existing content stale — unlike
the reuse branch, whose fresh-destination guard protects this file. Then
spawn the events agent with
`<captured-abs-ROOT>/prompts/evaluate-events.md` on today's probe data
(output: `<captured-abs-ROOT>/<REPORT_DIR>/events.json` — compose the
dispatch prompt with concrete absolute paths; the subagent inherits
neither this shell's variables nor its cwd) AND still write the audit
record so run_meta captures WHY fresh regeneration was chosen.
The events agent MUST have WebSearch access; its prompt carries a
fail-closed preflight (one real WebSearch call before any analysis;
host lacks the tool → the agent reports
`cannot complete: host lacks WebSearch`). If the agent reports that,
STOP the run — do not synthesize a thesis from memory-era events:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
GATES_FAILED=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['gates_failed'])")
OVERRIDE=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['override_reason'])")
"$PYBIN" -m scripts.thesis.reuse_events \
    --decision-kind rerun \
    --report-dir "$REPORT_DIR" \
    --gates-failed "$GATES_FAILED" \
    --override-reason "$OVERRIDE"
```

Then, AFTER the events agent has written `events.json`, stamp its
`meta.generated_at` deterministically. The agent is asked to emit this
timestamp, but a wall-clock value is the one thing an LLM can't reliably
produce: the observed failure is a midnight-UTC value, which the downstream
ET normalizer (`probe._safe_normalize_to_et_date`, also used by
`alpha_freshness`) shifts to the PRIOR ET day — moving the canonical events
anchor + the next run's ceiling_7d reuse gate a day early (and a general
hallucination is not even fail-safe). The orchestrator owns the run clock,
so it stamps authoritatively here — mirroring Step 6.3's `stamp_thesis_meta`
for `investment_thesis.json`. This is RERUN-ONLY: the reuse path above
preserves the prior `generated_at` as the chain-stable anchor and must NOT
be re-stamped.

This stamp is **WARN-then-verify** (unlike the Step 6.3 thesis stamp, which
is fail-closed). The agent still emits `generated_at` as a fallback, so a
stamp failure normally just leaves the LLM value in place — the prior
fail-safe (possibly date-early) behavior, NOT a regression. But "leave the
fallback" is only safe if the fallback is actually a normalizable timestamp:
if the stamp failed AND `generated_at` is missing/garbled, the downstream
`derive_events_freshness` (Step 6.5) would hard-`raise`. So on stamp failure
we VERIFY the fallback and abort only when it is genuinely unusable — if the
block exits non-zero, STOP and surface the error. This
keeps the strict Pareto property: correct value in the normal case; the
prior fail-safe value if the stamp fails but the fallback is fine; a clear
early abort only in the case Step 6.5 would have crashed anyway.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
if ! "$PYBIN" -m scripts.thesis.stamp_events_meta --report-dir "$REPORT_DIR"; then
  echo "WARN: stamp_events_meta failed — verifying the agent's fallback generated_at" >&2
  "$PYBIN" -c "
import json, sys
from scripts.delta.probe import _safe_normalize_to_et_date
try:
    m = json.load(open('$REPORT_DIR/events.json', encoding='utf-8')).get('meta', {})
except Exception:
    sys.exit(1)
ga = m.get('generated_at') if isinstance(m, dict) else None
sys.exit(0 if (ga and _safe_normalize_to_et_date(ga)) else 1)
" || { "$PYBIN" -m scripts.delta.run_meta write --run-dir "$REPORT_DIR" --ticker "$TICKER" --skill investment-thesis --no-completed || true; echo "[fatal] stamp_events_meta failed AND the agent fallback generated_at is missing/unnormalizable — events.json would hard-fail Step 6.5. run_meta.thesis was ASKED to stamp NOT-completed — that command is guarded so it cannot mask this failure, which also means it MAY ITSELF HAVE FAILED: check its own stderr above before retrying (round-24: the partial events.json must not sit behind a stale completed=true). Aborting." >&2; exit 1; }
fi
```

Then (RERUN-ONLY, fail-closed) validate the fresh events.json's WebSearch
source binding. `stamp_events_meta` marked the artifact
(`_websearch_binding_version: 1` — fresh agent output under the
post-binding contract); every `[WebSearch:]` citation in it must be
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`. events.json has no
typed loader, so this inline gate is its load-boundary check (the reuse
path is exempt: a reused pre-binding events.json is unmarked and stays
legacy-lenient). On failure, re-dispatch the events agent ONCE with the
SchemaError inlined; if it fails again, STOP.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -c "
import json, sys
from scripts.schemas.source_tag import validate_source_tags, websearch_binding_active
data = json.load(open('$REPORT_DIR/events.json', encoding='utf-8'))
# Round-15 F7: structural floor — a parseable, stamped events.json that
# DROPPED its body sections previously passed vacuously; the next run's
# probe then read the missing catalyst_calendar as [] = 'no catalysts'
# and the artifact stayed reuse-eligible for 7 days. Require the
# sections downstream consumers read (probe: catalyst_calendar; thesis
# synthesis: signals/bias/density/macro_context/confidence).
from scripts.thesis.reuse_events import EVENTS_STRUCTURAL_FLOOR
missing = [k for k in EVENTS_STRUCTURAL_FLOOR if k not in data]
if missing:
    print(f'FATAL: events.json is missing required sections {missing} — the events agent dropped part of the contracted output.', file=sys.stderr)
    sys.exit(1)
# Closing round-11: a FRESH events output must carry the CURRENT
# contract version — a 7.0/absent output_version previously passed this
# gate and was served in THIS run's thesis (Gate 4 only blocks reuse on
# the NEXT run).
from scripts.delta.run_meta import SYSTEM_VERSION
_ov = (data.get('meta') or {}).get('output_version')
if _ov != SYSTEM_VERSION:
    print(f'FATAL: fresh events.json declares output_version={_ov!r}; the current contract is {SYSTEM_VERSION!r} — the events agent emitted an outdated/absent contract version.', file=sys.stderr)
    sys.exit(1)
try:
    validate_source_tags(data, artifact='events',
                         strict_websearch=websearch_binding_active(data, artifact='events'))
except ValueError as e:
    print(f'FATAL: events.json WebSearch source-binding validation failed: {e}', file=sys.stderr)
    sys.exit(1)
" || { "$PYBIN" -m scripts.clear_stale "$REPORT_DIR/events.json" || echo "[fatal] AND the invalid events.json could NOT be cleared (see the REFUSED line above) — delete it by hand before any retry today, or the retry will adopt it as this run's fresh output." >&2; "$PYBIN" -m scripts.delta.run_meta write --run-dir "$REPORT_DIR" --ticker "$TICKER" --skill investment-thesis --no-completed || true; echo "[fatal] events.json failed its structural floor / version / WebSearch source-binding validation — the INVALID file has been cleared so a same-day retry cannot adopt it as fresh (unless a REFUSED line above says it could not be, in which case delete it by hand) — a fresh events output must carry all contracted sections and bind every [WebSearch:] tag (outlet + url + access-date). run_meta.thesis was ASKED to stamp NOT-completed — that command is guarded so it cannot mask this failure, which also means it MAY ITSELF HAVE FAILED: check its own stderr above before retrying (round-24: the partial events.json must not sit behind a stale completed=true). Re-dispatch the events agent with the error above; if it fails again, STOP." >&2; exit 1; }
```

### Step 5: Valuation + Technical (always fresh)

**Step 5a — deterministic valuation inputs.** The valuation agent READS
`historical_multiples.json`, `peer_multiples.json`, `fcf_inputs.json`, and
`reverse_dcf.json`; it does NOT produce them, and `/score-business` does not
either. Per the delta spec §7.1, the thesis run writes ALL of these
intermediates itself — produce them here before dispatch or the agent
silently degrades (it merely lowers `confidence` when files are missing — no
loud error). They have no interdependencies except `reverse_dcf`, which reads
`fcf_inputs.json` and so runs last. If the genuine-crash guard inside the
block exits non-zero, STOP and surface the error (a producer crash, not a
DL4 fail-close).

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }

# indicators.json: ALWAYS recompute from the CURRENT price artifact
# (cold-round 5). Every BQ probe refreshes 01_price_data.json, but only a
# full-tier /score-business recomputes indicators — an `if absent` gate
# here let indicators computed from an OLDER price series survive beside
# the refreshed prices (real AMD divergence: RSI 46.5 vs 45.2, ATR stop
# 445 vs 436). The computation is pure + instant; recompute is always safe.
"$PYBIN" -m scripts.indicators \
  --price-json "$REPORT_DIR/data/01_price_data.json" \
  --output "$REPORT_DIR/data/indicators.json" \
  || { echo "FATAL: indicators recompute failed — the current price artifact is unusable, and proceeding would let a PRIOR same-session indicators.json (computed from a different price series) survive as if current. Fix 01_price_data.json (re-run the probe/fetch) before continuing." >&2; exit 1; }

# Clear THIS run's valuation producer outputs first. $REPORT_DIR is reused for
# the whole session date, so a same-day rerun can leave stale artifacts. Without
# this, the `|| true` crash guard below could pass on a STALE parseable file if a
# producer dies before write_output() replaces it; and a skipped reverse_dcf
# (below) would leave a prior run's reverse_dcf.json for the agent to read
# instead of emitting a `status: skipped` stub. (indicators.json is NOT cleared —
# it may be the valid /score-business output the technical agent needs.)
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/data/historical_multiples.json" \
      "$REPORT_DIR/data/fcf_inputs.json" \
      "$REPORT_DIR/data/peer_multiples.json" \
      "$REPORT_DIR/data/reverse_dcf.json" \
      "$REPORT_DIR/data/share_basis.json" \
      "$REPORT_DIR/alpha_scan.json" \
      "$REPORT_DIR/.alpha_status.json" || exit 1
# (closing round-15 F4: alpha artifacts are THIS run's products too — a
# same-day rerun otherwise let a missed Phase-1 write serve the MORNING
# run's candidates/phase label as current.)

# Historical multiples + extract_fcf EXIT 1 (after writing a structured
# `status: error` JSON) when they DL4 fail-close — expected for Dec-FYE names
# (INTC/MU/VSH report Q4 only in the 10-K, so every TTM window is
# non-consecutive). That non-zero exit is NOT fatal to the thesis: the
# valuation agent reads the error JSON and flags the 2Y-range / DCF lenses
# UNAVAILABLE, leaning on peers + snapshot. Tolerate exit 1 here (`|| true`),
# then verify below that the artifact was actually written — a MISSING /
# unparseable file is a genuine producer crash and MUST abort.
# --ticker is REQUIRED on both (DL4 aligned-window gate; extract_fcf also DL3c FX).
"$PYBIN" -m scripts.historical_multiples --ticker "$TICKER" \
  --financial-json "$REPORT_DIR/data/02_financial_data.json" \
  --price-json "$REPORT_DIR/data/01_price_data.json" \
  --output "$REPORT_DIR/data/historical_multiples.json" || true

"$PYBIN" -m scripts.extract_fcf --ticker "$TICKER" \
  --financial-json "$REPORT_DIR/data/02_financial_data.json" \
  --price-json "$REPORT_DIR/data/01_price_data.json" \
  --macro-json "$REPORT_DIR/data/09_macro_rates.json" \
  --output "$REPORT_DIR/data/fcf_inputs.json" || true

# Share basis for any HAND multiple (plan 2026-11-12, ISS-081): may the agent
# multiply the current price by the reported share count / divide it by TTM
# EPS? The producers above can stop earlier for another reason, so their
# failure codes do not answer this. A refusing verdict is data (exit 0); only
# a crash exits non-zero, and this block has no `set -e`, so it exits here.
"$PYBIN" -m scripts.corporate_actions share-basis --ticker "$TICKER" \
  --price-json "$REPORT_DIR/data/01_price_data.json" \
  --financial-json "$REPORT_DIR/data/02_financial_data.json" \
  --output "$REPORT_DIR/data/share_basis.json" \
  || { echo "FATAL: share-basis producer crash — no verdict for the hand multiples; do not proceed" >&2; exit 1; }

# Genuine-crash guard: each producer MUST have written THIS run's artifact (we
# rm'd stale ones above) carrying a `status` key (ok | ok_with_warnings |
# partial | error — the guard accepts any value). A missing/unparseable/
# status-less file is a real crash, NOT a DL4 fail-close.
# (Deliberately a bare structural check — NOT the typed loader, which rejects
# the null-FCF error artifact that fail-close legitimately produces.)
for f in historical_multiples.json fcf_inputs.json share_basis.json; do
  "$PYBIN" -c "import json,sys; d=json.load(open('$REPORT_DIR/data/$f', encoding='utf-8')); sys.exit(0 if isinstance(d,dict) and 'status' in d else 1)" \
    || { echo "FATAL: $REPORT_DIR/data/$f missing/unparseable/status-less — producer crash, not a DL4 fail-close" >&2; exit 1; }
done

# Peer multiples — peer_tickers come from bq_analysis dimensions.industry.peer_tickers.
# Resolve the BQ dir the same way Step 6 does ("same-day or prior"): on the
# Step 1 declined-cascade path, $REPORT_DIR has NO bq_analysis.json — the
# only valid one lives in a prior-day dir. Hardcoding $REPORT_DIR here
# crashed the run mid-pipeline (or silently dropped the peer lens).
BQ_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business --include-today)
[ -n "$BQ_DIR" ] && [ -s "$BQ_DIR/bq_analysis.json" ] || {
  echo "FATAL: no valid bq_analysis.json (run /score-business $TICKER first)" >&2; exit 1; }
# Printed so later steps (Step 6 synthesis, Step 7 alpha dispatch) can
# substitute the concrete path — fresh shells lose this variable.
printf 'BQ_DIR=%s\n' "$BQ_DIR"
"$PYBIN" -c "
import json, subprocess, sys
with open('$BQ_DIR/bq_analysis.json', encoding='utf-8') as f:
    pts = json.load(f).get('dimensions',{}).get('industry',{}).get('peer_tickers',[])
# Probe-2 review round-9: the SUBJECT must never sit in its own peer set —
# it contaminates the median and can promote a 2-competitor median into an
# apparently qualified n>=3 anchor.
pts = [t for t in pts if isinstance(t, str) and t.upper() != '$TICKER']
if pts:
    subprocess.run([sys.executable, '-m', 'scripts.peers', '--tickers'] + pts +
                   ['--output', '$REPORT_DIR/data/peer_multiples.json'], check=True)
"

# Reverse DCF — orchestrator-produced per delta spec §7.1; runs LAST (reads
# fcf_inputs.json). Skip ONLY on status==error (extract_fcf fail-close) or a
# null fcf_per_share / non-positive price — in those cases the valuation
# agent emits the `reverse_dcf: {status: skipped}` stub per the prompt's
# §Null FCF guard. A finite NON-POSITIVE fcf_per_share is passed THROUGH to
# the producer, which self-skips and writes a structured
# `{status: skipped, reason: invalid_fcf_input}` artifact (cold-round 3:
# gating it out here left NO artifact and NO specified stub for that case —
# the agent had nothing contractual to read). ISS-009's non-USD caller-chain
# risk is satisfied implicitly: post-DL3c a non-error status means
# fcf_per_share is USD (native or FX-converted); an unsupported currency
# would have fail-closed to status==error and been skipped here.
"$PYBIN" -c "
import json, subprocess, sys
with open('$REPORT_DIR/data/fcf_inputs.json', encoding='utf-8') as f:
    inp = json.load(f)
fcf = inp.get('fcf_per_share')
price = inp.get('current_price') or 0
dr = inp.get('discount_rate', 0.10)
if inp.get('status') != 'error' and fcf is not None and price > 0:
    subprocess.run([sys.executable, '-m', 'scripts.reverse_dcf',
                    '--price', str(price), '--fcf-per-share', str(fcf),
                    '--discount-rate', str(dr),
                    '--output', '$REPORT_DIR/data/reverse_dcf.json'], check=True)
"
```

`historical_multiples` and `extract_fcf` fail-CLOSED (`status: error`) for
Dec-FYE names (INTC/MU/VSH) per the comment above; `reverse_dcf` is then
skipped (no valid FCF/share). This is correct DL4 behavior, NOT a retry-able
failure — the valuation agent flags the 2Y-range / DCF lenses UNAVAILABLE.

**Step 5b — analysis agents.** First clear THIS run's agent outputs — the
session dir is reused, and a stale parseable `valuation.json` /
`technical.json` from an earlier same-session invocation would satisfy the
post-dispatch non-empty gates even if an agent fails to write (cold-round
5). These two are ALWAYS freshly produced per run (no reuse path — unlike
`events.json`, which must NOT be cleared: its reuse/fresh-guard flow owns
that file). Same rationale for `investment_thesis.json` +
`thesis_summary.md` cleared here ahead of the Step 6 synthesis gates:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
# Mark this session's thesis NOT completed BEFORE replacing it: a same-session
# rerun otherwise writes a new investment_thesis.json under the earlier run's
# completed=true, and any failure below (price stamp, CE, summary gate) leaves
# the resolver serving the rejected file. Step 7 restores completed on success.
"$PYBIN" -m scripts.delta.run_meta write --run-dir "$REPORT_DIR" --ticker "$TICKER" \
      --skill investment-thesis --no-completed \
      || { echo "FATAL: could not mark the thesis section not-completed — nothing was cleared; fix run_meta.json before re-running" >&2; exit 1; }
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/valuation.json" "$REPORT_DIR/technical.json" \
      "$REPORT_DIR/investment_thesis.json" "$REPORT_DIR/thesis_summary.md" \
      || exit 1
```

Then run both agents on today's data:

```
Agent V: <captured-abs-ROOT>/prompts/evaluate-valuation.md → <captured-abs-ROOT>/<REPORT_DIR>/valuation.json
Agent T: <captured-abs-ROOT>/prompts/evaluate-technical.md → <captured-abs-ROOT>/<REPORT_DIR>/technical.json
```

Compose each dispatch prompt with **concrete absolute paths** (substitute the
captured root + the printed `REPORT_DIR`) — a subagent inherits neither this
shell's variables nor its cwd. `.json` writes via the Write tool are permitted
by the harness — but permitted is not the same as ARRIVING: if this session
reaches the repo through a bridged bash tool (the repo is on the user's
device, not in this container), the subagent's own Write lands in ITS
container and the file never appears here. Name the tool and the root in the
dispatch prompt whenever that is how you are reaching the repo — see
`.claude/rules/skill-architecture.md` #8, "Say WHICH MACHINE the repo is on".

Do NOT include `strategy.yaml` (or any `principles:` / `mandate` content) in
the Agent V / Agent T dispatches — the evidence layer is lens-free by design;
the user lens applies only at Step 6 synthesis. A pre-lensed `technical.json`
(e.g. `entry_favorability` conditioned on the user's entry discipline) would
double-lens the synthesis and contaminate the objective evidence base.

**Hard-gate both deliverables before Step 6** (cold-round 10: the files are
cleared pre-dispatch, so a missed agent write would otherwise flow into
synthesis as a silently missing analysis axis — parseability is checked too,
since a truncated Write is non-empty but unusable). If a gate fires,
RE-DISPATCH that agent ONCE; if it fails again, **STOP** and surface the
failure:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
for f in valuation.json technical.json; do
  [ -s "$REPORT_DIR/$f" ] \
    || { echo "FATAL: $f missing/empty after agent dispatch — re-dispatch that agent" >&2; exit 1; }
done
# Structural floor (cold-round 11): parseable + the prompt's top-level
# sections present. NOT a full schema (deliberate — these are rich LLM
# artifacts and the synthesis agent reads them in depth); the floor
# catches a semantically hollow response that non-empty+parse alone
# passed.
"$PYBIN" -c "
import json, sys
req = {
    'valuation.json': ['method_screen', 'multiples', 'scenarios',
                       'convergence', 'valuation_stance'],
    'technical.json': ['trend', 'momentum', 'timing_assessment'],
}
bad = []
for fname, keys in req.items():
    d = json.load(open('$REPORT_DIR/' + fname, encoding='utf-8'))
    missing = [k for k in keys if k not in d]
    if missing:
        bad.append(f'{fname} missing {missing}')
if bad:
    print('FATAL: hollow agent deliverable — ' + '; '.join(bad) +
          ' — re-dispatch that agent', file=sys.stderr)
    sys.exit(1)
"
```

Both agents MUST first read
`<captured-abs-ROOT>/.claude/skills/investment-thesis/gotchas.md` for their
domain's known failure patterns — Agent V the valuation-producer fail-close
classes (DL4 non-consecutive quarters / unknown ADR ratio / non-USD annual-only
= expected, not a bug) + peer-set hygiene; Agent T the partial-day-volume and
MA200-approximation notes.

### Step 6: Synthesis (with events_reuse_context if reused)

Spawn synthesis agent with `<captured-abs-ROOT>/prompts/evaluate-thesis.md`.
Include the `events_reuse_context` block per the prompt ONLY when
`$REPORT_DIR/.events_reuse.json` reports `"status": "reused"` — NOT
whenever the Step-3 decision was `reuse`. On a same-day rerun the
fresh-destination guard can keep this morning's fresh `events.json`
(the guard then writes `status: "fresh"`); a reuse context in that case
would claim a prior-run provenance (`from_date`, `meta.reuse_meta`) the
kept artifact does not carry, and the synthesis agent would transcribe
that false "events reused from a prior run" label into
thesis_summary.md. `status: "fresh"` → treat events as a fresh output
(no context block). Read `bq_analysis.json` from
same-day or prior BQ dir (the `<BQ_DIR>` Step 5a printed). Also hand it
`<captured-abs-ROOT>/<REPORT_DIR>/data/fcf_inputs.json` and
`<captured-abs-ROOT>/<REPORT_DIR>/data/historical_multiples.json`:
the prompt's DL3c fallback reads their markers when BQ has none.

Include `<captured-abs-ROOT>/strategy.yaml` in the dispatch input list — the
prompt's Step 3 user-mandate overlay reads `mandate.style` /
`mandate.style_notes` / `mandate.edge` as an interpretive lens, and a subagent
that isn't handed the path will skip an "optional" input (subagents inherit
neither cwd nor variables, so the standardized-default output silently wins).
The file is personal/gitignored and may be absent: if missing, state that in
the dispatch and the agent judges by signal strength alone (the prompt's
documented default). Do NOT paste the `principles:` field into the dispatch —
that is /portfolio's input, not the thesis lens (prompt Step 3 note).

The synthesis agent MUST write BOTH deliverables (the two `## Output`
sections of the prompt) — do NOT let the dispatch
emphasise the JSON and silently drop the human file:
- `$REPORT_DIR/investment_thesis.json` — canonical machine output (Write tool)
- `$REPORT_DIR/thesis_summary.md` — human-facing summary in
  `output_language` (default zh-CN), <600 words

> **Number-transcription rule (display probe 2026-08-03):** every number
> in thesis_summary.md must be quoted VERBATIM from the JSON artifacts —
> never re-derived with a flipped frame. ONE deterministic carve-out:
> `capital_efficiency` is computed AFTER synthesis by
> `scripts.thesis.compute_thesis_ce`, so the summary may state CE as
> `round(expected_return / abs(max_downside), 4)` when ER > 0, or
> `round(expected_return, 4)` when ER <= 0, from the two verbatim JSON
> fields — the IDENTICAL rule the script applies (any other derivation is
> forbidden). The demonstrated failure:
> `margin_of_safety_pct: -15.2` (defined as fair-mid/price − 1) was
> transcribed as "高于中值 15.2%" — but price-above-mid is a DIFFERENT
> ratio (price/mid − 1 = +17.9% in that run). Either quote the field with
> its own framing ("安全边际 −15.2%") or, if re-framing, recompute with
> the correct denominator and say which ratio it is.

> **Dispatch note (`.claude/rules/skill-architecture.md` #8):** the harness
> blocks subagent `.md` writes via the Write tool. Instruct the synthesis
> agent to write `thesis_summary.md` via a Bash heredoc with a content-unique
> quoted delimiter (`cat > "<captured-abs-ROOT>/reports/<TICKER>/<DATE>/thesis_summary.md" <<'THESIS_MD_EOF' … THESIS_MD_EOF`,
> UTF-8; NOT a bare `EOF`/`MD` — collision truncates; substitute the ACTUAL
> ABSOLUTE path — the subagent shell has no `$REPORT_DIR` and its cwd is
> ephemeral, so a relative `reports/…` path would land in the wrong place) —
> `investment_thesis.json` writes fine via the Write tool. The hard
> `[ -s thesis_summary.md ]` gate below catches a missing/empty deliverable (a
> mid-file delimiter collision is prevented by the content-unique sentinel, not
> by the gate).

It MUST ALSO return, in its final message, a one-paragraph `delta_note`
(≤3 sentences) stating what THIS run concluded. This feeds Step 7's
changelog; it is NOT an `investment_thesis.json` field and the prompt
does not define it, so the orchestrator gets it from the agent's return.
On a first thesis run (empty `PRIOR_THESIS_DIR` from Step 0) it is just
"First thesis run — no prior to diff" + the headline stance.
Numbers in the delta_note (ER / max downside / CE, current AND prior)
are quoted VERBATIM at the JSON's own precision — never re-rounded
(closing round-5: "-16.8% from" beside the prior entry's verbatim
"-16.75%" made the same run carry two precisions in one changelog).
Report a CE move only when both runs have ER > 0 (CE is a ratio there and a
percent at ER <= 0, and a thesis written before CE = ER for ER <= 0 stored
ER/|max_downside|); otherwise report the ER move.

**Verify both files before proceeding** — a synthesis agent that emits
only the JSON is a known failure mode (the human deliverable Step 8
links to then 404s). Unlike `investment_thesis.json` (guarded by 6.3
stamp + 6.4 contract validate), `thesis_summary.md` has no other gate,
so add one here mirroring score-business's post-synthesis `summary.md`
check. If a gate fires, RE-DISPATCH the synthesis agent ONCE (it is the
contracted producer) — do not skip the deliverable; if it fails again,
STOP and surface the failure:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
[ -s "$REPORT_DIR/investment_thesis.json" ] \
  || { echo "FATAL: synthesis produced no investment_thesis.json — re-dispatch synthesis agent" >&2; exit 1; }
[ -s "$REPORT_DIR/thesis_summary.md" ] \
  || { echo "FATAL: synthesis produced no thesis_summary.md (human deliverable) — re-dispatch synthesis agent" >&2; exit 1; }
# Word budget is a SOFT-fail per the prompt's <600-word spec (warn, do not abort),
# mirroring score-business's summary.md word-count gate. Use
# cli_utils.count_word_equivalents, NOT `wc -w`: default output_language is
# zh-CN and CJK has no inter-word spaces, so `wc -w` undercounts ~3x and the
# gate would never fire (helper counts non-CJK tokens + CJK chars/2).
WORDS=$("$PYBIN" -c 'import sys; from scripts.cli_utils import count_word_equivalents; print(count_word_equivalents(open(sys.argv[1], encoding="utf-8").read()))' "$REPORT_DIR/thesis_summary.md")
if [ "$WORDS" -gt 600 ]; then
    echo "WARN: thesis_summary.md exceeded 600 words" >&2
fi
```

### Step 6.3: Stamp orchestrator-owned meta (deterministic)

`investment_thesis.json` is fully LLM-authored, but the typed loader
requires a top-level `meta.{ticker, analysis_date, generated_at}`. Rather
than depend on the synthesis agent reliably emitting them (a fresh run
once produced an artifact with no `meta` and aborted Step 6.4), the
orchestrator stamps the three required fields deterministically —
mirroring `assemble.py` for `bq_analysis.json`. The stamper is idempotent
and preserves any agent-emitted `meta.current_price` / `current_price_source`
— after checking that `current_price` is this run's `snapshot.price` (to the
cent). A different price exits 1: ER and CE were computed on the wrong anchor,
so re-run the synthesis step.
If either block below exits non-zero, STOP and surface the error.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
# --analysis-date defaults to today_et() — the ET CALENDAR run date (NOT the
# session being analyzed; that is market_asof_date in bq_analysis). This is the
# same source assemble.py stamps onto bq_analysis.json.meta.analysis_date, so
# both artifacts in this run dir agree. On a weekend/holiday it differs from the
# session_et directory date (e.g. dir 20260522 vs analysis_date 2026-05-25).
if ! "$PYBIN" -m scripts.thesis.stamp_thesis_meta \
  --report-dir "$REPORT_DIR" \
  --ticker "$TICKER"; then
  echo "[fatal] stamp_thesis_meta failed — the FATAL line above names why (missing/invalid meta, or a current_price that is not the snapshot price). Aborting." >&2
  exit 1
fi
```

**Compute `capital_efficiency` deterministically (do NOT trust the LLM's CE).**
CE = `expected_return / |max_downside|` when ER > 0, and `expected_return`
itself when ER <= 0, is pure arithmetic of two fields the agent already emits — and LLM-emitted CE drifts (a live MRVL artifact stored
`+0.37` where the formula then gave `-0.37`, flipping a bearish thesis to "favorable
risk/reward"). The orchestrator computes it here, AFTER meta-stamping and BEFORE
Step 6.4 validation. It sets CE null when ER is null (they travel together) and
never divides by a zero/garbage `max_downside` (the schema's strict-negative MD
gate catches that in 6.4). The synthesis agent no longer emits CE.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
if ! "$PYBIN" -m scripts.thesis.compute_thesis_ce --report-dir "$REPORT_DIR"; then
  echo "[fatal] compute_thesis_ce failed — capital_efficiency would be missing at Step 6.4. Aborting." >&2
  exit 1
fi
```

### Step 6.4: Contract Validation (fail-closed)

Validate the LLM-produced `investment_thesis.json` against its typed
schema contract (`scripts/schemas/investment_thesis.py`). This runs
BEFORE Step 6.5 reads the file for alpha discovery, so a drift
artifact can't contaminate downstream steps. If it fails, STOP and
surface the SchemaError.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
if ! "$PYBIN" -m scripts.schemas.investment_thesis "$REPORT_DIR/investment_thesis.json"; then
  # Round-20 F3: this run already REPLACED the canonical artifact with its
  # invalid output, but run_meta may still carry an earlier same-day run's
  # thesis completed=true — stamp the section incomplete so the resolver
  # cannot serve the invalid artifact as a fresh completed thesis.
  "$PYBIN" -m scripts.delta.run_meta write --run-dir "$REPORT_DIR" \
    --ticker "$TICKER" --skill investment-thesis --no-completed || true
  echo "[fatal] investment_thesis.json failed contract validation — see SchemaError above. run_meta.thesis was ASKED to stamp NOT-completed — that command is guarded so it cannot mask this failure, which also means it MAY ITSELF HAVE FAILED: check its own stderr above before retrying. Aborting run." >&2
  exit 1
fi
```

### Step 6.5: Alpha Discovery (automatic Phase 1, interactive Phase 2-4)

After synthesis completes, run the automatic alpha scan. Phase 1 is
ALWAYS executed — it is deterministic, cheap, and "no significant
alpha" is a valid and expected output for most well-covered names.

**Phase 1 — Automatic scan:**

Perform divergence detection by cross-referencing `bq_analysis.json`
(under `<captured-abs-ROOT>/<BQ_DIR>/` — the dir Step 5a printed; on the
declined-cascade path `<REPORT_DIR>` has NO bq_analysis.json. If the
printed value is no longer in context, re-run the full idempotent
resolver command from Step 5a:
`"$PYBIN" -m scripts.delta.resolver find-latest-prior --ticker "$TICKER"
--skill score-business --include-today`) with
`valuation.json`, `technical.json`, `events.json`,
`investment_thesis.json`, `data/reverse_dcf.json` and
`data/peer_multiples.json` (all under `<captured-abs-ROOT>/<REPORT_DIR>/`)
against the 6 patterns in
`<captured-abs-ROOT>/prompts/evaluate-alpha.md` (framework mismatch, growth
expectation gap, dimension split, smart money divergence,
technical-fundamental disconnect, peer valuation outlier). Write Phase 1
output to `<captured-abs-ROOT>/<REPORT_DIR>/alpha_scan.json` following the
schema in the prompt's Scan Output section. Maximum 3 candidates, ranked as
the prompt's Scan Rules say.

The `events_freshness` block in `alpha_scan.json` is mandatory — it
derives from `events.json.meta` (fresh vs reused, days_stale) so a
reader can judge whether insider/analyst/macro signals driving a
candidate are "as of today" or up to 7 days stale (the ceiling_7d
gate cap). Use the pure helper `scripts.delta.alpha_freshness.
derive_events_freshness(events_meta, today_et)` — do NOT reimplement
the derivation inline (see .claude/rules/producer-consumer.md #3). This
field is write-only; the delta layer does not read it.

Phase 1 may run as a focused subagent OR inline by the lead — it is
pure pattern matching with no WebSearch needed. Keep it cheap. (If
dispatched, compose the prompt with the concrete absolute paths above.)

**Phase 2-4 — Interactive, user-gated:**

If `alpha_scan.json.alpha_candidates` is empty, skip to Step 7 with a
one-line note to the user ("Alpha scan: no significant divergence
detected — expected for well-covered large-cap").

If candidates exist, present them to the user via AskUserQuestion with
options: (0) skip all, (1..N) investigate candidate N. On skip,
proceed to Step 7.

**`AskUserQuestion` is the presentation, not the gate.** Where the host does
not offer that tool — it is absent on some, and Phase 1 itself never needs it
— ask in plain text: list the candidates numbered the same way, say that 0
skips, and WAIT for the reply. Do not treat a missing tool as a reason to
skip Phases 2-4; the same applies to every `AskUserQuestion` below. What must
not happen is the analysis proceeding without the user's choice, and a text
question satisfies that (feedback 2026-08-30 investment-thesis ⑥).

**A missing reply is not a choice.** When no reply can come (an unattended
run), take the option that changes nothing — 0 (skip) here, `n` at the
Step 1 cascade prompt — and say `defaulted: no reply` in the run summary,
never that the user chose it. Phases 2-4 need the owner's variant view, so an
unattended run never invents one (feedback 2026-11-11 #9).

On user selection:

- **Phase 2 — Hypothesis Articulation:** walk through the four
  questions (market consensus / variant view / necessary conditions /
  strongest evidence) via AskUserQuestion per
  `<captured-abs-ROOT>/prompts/evaluate-alpha.md` Phase 2. Synthesize into
  the hypothesis statement and confirm with user before proceeding.

  **Phase 2 may terminate here with NO testable hypothesis.** Per
  the prompt's Phase 2 Q2 + Critical Rule 6, if the user
  cannot name a *specific non-consensus disagreement* (only a directional
  lean, or restating the consensus bull/bear case), there is no alpha to
  test — say so respectfully and STOP. Do NOT spawn Phase 3 on a
  non-hypothesis: forcing the adversarial pass onto "I just like the
  story" manufactures exactly the false alpha the prompt forbids
  (false positives are worse than false negatives). Record this terminal
  state (third `.alpha_status.json` shape below) and proceed to Step 7.

- **Phase 3 — Adversarial Testing:** spawn two parallel agents that
  cannot see each other's work. The structural adversarialism is
  non-negotiable — a single "balanced" agent does not substitute.
  Compose both dispatch prompts with concrete absolute paths:

  ```
  Agent Advocate:
    Read <captured-abs-ROOT>/prompts/evaluate-alpha.md (Phase 3, Agent A section)
    Data: <captured-abs-ROOT>/<REPORT_DIR>/{valuation,technical,events}.json
          + <captured-abs-ROOT>/<BQ_DIR>/bq_analysis.json
          (<BQ_DIR> = the value Step 5a printed; if it is no longer in
          context, re-run the full idempotent resolver command before
          composing: `"$PYBIN" -m scripts.delta.resolver find-latest-prior
          --ticker "$TICKER" --skill score-business --include-today` — on
          the declined-cascade path <REPORT_DIR> has no bq_analysis.json,
          so do NOT point this at <REPORT_DIR>)
    Hypothesis: [the articulated hypothesis]
    Output: <captured-abs-ROOT>/<REPORT_DIR>/alpha_advocate.json

  Agent Prosecutor:
    Read <captured-abs-ROOT>/prompts/evaluate-alpha.md (Phase 3, Agent B section)
    Data: same as Advocate
    Hypothesis: [the articulated hypothesis]
    Output: <captured-abs-ROOT>/<REPORT_DIR>/alpha_prosecutor.json
  ```

- **Phase 4 — Verdict:** the lead reads both outputs (and
  `<captured-abs-ROOT>/<REPORT_DIR>/investment_thesis.json` for the
  conditional CE's `max_downside`) and produces
  `<captured-abs-ROOT>/<REPORT_DIR>/alpha_verdict.json` per Phase 4 of
  `<captured-abs-ROOT>/prompts/evaluate-alpha.md` — hypothesis rating,
  evidence balance, forced pre-mortem (specific narrative with
  names/dates/numbers), actionable kill criteria (time-bound + measurable +
  data source), conditional valuation. Present verdict to user.

Record alpha state for Step 7's run_meta. Write
`<captured-abs-ROOT>/<REPORT_DIR>/.alpha_status.json` with shape:

```json
{
  "phase_1_ran": true,
  "candidates_found": 1,
  "user_selected": 1,
  "phases_completed": ["phase_1", "phase_2", "phase_3", "phase_4"],
  "verdict_rating": "moderate"
}
```

When Phase 2-4 is skipped (no candidates, the user chose 0, or no reply came),
with `skip_reason` naming which — `no_candidates`, `user_skipped` or
`no_reply`:

```json
{
  "phase_1_ran": true,
  "candidates_found": 0,
  "user_selected": null,
  "skip_reason": "no_candidates",
  "phases_completed": ["phase_1"],
  "verdict_rating": null
}
```

When the user selected a candidate but Phase 2 articulation revealed NO
testable hypothesis (the pseudo-alpha filter above — user could not name
a specific non-consensus disagreement, so Phase 3 was correctly NOT
spawned):

```json
{
  "phase_1_ran": true,
  "candidates_found": 2,
  "user_selected": 1,
  "phases_completed": ["phase_1", "phase_2"],
  "verdict_rating": null,
  "phase_2_outcome": "no_testable_hypothesis"
}
```

`phase_3` is absent from `phases_completed` in this case, so Step 7's
AGENTS_RUN composition correctly omits `alpha_advocate,alpha_prosecutor`
(they never ran). `verdict_rating` stays null — no verdict was produced.

### Step 7: Write run_meta thesis section + append thesis_summary.changelog.md

#### Cost accumulation

Each Task subagent call returns usage info with `total_tokens`. The
orchestrator accumulates these across all calls this run (classifier,
valuation, technical, events [if rerun], synthesis, alpha_scan [if Phase 1
was dispatched as a subagent], alpha_advocate + alpha_prosecutor [if Phase 3
ran]) plus wall time, and substitutes the
totals into the heredoc below. A total you did not observe is `null`, never
an estimate and never `0` (an estimate is an invented measurement): `tokens`
when any call returned no usage block, `duration_s` unless you noted the
Step 0 time yourself. The costs file is a run-scoped transient
dotfile under `$REPORT_DIR` — portable (native Windows has no /tmp) and
stable across step boundaries (a separate shell loses `$$`).

Compose `$AGENTS_RUN` from what ACTUALLY ran this run, not from the
decision kind alone:
- The **classifier** runs only when there was a prior events doc to diff
  against. Step 2 spawns it iff `CANONICAL_ANCHOR` is non-empty, and skips
  it on a first run / empty anchor / pre-delta artifact — so it must NOT be
  hardcoded into the list. Prepend it only when `canonical_anchor` (re-read
  from `.run_state.json`) is non-empty. Gate on the anchor (not the
  `.classifier_output.thesis.json` file) so a classifier that was invoked but
  failed to write valid output (Step 2's fail-open path) is still
  recorded — it ran and incurred cost, and agents_run is a write-only
  cost/audit trail.
- When events was **reused**, the events agent was NOT invoked, so it must
  NOT appear in the list.
- When alpha **Phase 1** was dispatched as a subagent (not run inline),
  append `alpha_scan` — set `ALPHA_SCAN_AGENT` below.
- When alpha **Phase 3** ran, append `alpha_advocate,alpha_prosecutor`
  (read `$REPORT_DIR/.alpha_status.json` written in Step 6.5 to know).

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
DECISION_KIND=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['decision_kind'])")
# canonical_anchor = Step 2's dispatch predicate, written ONCE at Step 2 into
# .run_state.json (structurally immune to later reassignment — the old
# "captured at Step 3, not reassigned since" reasoning is now enforced by the
# state file, whose canonical_anchor key has exactly one writer).
CANONICAL_ANCHOR=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['canonical_anchor'])")

COSTS_FILE="$REPORT_DIR/.delta_costs.json"
cat > "$COSTS_FILE" <<COSTS_JSON_EOF
{"tokens": <accumulated total_tokens>, "duration_s": <wall seconds since Step 0>}
COSTS_JSON_EOF

case "$DECISION_KIND" in
    reuse)  AGENTS_RUN="valuation,technical,synthesis" ;;
    rerun)  AGENTS_RUN="valuation,technical,events,synthesis" ;;
    *)      AGENTS_RUN="valuation,technical,events,synthesis" ;;
esac

# Prepend classifier ONLY if it was actually invoked (see prose above).
if [ -n "$CANONICAL_ANCHOR" ]; then
    AGENTS_RUN="classifier,${AGENTS_RUN}"
fi

ALPHA_SCAN_AGENT="<yes if Step 6.5 Phase 1 ran as a subagent, else no>"
if [ "$ALPHA_SCAN_AGENT" = "yes" ]; then
    AGENTS_RUN="${AGENTS_RUN},alpha_scan"
fi

# Append alpha Phase 3 agents if they ran
if [ -f "$REPORT_DIR/.alpha_status.json" ]; then
    PHASE_3_RAN=$("$PYBIN" -c "
import json
s = json.load(open('$REPORT_DIR/.alpha_status.json', encoding='utf-8'))
print('yes' if 'phase_3' in s.get('phases_completed', []) else 'no')
")
    if [ "$PHASE_3_RAN" = "yes" ]; then
        AGENTS_RUN="${AGENTS_RUN},alpha_advocate,alpha_prosecutor"
    fi
fi

"$PYBIN" -m scripts.delta.run_meta write \
  --run-dir "$REPORT_DIR" \
  --ticker "$TICKER" \
  --skill investment-thesis \
  --agents-run "$AGENTS_RUN" \
  --events-reuse-json "$REPORT_DIR/.events_reuse.json" \
  --cost-json "$COSTS_FILE"
```

Write the delta section, then append changelog. If the append gate below
fires, **STOP** — do not continue to Step 8: reporting a completed run whose
changelog was never written is the failure the gate exists to prevent.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_THESIS_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill investment-thesis)
TODAY_ET=$("$PYBIN" -c "from scripts.delta.calendar import session_et; print(session_et().isoformat())")
DELTA_FILE="$REPORT_DIR/.delta_section.md"
# clear_stale FIRST, then write. A FAILED append deliberately leaves this
# staging file in place, so a retry finds it NON-EMPTY — and the
# delete-restricted mount is documented to leave the TAIL of an over-written
# file behind, so `>` alone can leave yesterday's leftover prose hanging off
# today's delta section. This does not cost the operator the failed note:
# `> "$DELTA_FILE"` already rewrote the file from its first line on every
# re-run, so the recovery window was always "before you re-run this block",
# and the guard below says so.
"$PYBIN" -m scripts.clear_stale "$DELTA_FILE" || { echo "FATAL: could not clear the delta staging file $DELTA_FILE — a leftover tail would be appended to this run's changelog section." >&2; exit 1; }
printf '## Update %s (thesis)\n\n' "$TODAY_ET" > "$DELTA_FILE"
cat >> "$DELTA_FILE" <<'THESIS_DELTA_SECTION_EOF'
<substitute the one-paragraph delta_note the synthesis agent returned in
Step 6; on a first run (empty PRIOR_THESIS_DIR from Step 0) use "First
thesis run — no prior to diff" + the headline stance — QUOTED heredoc:
the delta note is free prose that may contain $ or backticks, which an
unquoted heredoc would silently expand>
THESIS_DELTA_SECTION_EOF

# Flag and path are two expansions: zsh does not split one expansion that
# holds both, so argparse would get "--prior /path" as ONE word. This form is
# two words in bash AND zsh.
"$PYBIN" -m scripts.delta.append_changelog \
  ${PRIOR_THESIS_DIR:+--prior} ${PRIOR_THESIS_DIR:+"$PRIOR_THESIS_DIR/thesis_summary.changelog.md"} \
  --current "$REPORT_DIR/thesis_summary.changelog.md" \
  --ticker "$TICKER" \
  --delta-section "$DELTA_FILE" \
  || { echo "FATAL: append_changelog failed — thesis_summary.changelog.md was NOT updated. The staging file at $DELTA_FILE is left in place (the clear below is skipped) — READ IT NOW if you need the delta note back: the re-run rewrites it from its first line, exactly as it always did. Fix what the error above names and re-run this block." >&2; exit 1; }

# Only past the gate: the changelog now holds this run's section, so the
# staging file is redundant. An unconditional clear here would destroy the
# only copy of a delta note the agent would otherwise have to reconstruct
# from memory, and leave the block exiting 0 over a failed append.
# `clear_stale`, not a bare `rm`: the Cowork FUSE mount refuses to delete an
# existing file, so the bare `rm` turned a SUCCEEDED append into a non-zero
# block (feedback 2026-08-31 monitor (5)). clear_stale empties what it cannot
# delete and still fails when it can do neither — which is why this line
# deliberately carries no `|| true`.
"$PYBIN" -m scripts.clear_stale "$DELTA_FILE" || { echo "FATAL: append_changelog SUCCEEDED but the staging file $DELTA_FILE could neither be deleted nor emptied — the changelog is correct; clean this path up by hand before the next run." >&2; exit 1; }
```

### Step 8: Report to user

Report: events reuse status, thesis conviction, ER/CE, link to
`<captured-abs-ROOT>/<REPORT_DIR>/thesis_summary.md` (absolute — the harness
Read tool does not follow the bash `cd`), AND alpha scan summary — candidates
found / phases completed / verdict rating if Phase 4 ran / path to
`<captured-abs-ROOT>/<REPORT_DIR>/alpha_scan.json` (plus `alpha_verdict.json`
if produced).
