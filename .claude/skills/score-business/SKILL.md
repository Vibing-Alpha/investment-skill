---
name: score-business
description: |
  Score a US stock's business quality (BQ). Use this skill whenever the user
  mentions a ticker symbol and wants to understand the company, even casually.
  Trigger phrases include "analyze TICKER", "score TICKER", "look at XXX",
  "what about this stock", "BQ analysis", "is this a good company",
  "tell me about TICKER", "research TICKER", or any request to evaluate whether
  a company is worth watching. Also trigger when the user pastes a ticker and
  asks "thoughts?" or similar short prompts.
  NOT for ETFs — a fund is detected and forwarded to /etf-thesis.
  NOT for buy/sell timing decisions,
  NOT for portfolio-level work (use portfolio).
user_invocable: true
---

# Score Business — Business Quality Assessment

Evaluate a company's intrinsic business quality across three dimensions:
fundamental strength, forward trajectory, and industry position.

This skill answers ONE question: **Is this business worth watching?**
It does NOT answer: "Should I buy now?" or "What price to pay?" — those
belong to the timing/portfolio layer.

## Repo-root prelude (fresh-shell — run first)

Every Bash block in this skill may run in a **fresh shell with an ephemeral cwd**
(Cowork): variables `export`ed in one block do NOT survive into the next, and the
harness Read tool does NOT follow a bash `cd`. So the repo root is resolved exactly
ONCE, here. `<TICKER>` below is likewise substituted by you into EACH block (never
carried as a shell variable across blocks); each block re-runs the idempotent
`allocate-bq-run` (current run dir) / `find-latest-prior` (prior run dir) to
re-derive its dirs; and the one piece of COMPUTED cross-step state — the tier —
lives in the run-scoped state file `$REPORT_DIR/.run_state.json`, written once in
Step 2 and re-read by every later block.

Run this block first and **CAPTURE the `STOCK_V7_ROOT=...` value it prints**. Substitute
that absolute path for the literal `<captured-abs-ROOT>` in every later Bash block, every
harness Read path, and every subagent-dispatch path in this skill. If this block exits
non-zero (multiple candidate roots, or no repo found), show its stderr to the user and
**STOP** — run nothing else.

If it prints a `stock-v7: WARNING — version skew` line, relay that warning to the user verbatim and continue — it is advisory only (the installed plugin and the clone are at different versions; it tells the user which half to update), never a stop. When it says `plugin STALE`, the body you are running is older than the scripts: Read the clone's `.claude/skills/score-business/SKILL.md` and follow it for the remaining steps.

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

## Output

- `bq_analysis.json` — Complete BQ analysis with all dimension scores,
  evidence, and synthesis (the canonical machine output, self-contained)
- `summary.md` — One-page human-readable summary (in output_language)

Intermediate files (in `scores/`) are working artifacts kept for traceability.

## Scripts Available

Every Bash block below first `cd`s to the captured root and runs scripts via
`"$PYBIN" -m scripts.<module>` (venv-or-python3 indirection).

| Script | Purpose | CLI |
|--------|---------|-----|
| `scripts.delta.resolver` | Locate prior runs / allocate today's run dir | `find-latest-prior` / `allocate-bq-run` |
| `scripts.delta.run_meta` | Write per-run audit state | `write` subcommand |
| `scripts.delta.append_changelog` | Append delta section to summary.changelog.md | CLI |
| `scripts.fetch` | Fetch data (12 categories, with `--categories` + `--tier-decided` gating) | `-t TICKER -o DIR [--categories ...] [--news-limit N] --tier-decided {probe,full,partial,no_op}` |
| `scripts.indicators` | MACD/BB/ATR/RSI/Volume | `--price-json PATH --output PATH` |
| `scripts.assemble` | Assemble bq_analysis.json (with --tier-context-json + tier validation) | `--report-dir DIR --tier-context-json PATH` |

Data sources (called internally by fetch):
- Financial Datasets API (primary) — requires `FINANCIAL_DATASETS_API_KEY` in `.env`
- Yahoo Finance v8 (price data, yfinance fallback)
- FMP (filing metadata) — requires `FMP_API_KEY` in `.env`
- SEC EDGAR (direct filing download)
- Finnhub (news fallback) — optional `FINNHUB_API_KEY` in `.env`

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
  the shortcut this check exists to remove. A verdict with
  `code: unauthorized` means the key is missing, or the provider refused the
  key or its plan (HTTP 401/402/403): tell the user to check that provider's
  key in `.env` (e.g. `FMP_API_KEY`) and its plan — a configuration fault,
  not a property of the ticker.

## Execution (delta-era)

### Step 0: Resolve prior, allocate today's run dir

**Validate the ticker symbol before anything else.** `$TICKER` and
values derived from it ($REPORT_DIR, $PRIOR_DIR) are interpolated into
`"$PYBIN" -c '...'` snippets in later steps. An unsanitized ticker
containing quotes / path separators / shell metacharacters could
escape the single-quoted snippet and execute arbitrary Python/shell.
Restrict to the actual US ticker vocabulary (letters + dot, 1-10 chars).
If this block exits non-zero (invalid ticker), STOP and tell the user.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"   # agent-substituted (e.g. AAPL) — substituted into every block, never exported across them
echo "$TICKER" | grep -Eq '^[A-Z][A-Z0-9.-]{0,9}$' \
  || { echo "FATAL: invalid ticker format: '$TICKER' (expected [A-Z][A-Z0-9.-]{0,9})" >&2; exit 1; }

REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
# find-latest-prior excludes today's ET dir by default (safe-by-construction
# guard against same-day self-comparison). No extra flags needed.
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
printf 'REPORT_DIR=%s\nPRIOR_DIR=%s\n' "$REPORT_DIR" "$PRIOR_DIR"
```

Note the printed `REPORT_DIR` (relative to the repo root) and `PRIOR_DIR`
(possibly empty = first-time run). Later blocks RE-RUN the same idempotent
commands rather than relying on these variables; you use the printed values
for (1) the first-time-run branch in Step 2 and (2) composing absolute
subagent-dispatch paths as `<captured-abs-ROOT>/<REPORT_DIR>/...`.

Read `<captured-abs-ROOT>/strategy.yaml` for user preferences (output_language,
scoring weights). `output_language` governs `summary.md` and the changelog
section only; every JSON artifact, and every string in it, is English
(`.claude/rules/language.md`) — do not pass the language to the dimension
agents. If `strategy.yaml` does not exist, use defaults:
output_language=zh-CN, weights fundamental=0.35/forward=0.35/industry=0.30.

### Step 1: Probe fetch (subset)

Fetch the probe-relevant categories only. News uses `--news-limit 10`
(Financial Datasets API's per-call ceiling; fetch.py clamps larger
values with a warning) which is enough articles for the materiality
classifier to judge.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -m scripts.fetch -t "$TICKER" -o "$REPORT_DIR/data/" \
  --categories 01_price_data,02_financial_data,03_company_news,04_insider_data,06_analyst_estimates,07_earnings,09_macro_rates \
  --news-limit 10 \
  --tier-decided probe
```

If any block in this step exits non-zero, **STOP** and surface the error. A failed path resolution in particular must not be worked around: the paths below would be built from an empty variable, and a run written outside its dated directory is one the delta layer can never find again.

### Step 2: Classifier + tier decision

The decided tier is the run's ONE piece of computed cross-step state: this step
persists it to `$REPORT_DIR/.run_state.json`, and Steps 4/4.5/5/6 re-read it
from there (fresh shells lose variables). If either block below exits non-zero,
STOP and surface the error.

**If `PRIOR_DIR` is empty (first-time run):** skip the classifier and force
tier=full — record it:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -c "
import json, pathlib
pathlib.Path('$REPORT_DIR/.run_state.json').write_text(
    json.dumps({'tier': 'full'}, indent=2), encoding='utf-8')
print('TIER=full')
"
```

**Otherwise**: first clear any stale same-session classifier artifact. Its
own block — this shell inherits nothing from the last one:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/.classifier_output.json" || exit 1
```

(cold-round 7: the session
dir is reused, and if the classifier subagent fails to write, an earlier
same-session output would silently drive the tier; with the file cleared,
a missed write reads as classifier-absent → the tier decision fail-opens
conservatively instead). Then spawn a subagent with
`<captured-abs-ROOT>/prompts/delta/classify-news.md`
as its instructions, passing articles from
`<captured-abs-ROOT>/<REPORT_DIR>/data/03_company_news.json` with
`since_date = <prior run's et_trading_day>` and `session_date = <the run's session_et date as ISO `YYYY-MM-DD` — the run DIRECTORY spells that same session without separators, so a directory `<YYYYMMDD>` becomes `<YYYY>-<MM>-<DD>`; NOT the calendar date>` and `fetch_timestamp = <the `validated_at` string from `<REPORT_DIR>/data/00_validation.json` — the classifier cannot see the fetch time, the news file carries only `{company, news}`>`. `session_date` is what `fetch_timestamp_today` is judged against: a calendar comparison is false on every non-trading day and fail-opened the gate for a batch with no new article in it (2026-08-29). The rubric is at
`<captured-abs-ROOT>/.claude/rules/delta-materiality.md`. Instruct it to WRITE its
output to `<captured-abs-ROOT>/<REPORT_DIR>/.classifier_output.json` — substitute
the concrete absolute path into the dispatch prompt (the subagent inherits neither
this shell's variables nor its cwd; `.json` writes are allowed for subagents).

Then decide the BQ tier via the dedicated CLI subcommand. The script
internally calls `build_bq_tier_inputs` (centralizes fail-open reads +
3-condition classifier health check) then `decide_bq_tier`:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
TIER=$("$PYBIN" -m scripts.delta.probe decide-bq-tier \
  --report-dir "$REPORT_DIR" \
  --prior-dir "$PRIOR_DIR" \
  --classifier-output "$REPORT_DIR/.classifier_output.json")

# Validate capture (guards against silent empty-string propagation)
case "$TIER" in
    full|partial|no_op) ;;
    *) echo "FATAL: decide_bq_tier returned unexpected value: '$TIER'" >&2; exit 1 ;;
esac

# Persist the tier into the run-scoped state file for later fresh-shell blocks.
"$PYBIN" -c "
import json, pathlib
pathlib.Path('$REPORT_DIR/.run_state.json').write_text(
    json.dumps({'tier': '$TIER'}, indent=2), encoding='utf-8')
"
printf 'TIER=%s\n' "$TIER"
```

### Step 3: Tier-specific fetch + agents

> If any Bash block in this step exits non-zero — including the validation
> merge (`FATAL: validation merge failed`) — show its stderr to the user and
> **STOP**: proceeding past a failed merge would let later steps consume a
> phase-2 file whose SKIPPED stubs erased the phase-1 degradation record.
>
> **ONE named exemption, and it is narrow: a ticker that simply has no 10-K.**
> `scripts.fetch` maps a top-level `INCOMPLETE` to exit 1, and a company with
> no 10-K on file (a recent listing — SPCX) is INCOMPLETE on every run
> forever. Read literally, the rule above makes such a ticker permanently
> unanalysable; in practice every past run ignored the rule here, which is
> worse than not having it. So proceed — and say so to the user — **only when
> all five hold**, checked against `$REPORT_DIR/data/00_validation.json`:
> 1. the fetch's OWN stderr, which you have above, ends in its
>    `VALIDATION COMPLETE` / `Final Status: INCOMPLETE` summary — the fetch
>    prints that only after writing `00_validation.json`, so it is the one
>    proof available that the file on disk is THIS invocation's. Do not
>    substitute the artifact's `validated_at`: it is a bare wall-clock stamp
>    with no run id, so "recent" and "this run" are different claims and a
>    fetch that died earlier leaves a PRIOR file that reads just as fresh;
> 2. its top-level `status` is `INCOMPLETE` — never `FAILED` and never
>    `CIRCUIT_BREAKER`. Both of those are written to disk too and exit
>    non-zero, so file existence alone would wave a real outage through: a
>    `CIRCUIT_BREAKER` is stale price data, and `FAILED` means a CRITICAL
>    category (price / metrics / financials / filing) genuinely failed;
> 3. no category is `FAILED`, `INCOMPLETE` or `CIRCUIT_BREAKER` except `filing` and
>    `segmented_revenues`. `PARTIAL` and `WARNING` do NOT block — `scripts.fetch`
>    maps neither to a non-zero exit, so neither is what made this run
>    INCOMPLETE. (Non-blocking is not the same as harmless: MRAAY's
>    `financials: PARTIAL` carries "rows mix currencies and the repair could
>    not establish a safe conversion". Let it past this gate, then carry the
>    degradation into what you report.) An earlier draft demanded `filing` be
>    the only non-`PASSED` category, which no ticker has ever satisfied —
>    `earnings` is `PARTIAL` in 41 of the 42 stored runs (it is served by the
>    FMP fallback) and `eps_validation` is non-`PASSED` in 35 — so the
>    exemption named a ticker it could never admit and every past run simply
>    ignored it. `segmented_revenues` is here as a second PERMITTED absence,
>    NOT as proven collateral: an earlier draft claimed the segment tables
>    live in the annual report so its absence follows, and the corpus refutes
>    that both ways — `TSEM/20260807` has a healthy 10-K WITH
>    `segmented_revenues: FAILED/not_found`, and `COHR/20260813` has no 10-K
>    with `segmented_revenues: PASSED`. Of the 6 stored no-10-K runs only 3
>    carry a segment `not_found`. It is permitted because it is a
>    non-critical category whose absence is benign, not because the filing
>    caused it; and
> 4. EACH category named in 3 that is present and blocking carries
>    `error_code: "not_found"` — the data does not exist, as opposed to the
>    fetch for it having broken. This is the weight-bearing half: `filing`
>    also fails `upstream_error` (COHR) and `segmented_revenues` also fails
>    `http_status`, and both of those are real faults that must STOP; and
> 5. the evidence is actually THERE AND READABLE: each of the four critical
>    categories (`price`, `metrics`, `financials`, `filing`) is present in
>    `categories` as an object carrying a status you recognise (`PASSED`,
>    `PARTIAL`, `WARNING`, `SKIPPED`, `FAILED`, `INCOMPLETE`, `CIRCUIT_BREAKER` —
>    the last is set on `price` by the freshness check and means STALE PRICE DATA;
>    it blocks under 3 exactly as condition 2 bars it at the top level, and it is
>    listed here so a run carrying one is refused AS a circuit breaker rather than
>    mislabelled corrupt evidence), and `filing` is
>    itself `INCOMPLETE`/`not_found`. A record that is `{}`, `null`, not an
>    object, or carries a status outside that list is UNKNOWN evidence, and
>    unknown STOPS — conditions 3 and 4 would otherwise wave it through, since
>    a statusless record is neither `FAILED` nor `INCOMPLETE`. This is not
>    hypothetical: `validation_merge.is_live_entry` names the statusless `{}`
>    as corruption ("fetch.py writes a status into every entry ... letting a
>    corrupt phase-2 stub REPLACE a real phase-1 failure record"), and the merge
>    can emit that stub into the very file you are reading. The rule this
>    replaced rejected all of those shapes, so admitting them would make this
>    exemption strictly more permissive about corrupt data than what it
>    replaced. Conditions 3 and 4 inspect
>    only the records that are PRESENT, so on a truncated or empty map they
>    are vacuously true — and `scripts.fetch` derives top-level `INCOMPLETE`
>    for exactly that case ("a MISSING critical category must not
>    vacuous-pass"). Without this clause the exemption re-opens at your layer
>    the hole the producer closed, and admits a run whose `filing` is
>    `PASSED` — i.e. one where something else entirely went wrong. Note also
>    that `not_found` on `filing` does not by itself prove the company has no
>    10-K: MRAAY (a foreign OTC ADR whose whole feed 400s) records
>    `filing: FAILED/not_found` while genuinely having filings. Condition 2
>    catches that one because its top level is `FAILED` — so if the other
>    categories look like a feed outage rather than one absent document, STOP
>    regardless.
>
> Anything else: **STOP**. Report which category and which `error_code`.
> An `unauthorized` code means the key is missing, or the provider refused
> the key or its plan: name the provider and point the user at its key in
> `.env` and its plan.
> (The underlying exit-code semantics — benign absence vs real fault — are
> not split in `scripts.fetch` yet; `historical_multiples` / `extract_fcf`
> already do it and are the model when they are.)

**If `no_op`:** copy remaining categories + prior scores + prior dimensions from the prior run. Skip dim agents.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
"$PYBIN" -c "
from scripts.delta.copy_data import copy_data_categories, copy_dimension_scores
from pathlib import Path
# Copy data files that weren't fetched in probe
copy_data_categories(
    src_dir=Path('$PRIOR_DIR/data'), dst_dir=Path('$REPORT_DIR/data'),
    categories=['05_filing_*', '08_institutional', 'adr_profile'],
)
# Copy all three dim scores with provenance stamp. source_date is a
# FALLBACK, used only when the source score carries none of its own — a
# chained no_op keeps the ORIGINAL vintage, so it is NOT what lands on disk.
# Print what was actually written and use THAT in Step 5's
# component_provenance (feedback 2026-08-31 monitor 6: BE's prior dir is
# 20260828 while its scores carry 2026-08-27).
import json as _json
print('SOURCE_DATES=' + _json.dumps(copy_dimension_scores(
    src_dir=Path('$PRIOR_DIR/scores'), dst_dir=Path('$REPORT_DIR/scores'),
    dimensions=['fundamental', 'forward', 'industry'],
    source_date='<prior ET date>',
)['source_dates'], default=str))
"
```

**If `partial`:** fetch `05_filing_summary`; copy `fundamental` dim; spawn forward + industry score agents.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)

# Save phase 1's validation before phase 2 fetch (merged right below).
# clear_stale FIRST, then copy: the `rm -f … || true` at the end of the
# previous run is best-effort, so on a delete-restricted mount a leftover
# survives — and that mount is also documented to leave the TAIL of an
# over-written file in place, which would make this `cp` produce a
# corrupt phase-1 JSON. clear_stale empties it to zero bytes first.
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/.validation_phase1.json" || exit 1
cp "$REPORT_DIR/data/00_validation.json" "$REPORT_DIR/.validation_phase1.json"

"$PYBIN" -m scripts.fetch -t "$TICKER" -o "$REPORT_DIR/data/" \
  --categories 05_filing_summary,08_institutional \
  --tier-decided partial
FETCH_RC=$?   # capture IMMEDIATELY: any command below overwrites $?. Gated at the END of this block.

# Merge the two-phase validation IMMEDIATELY (probe-2 C1 — previously this
# ran as Step 4.5 AFTER the synthesis agent, so synthesis read the
# phase-2-SKIPPED-stubbed file and mislabeled clean phase-1 data as
# SKIPPED/PARTIAL in its freshness narrative). Merging here means
# 00_validation.json is whole before ANY agent runs. Exit-gated with ||
# (forty-sixth cold round): set -e is INERT in interactive harness shells.
"$PYBIN" -m scripts.score_business.validation_merge \
    --phase1 "$REPORT_DIR/.validation_phase1.json" \
    --phase2 "$REPORT_DIR/data/00_validation.json" \
    || { echo "FATAL: validation merge failed — phase-1 degradation would be lost" >&2; exit 1; }
rm -f "$REPORT_DIR/.validation_phase1.json" 2>/dev/null || true   # best-effort, quiet: a delete-restricted mount (Cowork FUSE) returns EPERM for an existing file; the merge marker written into 00_validation.json is the evidence, not this file's absence

# Copy fundamental dim from prior
"$PYBIN" -c "
from scripts.delta.copy_data import copy_dimension_scores
from pathlib import Path
# source_date is a FALLBACK, not a setter - print what was written and use
# THAT in Step 5's component_provenance (feedback 2026-08-31 monitor 6).
# No backticks in ANY inline -c comment: the shell runs them as a command
# substitution before python sees the script (measured: 'source_date: command
# not found' on stderr). Pinned by tests/test_skill_inline_python_quoting.py —
# the first fix corrected this block and missed its sibling above and one in
# portfolio/SKILL.md, so the rule is a lint, not a note.
import json as _json
print('SOURCE_DATES=' + _json.dumps(copy_dimension_scores(
    src_dir=Path('$PRIOR_DIR/scores'), dst_dir=Path('$REPORT_DIR/scores'),
    dimensions=['fundamental'], source_date='<prior ET date>',
)['source_dates'], default=str))
" || { echo "FATAL: copy_dimension_scores failed — the fundamental dimension would be missing or stale for a partial run" >&2; exit 1; }

# Spawn forward + industry agents (see below)

# Report the FETCH's exit status as the BLOCK's — LAST, so everything above still ran.
# `scripts.fetch` maps a top-level FAILED/INCOMPLETE to exit 1 (ISS-119), and Step 3's
# opening rule keys the STOP on the BLOCK's status. Before this gate the fetch sat
# mid-block with nothing reading `$?`, so the trailing command's 0 masked it: the STOP
# never fired and Step 3's named exemption was unreachable no matter how it was worded.
# Placed at the END, not at the fetch, on purpose — the merge and the work below it
# must still run, so that if the exemption DOES apply you proceed with a complete run
# directory instead of re-running the step. `set -e` is INERT in interactive harness
# shells, which is why this is explicit.
#
# BECAUSE it sits last, every command between the fetch and here carries its OWN
# `|| exit`: this line's 0 is now the block's status, so an ungated failure below the
# fetch would be masked by it. Measured across bash/sh/dash: the trailing command
# exiting 7 gave the block 7 before this gate existed and 0 after — trading a swallowed
# fetch failure for a swallowed indicators failure is not a fix. The exemption applies
# to the FETCH only; anything else that fails must still STOP.
[ "$FETCH_RC" -eq 0 ] || { echo "FATAL: scripts.fetch exited $FETCH_RC — read its Final Status summary above, then apply Step 3's named exemption (ALL FIVE conditions, against the MERGED 00_validation.json) before continuing. If any condition fails, STOP." >&2; exit "$FETCH_RC"; }

```

**If `full`:** fetch all remaining categories; run indicators; spawn fundamental + forward + industry agents.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }

# clear_stale FIRST, then copy: the `rm -f … || true` at the end of the
# previous run is best-effort, so on a delete-restricted mount a leftover
# survives — and that mount is also documented to leave the TAIL of an
# over-written file in place, which would make this `cp` produce a
# corrupt phase-1 JSON. clear_stale empties it to zero bytes first.
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/.validation_phase1.json" || exit 1
cp "$REPORT_DIR/data/00_validation.json" "$REPORT_DIR/.validation_phase1.json"

"$PYBIN" -m scripts.fetch -t "$TICKER" -o "$REPORT_DIR/data/" \
  --categories 05_filing_summary,08_institutional \
  --tier-decided full
FETCH_RC=$?   # capture IMMEDIATELY: any command below overwrites $?. Gated at the END of this block.

# Merge the two-phase validation IMMEDIATELY (probe-2 C1 — previously this
# ran as Step 4.5 AFTER the synthesis agent, so synthesis read the
# phase-2-SKIPPED-stubbed file and mislabeled clean phase-1 data as
# SKIPPED/PARTIAL in its freshness narrative). Merging here means
# 00_validation.json is whole before ANY agent runs. Exit-gated with ||
# (forty-sixth cold round): set -e is INERT in interactive harness shells.
"$PYBIN" -m scripts.score_business.validation_merge \
    --phase1 "$REPORT_DIR/.validation_phase1.json" \
    --phase2 "$REPORT_DIR/data/00_validation.json" \
    || { echo "FATAL: validation merge failed — phase-1 degradation would be lost" >&2; exit 1; }
rm -f "$REPORT_DIR/.validation_phase1.json" 2>/dev/null || true   # best-effort, quiet: a delete-restricted mount (Cowork FUSE) returns EPERM for an existing file; the merge marker written into 00_validation.json is the evidence, not this file's absence

"$PYBIN" -m scripts.indicators --price-json "$REPORT_DIR/data/01_price_data.json" \
  --output "$REPORT_DIR/data/indicators.json" \
  || { echo "FATAL: scripts.indicators failed — indicators.json has no downstream existence gate, and evaluate-technical / portfolio-decide read it for run-day timing" >&2; exit 1; }


# Report the FETCH's exit status as the BLOCK's — LAST, so everything above still ran.
# `scripts.fetch` maps a top-level FAILED/INCOMPLETE to exit 1 (ISS-119), and Step 3's
# opening rule keys the STOP on the BLOCK's status. Before this gate the fetch sat
# mid-block with nothing reading `$?`, so the trailing command's 0 masked it: the STOP
# never fired and Step 3's named exemption was unreachable no matter how it was worded.
# Placed at the END, not at the fetch, on purpose — the merge and the work below it
# must still run, so that if the exemption DOES apply you proceed with a complete run
# directory instead of re-running the step. `set -e` is INERT in interactive harness
# shells, which is why this is explicit.
#
# BECAUSE it sits last, every command between the fetch and here carries its OWN
# `|| exit`: this line's 0 is now the block's status, so an ungated failure below the
# fetch would be masked by it. Measured across bash/sh/dash: the trailing command
# exiting 7 gave the block 7 before this gate existed and 0 after — trading a swallowed
# fetch failure for a swallowed indicators failure is not a fix. The exemption applies
# to the FETCH only; anything else that fails must still STOP.
[ "$FETCH_RC" -eq 0 ] || { echo "FATAL: scripts.fetch exited $FETCH_RC — read its Final Status summary above, then apply Step 3's named exemption (ALL FIVE conditions, against the MERGED 00_validation.json) before continuing. If any condition fails, STOP." >&2; exit "$FETCH_RC"; }

# Spawn all three agents (see below)
```

#### Agent dispatch (full + partial only)

First clear exactly the score files THIS tier will regenerate fresh — the
session dir is reused, and a stale parseable file from an earlier
same-session invocation would otherwise pass every non-empty gate if an
agent fails to write (cold-round 7). Clear ONLY the fresh-dispatch set:
on `partial`, `fundamental.json` is NOT cleared (it arrives via
`copy_dimension_scores`, whose fresh-destination guard must keep a
same-session fresh score in preference to yesterday's copy).

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
# full tier: also clear fundamental.json (Agent A regenerates it).
# partial tier: clear forward/industry only.
# TIER is READ FROM DISK, never substituted: `[ "<TIER>" != "full" ]` is TRUE
# for an empty or unsubstituted placeholder, so a full-tier run would have
# silently kept yesterday's fundamental.json and let a missed Agent-A write
# pass every non-empty gate (codex review 2026-08-29).
TIER=$("$PYBIN" -c "
import json, pathlib, sys
sys.stdout.reconfigure(encoding='utf-8')
print(json.loads(pathlib.Path('$REPORT_DIR/.run_state.json').read_text(encoding='utf-8'))['tier'])
") || { echo "FATAL: cannot read the decided tier from $REPORT_DIR/.run_state.json" >&2; exit 1; }
case "$TIER" in
  full|partial) ;;
  *) echo "FATAL: unexpected tier '$TIER' in .run_state.json" >&2; exit 1 ;;
esac
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/scores/forward.json" "$REPORT_DIR/scores/industry.json" \
  || exit 1
[ "$TIER" != "full" ] || "$PYBIN" -m scripts.clear_stale "$REPORT_DIR/scores/fundamental.json" || exit 1
```

(The tier is re-read from `$REPORT_DIR/.run_state.json` inside the block —
Step 2 persists it there precisely so later fresh shells do not depend on a
substituted literal. This block belongs to the full/partial branch only; on
no_op the score files are owned by the copy guards.)

Spawn agents in parallel:

```
Agent A (full only): <captured-abs-ROOT>/prompts/score-fundamental.md → <captured-abs-ROOT>/<REPORT_DIR>/scores/fundamental.json
Agent B: <captured-abs-ROOT>/prompts/score-forward.md → <captured-abs-ROOT>/<REPORT_DIR>/scores/forward.json
Agent C: <captured-abs-ROOT>/prompts/score-industry.md → <captured-abs-ROOT>/<REPORT_DIR>/scores/industry.json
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
Agent inputs, read from `<captured-abs-ROOT>/<REPORT_DIR>/data/`:

| Agent | Data files |
|---|---|
| A `score-fundamental.md` | `02_financial_data.json`, `05_filing_*.md`, `06_analyst_estimates.json`, `07_earnings.json` |
| B `score-forward.md` | `02_financial_data.json`, `03_company_news.json`, `04_insider_data.json`, `05_filing_summary.json`, `05_filing_*.md`, `06_analyst_estimates.json`, `07_earnings.json` + WebSearch |
| C `score-industry.md` | `02_financial_data.json`, `03_company_news.json`, `05_filing_*.md` + WebSearch |

Each dispatch prompt also gives `today_et`, today's US Eastern date — print it
from `<captured-abs-ROOT>`, after the `PYBIN=` line every block here starts with:
`"$PYBIN" -c "from scripts.delta.calendar import today_et; print(today_et().isoformat())"`
(score-forward drops events that ended before it; the agent's own clock may not be ET).

`05_filing_*.md` means every filing extract the fetch wrote (10-K Items 1 /
1A / 7, 10-Q Item 2, the revenue notes); a missing one is simply absent.
`08_institutional.json` and `09_macro_rates.json` are fetched but no BQ
prompt reads them, so their status never changes a BQ score. Follow this
input list verbatim — do NOT add `00_validation.json` (the dimension agents' input contract is
deliberately data-only; validation state is the synthesis agent's read, and
the two-phase merge in Step 3 already ran so the file is whole).

**A dispatch refused at the concurrent-subagent limit is not "no dispatch"**:
the tool exists. Keep every agent the tool accepted; wait for one of this
run's agents to finish, then dispatch again ONLY the refused ones — a second
agent on an accepted dimension would write the same score file. If none of
this run's agents is running to wait on, or the refusal persists, STOP and
tell the user. Never score inline because of
it — that gives up the dimensions' independence for a transient condition.

**If this host has no sub-agent dispatch** (the skill was itself invoked
from inside an agent context, so there is no Task tool), do NOT abandon the
run and do NOT improvise a different output path. Execute SERIALLY in this
context, one at a time, exactly the agents this tier would have dispatched
— and no others:

| Step | With dispatch | Serial fallback |
|---|---|---|
| 2 classifier | subagent, iff `PRIOR_DIR` non-empty | run the same prompt inline, same output file |
| 3 dimensions | A (full only) + B + C | the SAME set — on `partial` that is B and C ONLY. Writing `fundamental.json` on a partial run would overwrite the score Step 3 just copied, while `AGENTS_RUN` still records `forward,industry,synthesis` — the artifact and its provenance would disagree |
| 4 synthesis | subagent | run the same prompt inline, writing the same files (its markdown still goes through the Bash heredoc, per the note in Step 4) |

Each reads the same inputs and writes the same paths as the dispatched
form. Say so in the Step 8 report: the dimensions were scored in one
context, so they are not independent — a judgment formed while reading
`fundamental` can colour `forward` and `industry`, which parallel dispatch
prevents. Everything downstream (assemble, the contract gate, the WebSearch
binding check) is unchanged.

Do not try to background these steps either. On at least one host
(`device_bash`), a backgrounded process is reaped the moment the tool call
returns — `nohup … &` and `setsid nohup … &` both leave no process and an
empty log, so a failure is invisible. Every step here is seconds-scale
(probe fetch ~20s, phase-2 fetch ~11s, indicators <1s, macro ~6s); run them
in the foreground.

The forward + industry agents MUST have WebSearch access — their prompts
carry a fail-closed preflight (one real WebSearch call before any
analysis; host lacks the tool → the agent reports
`cannot complete: host lacks WebSearch`). If either agent reports that,
STOP the run — never let a dim be scored from model memory. All agents
must emit WebSearch citations in the bound form
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`; `scripts.assemble`
strict-validates the fresh dims and fail-closes on unbound tags.

### Step 4: Synthesis (with tier_context)

Write tier_context.yaml:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
TIER=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['tier'])")
case "$TIER" in
  full|partial|no_op) ;;
  *) echo "FATAL: unexpected tier '$TIER' in .run_state.json" >&2; exit 1 ;;
esac
# A serializer writes it, never a shell heredoc: the classifier's
# headlines are external news text.
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/.tier_context.yaml" || exit 1
"$PYBIN" -m scripts.delta.tier_context "$REPORT_DIR" "$TIER" "$PRIOR_DIR" "$TICKER" || exit 1
```

The YAML is written by a serializer, so a headline reaches synthesis as
quoted text. On a first run the low-signal fields are `0` and `[]`. On a rerun
without a usable, healthy classifier output they are `null` (unknown, not zero);
`no_op` cannot happen then, and the block stops if it does. It also stops
unless all three dimension scores are valid: the `bq_analysis.json` loader refuses fewer.

Before spawning, clear THIS run's synthesis outputs (EVERY tier — the
synthesis regenerates both files each run, incl. no_op light mode). The
session dir is reused: a stale parseable pair from an earlier same-session
invocation would pass the non-empty gates below even if the synthesis
agent fails to write (cold-round 7). `prior_synthesis_path` (the no_op
light-mode input) points at the PRIOR run's dir, never at these files:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -m scripts.clear_stale "$REPORT_DIR/synthesis.json" "$REPORT_DIR/summary.md" || exit 1
```

Spawn the synthesis agent with `<captured-abs-ROOT>/prompts/score-synthesize.md`
and the absolute path of `.tier_context.yaml` — it is the `tier_context` the
prompt reads.
On no_op, the agent reads `prior_synthesis_path` and copies most fields
verbatim. On every tier it emits an English `delta_note`, which Step 6 puts
into the changelog. Output:
`<captured-abs-ROOT>/<REPORT_DIR>/synthesis.json` +
`<captured-abs-ROOT>/<REPORT_DIR>/summary.md`.

> **Dispatch note (`.claude/rules/skill-architecture.md` #8):** the harness
> blocks subagent `.md` writes via the Write tool. Instruct the synthesis
> agent to write `summary.md` via a Bash heredoc with a content-unique quoted
> delimiter
> (`cat > "<captured-abs-ROOT>/reports/<TICKER>/<DATE>/summary.md" <<'SUMMARY_MD_EOF' … SUMMARY_MD_EOF`,
> UTF-8; NOT a bare `EOF`/`MD` — collision truncates) — `synthesis.json` writes
> fine via the Write tool. Substitute the ACTUAL ABSOLUTE path into the
> dispatch prompt — the subagent's Bash shell has no `$REPORT_DIR` and its cwd
> is ephemeral, so a relative `reports/…` path would land in the wrong place.

Hard-gate the synthesis deliverables before proceeding (mirrors
investment-thesis Step 6): a Bash-heredoc write can leave the file
missing/empty (wrong path, heredoc not run), and `summary.md` is what Step 8
links + the changelog distils, so it must fail-closed here, not surface later.
(The gate catches missing/empty only; a mid-file delimiter collision is
prevented by the content-unique sentinel above, not by this gate.) If the gate
exits non-zero, re-dispatch the synthesis agent ONCE; if it fails again, STOP
and surface the failure.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
[ -s "$REPORT_DIR/summary.md" ] \
  || { echo "FATAL: synthesis produced no summary.md — re-dispatch synthesis agent" >&2; exit 1; }
[ -s "$REPORT_DIR/synthesis.json" ] \
  || { echo "FATAL: synthesis produced no synthesis.json — re-dispatch synthesis agent" >&2; exit 1; }
```

### Step 4.5: Merge two-phase validation — MOVED to Step 3

The two-phase merge now runs at the END of Step 3, immediately after the
phase-2 fetch (probe-2 C1: it previously ran here — AFTER the synthesis
agent had already read the phase-2-stubbed 00_validation.json and
mislabeled clean phase-1 categories as SKIPPED in its freshness
narrative).

One thing to CHECK, and only on the `full` / `partial` branches (on `no_op`
no phase 2 ran, so there is no merge to prove). `two_phase_merged` is written
by `scripts.score_business.validation_merge` and by nothing else, so its
presence proves the merge ran over THIS file. The tier is re-read from disk,
not substituted:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
"$PYBIN" -c "
import json, pathlib, sys
sys.stdout.reconfigure(encoding='utf-8')
rd = pathlib.Path('$REPORT_DIR')
tier = json.loads((rd / '.run_state.json').read_text(encoding='utf-8'))['tier']
if tier == 'no_op':
    print('SKIP: no_op ran no phase 2'); raise SystemExit(0)
v = json.loads((rd / 'data' / '00_validation.json').read_text(encoding='utf-8'))
if v.get('two_phase_merged') is not True:
    print('two_phase_merged absent', file=sys.stderr); raise SystemExit(1)
print('OK: two-phase merge recorded')
" || { echo "FATAL: Step 3's two-phase validation merge did not run over this run's 00_validation.json — re-run the Step 3 merge block before assembling; if it is still absent, STOP." >&2; exit 1; }
```

Do NOT judge this by whether `$REPORT_DIR/.validation_phase1.json` is
gone. Its deletion is best-effort: a delete-restricted mount (Cowork
FUSE) returns `Operation not permitted` for an existing file, so a
leftover there means the host refused an `rm`, not that the merge was
skipped — reading absence as evidence made this a permanent STOP on that
host while the merge had in fact succeeded (feedback 2026-08-29).

### Step 5: Assemble

Rewrite 00_validation.tier_decided from "probe" to the terminal TIER
(needed on no_op, where no phase 2 ran). Write transient tier_context.json
and invoke assembler. If the assembler or the schema gate exits non-zero,
STOP and surface the error — do not proceed with a partial artifact.

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
TIER=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['tier'])")

# 1) Rewrite 00_validation.tier_decided to terminal tier
"$PYBIN" -c "
import json, pathlib
p = pathlib.Path('$REPORT_DIR/data/00_validation.json')
v = json.loads(p.read_text(encoding='utf-8'))
v['tier_decided'] = '$TIER'
p.write_text(json.dumps(v, indent=2, ensure_ascii=False), encoding='utf-8')
"

# 2) Write tier-context-json (transient)
TIER_CONTEXT_JSON="$REPORT_DIR/.tier_context.json"
cat > "$TIER_CONTEXT_JSON" <<TIER_CONTEXT_JSON_EOF
{
  "tier_this_run": "$TIER",
  "component_provenance": {
    "dimensions.fundamental": {"source_date": "...", "reason": "fresh|copied from prior run"},
    "dimensions.forward":     {"source_date": "...", "reason": "..."},
    "dimensions.industry":    {"source_date": "...", "reason": "..."}
    <-- a COPIED dimension's "source_date" is the value Step 3 printed as
        SOURCE_DATES for it (equivalently: the `_source_date` inside
        $REPORT_DIR/scores/<dim>.json). It is NOT the prior run's directory
        date and NOT the argument passed to copy_dimension_scores — on a
        chained no_op those differ, and writing the argument attests a
        vintage the scores contradict. A FRESH dimension's is today's ET
        date with reason "fresh".
  }
}
TIER_CONTEXT_JSON_EOF

# 2b) Chain-marked stamping input (schema-evolution probe 2026-08-03 F1):
# partial/no_op output earns the WebSearch-binding marker iff the prior
# artifact (same-day predecessor OR resolver prior) was itself marked —
# copied content then already satisfied strict validation. Deterministic;
# runs regardless of tier (assemble ignores it on full).
"$PYBIN" -c "
import json, pathlib
from scripts.delta.resolver import find_latest_prior
def _marked(p):
    try:
        return json.loads(pathlib.Path(p).read_text(encoding='utf-8')).get('_websearch_binding_version') == 1
    except (OSError, ValueError):
        return False
marked = False
cur = pathlib.Path('$REPORT_DIR/bq_analysis.json')
if cur.exists():
    marked = _marked(cur)
if not marked:
    prior = find_latest_prior('$TICKER', 'score-business')
    if prior is not None and (pathlib.Path(prior) / 'bq_analysis.json').exists():
        marked = _marked(pathlib.Path(prior) / 'bq_analysis.json')
ctx_p = pathlib.Path('$TIER_CONTEXT_JSON')
ctx = json.loads(ctx_p.read_text(encoding='utf-8'))
ctx['prior_websearch_binding_marked'] = marked
ctx_p.write_text(json.dumps(ctx, indent=2, ensure_ascii=False), encoding='utf-8')
"

# 3) Run assembler (cross-checks both sources, aborts on mismatch).
# Round-16: the exit code MUST be checked — on a same-day rerun the
# assembler fail-closes by KEEPING the prior canonical bq_analysis.json,
# so without this gate the loader below happily validates the STALE
# artifact, Step 6 records completed=true, and a failed refresh
# masquerades as the current run.
"$PYBIN" -m scripts.assemble \
  --report-dir "$REPORT_DIR" \
  --tier-context-json "$TIER_CONTEXT_JSON" \
  || { "$PYBIN" -m scripts.clear_stale "$TIER_CONTEXT_JSON" || true; echo "FATAL: scripts.assemble failed — the canonical bq_analysis.json (if present) is a PRIOR run's artifact, not this run's. Fix the failed score/synthesis input and re-run — after any scores/*.json change, from Step 4 (tier_context + synthesis), since the stored score sets the band; do NOT record this run as completed." >&2; exit 1; }

rm -f "$TIER_CONTEXT_JSON" 2>/dev/null || true   # best-effort cleanup, quiet: regenerated next run, and a delete-restricted mount must not make a SUCCEEDED assemble read as failed

# 4) Explicit fail-close schema validation. Mirrors investment-thesis
# Step 6.4 — bq_analysis.json must load through the typed loader before
# we declare success. Catches assemble bugs that produce malformed JSON
# (would silently propagate to downstream /investment-thesis and /portfolio).
"$PYBIN" -c "
from scripts.schemas.bq_analysis import load_bq_analysis
import sys
try:
    art = load_bq_analysis('$REPORT_DIR/bq_analysis.json')
    print(f'OK: {art.meta.ticker} overall={art.scores.overall}', file=sys.stderr)
except Exception as e:
    print(f'FATAL: bq_analysis.json failed schema validation: {e}', file=sys.stderr)
    sys.exit(1)
" || exit 1
```

`scripts.assemble` now reads `strategy.yaml.scoring.dimension_weights`
automatically when `--weights` is not passed. Precedence:
`--weights` CLI > `strategy.yaml` > `DEFAULT_WEIGHTS` (0.35 / 0.35 /
0.30). An absent block uses the defaults; a present but invalid one stops the
run at Step 4 (and at assemble).

A run without all 3 valid dimension scores (`fundamental` / `forward` /
`industry` in `$REPORT_DIR/scores/`) **fails closed**: Step 4 stops before
synthesis, and the `bq_analysis.json` loader refuses fewer. If a dim agent failed,
re-run the skill; do not attempt to patch around the missing dimension.

### Step 6: Write run_meta.json and append changelog

#### Cost accumulation

Each Task subagent call returns a usage block with `total_tokens`.
Accumulate these across all agent invocations for this run (every LLM call
contributes its `usage.total_tokens`; wall time runs from Step 0 to here) and
substitute the totals into the heredoc below.

If this host gave you no usage blocks (the serial no-sub-agent path above),
write `"tokens": null`. Do NOT write `0`, and do NOT substitute an estimate:
a 0 reads as a free run and an estimate is an invented measurement. The same
holds for `duration_s`: nothing records the Step 0 time, so unless you noted
it yourself, write `null`.

Compose `$AGENTS_RUN` from what ACTUALLY ran this run, not from the
tier alone. The **classifier** runs only when there was a prior run to
diff against — Step 2 spawns it iff `PRIOR_DIR` is non-empty, and skips
it entirely on a first-time run (where tier is forced to `full`). So it
must NOT be hardcoded into the list; prepend it only when `PRIOR_DIR` is
non-empty. (no_op + partial tiers always have a prior, so classifier is
always recorded there; only `full` can occur on a first-time run.)

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
TIER=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['tier'])")

# Run-scoped transient dotfile under $REPORT_DIR (NOT /tmp/...$$): portable
# across OSes (native Windows has no /tmp) and stable across step boundaries
# (a separate shell loses $$). $REPORT_DIR already isolates by ticker+date.
COSTS_FILE="$REPORT_DIR/.delta_costs.json"
cat > "$COSTS_FILE" <<COSTS_JSON_EOF
{"tokens": <accumulated total_tokens>, "duration_s": <wall seconds since Step 0>}
COSTS_JSON_EOF

case "$TIER" in
    no_op)   AGENTS_RUN="synthesis_light" ;;
    partial) AGENTS_RUN="forward,industry,synthesis" ;;
    full)    AGENTS_RUN="fundamental,forward,industry,synthesis" ;;
esac

# Prepend classifier ONLY if it was actually invoked. Step 2 spawns it iff
# PRIOR_DIR is non-empty; a first-time run skips it (and forces tier=full).
# Gate on PRIOR_DIR (not the .classifier_output.json file) so a classifier
# that ran but failed to write its output is still recorded — it was invoked
# and incurred cost, and agents_run is a write-only cost/audit trail.
if [ -n "$PRIOR_DIR" ]; then
    AGENTS_RUN="classifier,${AGENTS_RUN}"
fi

"$PYBIN" -m scripts.delta.run_meta write \
  --run-dir "$REPORT_DIR" \
  --ticker "$TICKER" \
  --skill score-business \
  --tier "$TIER" \
  --agents-run "$AGENTS_RUN" \
  --data-fetched "01_price_data,02_financial_data,03_company_news,..." \
  --data-copied-from-prior "05_filing_summary,08_institutional" \
  --prior-source "$PRIOR_DIR" \
  --cost-json "$COSTS_FILE"
# NOTE: the two --data-* values above are TIER-DEPENDENT — the example shows
# (part of) the no_op case, where phase 2 is skipped and 05/08 are copied from
# prior. The full no_op copied set is 05_filing_summary,08_institutional,adr_profile
# (see Step 3 no_op). On partial/full, phase 2 FETCHES 05_filing_summary +
# 08_institutional, so add them to --data-fetched and pass
# --data-copied-from-prior "" (nothing copied). Passing the no_op values on a
# full run records a cosmetically wrong provenance trail. (run_meta provenance
# is write-only audit — no consumer reads it — but keep it accurate.)
```

Write the delta section to a file, then append. If the append gate below
fires, **STOP** — the run is not complete until the changelog holds this
run's section. The header line is built
via `printf` (so `$TIER` and today's date interpolate); the free-prose
body uses a QUOTED heredoc — the delta note is agent-substituted prose
that may contain `$` («$NVDA», «$X.XB» — any digit after $ would be arg-substituted, so even this example avoids it) or backticks, which an unquoted
heredoc would silently expand / command-substitute:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }
PRIOR_DIR=$("$PYBIN" -m scripts.delta.resolver find-latest-prior \
  --ticker "$TICKER" --skill score-business)
TIER=$("$PYBIN" -c "import json; print(json.load(open('$REPORT_DIR/.run_state.json', encoding='utf-8'))['tier'])")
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
printf '## Update %s (tier: %s)\n\n' "$TODAY_ET" "$TIER" > "$DELTA_FILE"
cat >> "$DELTA_FILE" <<'DELTA_SECTION_EOF'
<synthesis.delta_note, rendered in output_language>
DELTA_SECTION_EOF

# One expansion per word: zsh does not word-split a multi-word :+ alternative.
"$PYBIN" -m scripts.delta.append_changelog \
  ${PRIOR_DIR:+--prior} ${PRIOR_DIR:+"$PRIOR_DIR/summary.changelog.md"} \
  --current "$REPORT_DIR/summary.changelog.md" \
  --ticker "$TICKER" \
  --delta-section "$DELTA_FILE" \
  || { echo "FATAL: append_changelog failed — summary.changelog.md was NOT updated. The staging file at $DELTA_FILE is left in place (the clear below is skipped) — READ IT NOW if you need the delta note back: the re-run rewrites it from its first line, exactly as it always did. Fix what the error above names and re-run this block." >&2; exit 1; }

# Gated for the same reason as the clear above: past this point the append
# succeeded, so the staging file is redundant rather than the only copy.
# `clear_stale`, not a bare `rm`: the Cowork FUSE mount refuses to delete an
# existing file, so the bare `rm` turned a SUCCEEDED append into a non-zero
# block on 6/6 runs (feedback 2026-08-31 monitor (5)) — a cleanup step failing
# a run that did all its real work. clear_stale empties what it cannot delete
# and still exits non-zero when it can do neither, which is the reason this
# line deliberately carries no `|| true`.
"$PYBIN" -m scripts.clear_stale "$DELTA_FILE" || { echo "FATAL: append_changelog SUCCEEDED but the staging file $DELTA_FILE could neither be deleted nor emptied — the changelog is correct; clean this path up by hand before the next run." >&2; exit 1; }
```

### Step 7: Validation (soft-fail word budget)

Check `summary.md` word count. If >800, append a warning via the
standalone `warn` subcommand (which preserves the bq/thesis sections
— do NOT use `run_meta write` as a follow-up since that would clobber
the section with partial args).

Use `cli_utils.count_word_equivalents`, NOT `wc -w`: the default
`output_language` is zh-CN and CJK text has no inter-word spaces, so
`wc -w` undercounts Chinese ~3x and the gate would never fire. The
helper counts non-CJK tokens (== `wc -w` for English) + CJK chars/2:

```bash
cd "<captured-abs-ROOT>" || { echo "FATAL: cannot cd to the resolved repo root — it has moved or vanished. Do NOT continue from the current directory: if it happens to be another stock-v7 checkout, this run silently writes into the wrong repo." >&2; exit 1; }
PYBIN="$PWD/.venv/bin/python"; [ -x "$PYBIN" ] || PYBIN="$PWD/.venv/Scripts/python.exe"; [ -x "$PYBIN" ] || PYBIN=python3
TICKER="<TICKER>"
REPORT_DIR=$("$PYBIN" -m scripts.delta.resolver allocate-bq-run --ticker "$TICKER")
[ -n "$REPORT_DIR" ] || { echo "FATAL: could not resolve REPORT_DIR — every path below would be built from an EMPTY variable, and on a root session (Cowork) that writes the run into / with exit 0 instead of failing" >&2; exit 1; }


# Existence-guard the gate (mirrors investment-thesis): a missing summary.md
# would make the inline interpreter call fail, leave WORDS empty, and turn the
# numeric test into a bash "integer expression expected" error. summary.md is
# a guaranteed Step 4 deliverable, so this is belt-and-suspenders.
if [ -s "$REPORT_DIR/summary.md" ]; then
    WORDS=$("$PYBIN" -c 'import sys; from scripts.cli_utils import count_word_equivalents; print(count_word_equivalents(open(sys.argv[1], encoding="utf-8").read()))' "$REPORT_DIR/summary.md")
    if [ "$WORDS" -gt 800 ]; then
        "$PYBIN" -m scripts.delta.run_meta warn \
          --run-dir "$REPORT_DIR" \
          --ticker "$TICKER" \
          --warning "summary.md exceeded 800 words"
    fi
fi
```

Do NOT abort — the word budget is a soft-fail per spec.

If any block in this step exits non-zero, **STOP** and surface the error. A failed path resolution in particular must not be worked around: the paths below would be built from an empty variable, and a run written outside its dated directory is one the delta layer can never find again.

### Step 8: Report to user

Report: tier decided, what changed, link to
`<captured-abs-ROOT>/<REPORT_DIR>/summary.md` (absolute — the harness Read tool
does not follow the bash `cd`). Mention `/investment-thesis TICKER` for
next-step analysis.

### Gotchas

Read `<captured-abs-ROOT>/.claude/skills/score-business/gotchas.md` for known
failure patterns. Key ones:
- ADR stocks have unreliable per-share metrics — check `adr_correction.json`
- Pre-profit companies need adapted scoring (read
  `<captured-abs-ROOT>/prompts/references/growth-stock-analysis.md`)
- Multi-industry companies need explicit industry scoping
- API array order is per-TYPE, not per-source (see gotchas.md): price bars
  (`historical.daily`/`weekly`) are OLDEST-first → `[-N:]` for recent; but
  financial-statement arrays (`income_statements`/`cash_flows`/`balance_sheets`)
  are NEWEST-first → `[0]` = latest quarter, `[:4]` for TTM. Do NOT use `[-N:]`
  on statements (it returns the OLDEST rows). When unsure, sort by `report_period`.
  **`[:4]` is TTM ONLY when the 4 rows are CONSECUTIVE quarters** — verify
  `fiscal_period` continuity first (a PASSED financials category does NOT
  guarantee alignment: steady-state non-aligned sets — annual-only filers,
  young listings — stay PASSED by design). On a gap, do NOT present the sum
  as TTM: label it "N quarters spanning X months" and lean on the DL4-gated
  intermediates (`historical_multiples.json` / `fcf_inputs.json`) for any
  TTM-based number.
