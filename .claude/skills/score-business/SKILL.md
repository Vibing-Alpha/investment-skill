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

Every Bash block may run in a **fresh shell with an ephemeral cwd**, and the
Read tool does NOT follow a bash `cd`. So the repo root is resolved ONCE, here.

Run this block first and **CAPTURE the `STOCK_V7_ROOT=...` value it prints**.
Substitute that absolute path for the literal `<captured-abs-ROOT>` in every later
block, Read path and subagent prompt. If this block exits non-zero (several
candidate roots, or no repo found), show its stderr to the user and **STOP**.

If it prints a `stock-v7: WARNING — version skew` line, relay that line to the user
verbatim and continue: it is advisory. When it says `plugin STALE`, the body you are
running is older than the scripts: Read the clone's
`.claude/skills/score-business/SKILL.md` and follow it for the remaining steps.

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

## Output

- `bq_analysis.json` — the BQ analysis: dimension scores, evidence and synthesis. The
  canonical, self-contained machine output.
- `summary.md` — a one-page summary for people, in `output_language`.

`scores/` holds the intermediate files.

## Conventions for every step

- **`<RUN>`** is `<captured-abs-ROOT>/<REPORT_DIR>`, with the `REPORT_DIR` that Step 0
  prints.
- **The computation is in `scripts/score_business/step.py`.** Each block below calls one
  of its subcommands. Each subcommand finds the run directory again by itself, and keeps
  the decided tier in `<RUN>/.run_state.json`. Do not do its work by hand.
- **A non-zero exit means STOP** and show the stderr to the user, unless the step says
  to dispatch an agent again. After a second dispatch, run the block that failed again,
  and go on only when it exits 0. Do not work around it, and never write a run's files
  anywhere else: the delta layer cannot find them again.
- **Dispatch prompts carry concrete absolute paths.** A subagent inherits neither your
  shell variables nor your cwd. If you reach the repo through a bridged bash tool, name
  that tool and the root in the prompt: the subagent's own Write lands in its own
  container (`.claude/rules/skill-architecture.md` #8).
- **Run every step in the foreground.** Some hosts end a background process when the
  tool call returns, with an empty log.
- **One session per ticker.** Run directories are shared per ticker and day without a
  lock, so two sessions on one ticker mix their files. A rerun after the first has
  finished is fine.

## Preflight: Money-path config

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.config_gate check
```

If it exits non-zero, STOP and show its stderr to the user (config not confirmed, or a
required API key is missing). Run no analysis and produce no numbers.
If the shell cannot find `scripts/py.sh`, the clone is older than this skill: tell the user to
update the clone (in `<captured-abs-ROOT>`: `python3 -m scripts.update apply`).

## Instrument check (runs before any fetch or allocation)

An ETF has no business to score and no filings to read, so its identity is settled
before anything is fetched or allocated.

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.etf.detect --ticker "<TICKER>" --root "<captured-abs-ROOT>"
```

Read `instrument_type` from the printed JSON:

- `equity` → continue.
- `etf` → tell the user this is a fund and run **/etf-thesis <TICKER>** instead. **STOP**
  here: do not fetch, do not allocate a run directory.
- `unknown` → the two identity sources disagreed or one was unreachable. The command
  exits 1 here, with the JSON still on stdout. Show its `source_verdicts` and **STOP**: do
  not fetch, do not allocate, and do not guess from the ticker's name. A verdict with
  `code: unauthorized` means the key is missing, or the provider refused the key or its
  plan (HTTP 401/402/403): tell the user to check that provider's key in `.env` (e.g.
  `FMP_API_KEY`) and its plan. That is a configuration fault, not a property of the ticker.

## Execution

### Step 0: Name the run

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step begin --ticker "<TICKER>"
```

If it exits non-zero, STOP and tell the user why (an invalid ticker is the usual reason).
Note what it prints: `REPORT_DIR` (the run directory) and `PRIOR_DIR` (the newest completed
run before it; empty on a first run).

Read `<captured-abs-ROOT>/strategy.yaml` for `output_language` and the scoring weights.
Without that file: zh-CN, and fundamental 0.35 / forward 0.35 / industry 0.30.
`output_language` governs `summary.md` and the changelog section only. Every JSON
artifact, and every string in it, is English (`.claude/rules/language.md`), so do not
pass the language to the dimension agents.

### Step 1: Probe fetch

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step probe --ticker "<TICKER>"
```

It fetches what the tier decision needs, and on a rerun writes the news window: every
article and SEC filing since the prior run. If it exits non-zero, STOP.

### Step 2: Classifier + tier decision

**If `PRIOR_DIR` is empty (first-time run):** Step 1 has recorded `TIER=full`. Skip this
step.

**Otherwise** spawn a subagent with
`<captured-abs-ROOT>/prompts/delta/classify-news.md`
as its instructions and `<RUN>/.news_window.json`
as its input. Do not pass `03_company_news.json`, which holds only the 10 newest
articles. The rubric is at `<captured-abs-ROOT>/.claude/rules/delta-materiality.md`.
Instruct it to WRITE its output to `<RUN>/.classifier_output.json`.

If Step 1 printed `covered=false`, dispatch all the same: the run re-analyses whatever
the classifier says, and its material headlines are the leads for that.

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step tier --ticker "<TICKER>"
```

If it exits non-zero, STOP. It prints `TIER=full`, `partial` or `no_op`. It refuses a
classifier output that is missing or unhealthy, or whose news window was not covered or
not read whole, and then decides at least `partial`. When the prior run no longer has a file
that the tier would copy, it takes a larger tier and prints a `NOTE`: tell the user.

### Step 3: Data, then the dimension agents

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step data --ticker "<TICKER>"
```

It fetches or copies the rest of the data for the tier, copies the scores this tier does
not regenerate, and clears the ones it does.

If it exits non-zero, STOP and report the category and the `error_code` it names. For
`unauthorized`, name the provider and point the user at its key in `.env` and its plan.
One failed fetch is allowed through: a company with no annual filing on file (a recent
listing). The step checks that itself and prints a `NOTE`: tell the user, with every
degraded category it lists. When those look like a provider outage rather than one absent
document, STOP and say so.

**On `no_op`** go to Step 4: every score was copied.

**On `full` and `partial`** spawn the agents in parallel:

```
Agent A (full only): <captured-abs-ROOT>/prompts/score-fundamental.md → <RUN>/scores/fundamental.json
Agent B: <captured-abs-ROOT>/prompts/score-forward.md → <RUN>/scores/forward.json
Agent C: <captured-abs-ROOT>/prompts/score-industry.md → <RUN>/scores/industry.json
```

Give each agent its input files, all under `<RUN>/data/`:

| Agent | Data files |
|---|---|
| A `score-fundamental.md` | `02_financial_data.json`, `05_filing_*.md`, `06_analyst_estimates.json`, `07_earnings.json` |
| B `score-forward.md` | `02_financial_data.json`, `03_company_news.json`, `04_insider_data.json`, `05_filing_summary.json`, `05_filing_*.md`, `06_analyst_estimates.json`, `07_earnings.json` + WebSearch |
| C `score-industry.md` | `02_financial_data.json`, `03_company_news.json`, `05_filing_*.md` + WebSearch |

Follow this list verbatim. `05_filing_*.md` means every filing extract the fetch wrote; a
missing one is simply absent. Do NOT add `00_validation.json`: validation state is the
synthesis agent's to read. No BQ prompt reads `08_institutional.json` or
`09_macro_rates.json`, so their status never changes a BQ score.

Each dispatch also gives:

- `today_et`, the `TODAY_ET` that the block printed: the agent's own clock may not be ET;
- to B on a rerun, from `<PRIOR_DIR>/bq_analysis.json`: `synthesis.catalyst_calendar`,
  `synthesis.key_risks`, and the `red_flags`, `data_quality_caveats` and
  `evidence.catalyst_density` of `dimensions.forward`: the prompt asks for the status
  of each open item;
- to B and C on a rerun, these leads: the `material_list` of
  `<RUN>/.classifier_output.json`, and the `SEC EDGAR` rows (title, date, url) and the
  `gaps` of `<RUN>/.news_window.json`. The event that triggered this rerun may be older
  than the 10 articles of `03_company_news.json`, and a filing the classifier could not
  read is in no list of its own. A lead is not a source: the agent confirms it by its
  own search and cites what it found.

**WebSearch.** B and C MUST have it. All agents cite in the bound form
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`; Step 5 refuses an unbound tag.

- An agent reports `cannot complete: host lacks WebSearch` → STOP the run. Never let a
  dimension be scored from model memory.
- When it reports `cannot complete: WebSearch budget used up`, STOP, and
  tell the user how the host says to get more searches (often a new message),
  then to run the same command again.
- On either stop, first wait for the agents still running to end: a late write would land
  in the rerun's files.

**A dispatch refused at the concurrent-subagent limit is not "no dispatch".** Keep every
agent the tool accepted, wait for one of this run's agents to finish, then dispatch ONLY
the refused ones again: a second agent on an accepted dimension would write the same
file. If none of this run's agents is running, or the refusal persists, STOP and tell the
user. Never score inline because of it.

**If this host has no sub-agent dispatch** (this skill was itself started inside an
agent), do the agents' work SERIALLY in this context, with the same prompts, inputs and
output files, for exactly the agents this tier dispatches and no others: on `partial` that
is B and C ONLY, because writing `fundamental.json` would overwrite the copied score. The
same holds for the classifier (Step 2) and synthesis (Step 4). Say in the final report
that the dimensions were scored in one context, so they are not independent.

### Step 4: Synthesis (with tier_context)

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step context --ticker "<TICKER>"
```

It writes `<RUN>/.tier_context.yaml` with the score that sets the band, and clears the old
synthesis files. If it names a missing or unreadable score of a dimension that this tier
scores (Step 3), dispatch that agent ONCE more; if it fails again, STOP. STOP also for any
other failure, a copied score that is missing or unreadable included.

Spawn the synthesis agent with `<captured-abs-ROOT>/prompts/score-synthesize.md` and the
path `<RUN>/.tier_context.yaml`: it is the `tier_context` the prompt reads. On `no_op` the
agent copies most fields from the `prior_synthesis_path` in it. On every tier it emits an
English `delta_note`, which Step 6 records.

The agent MUST write BOTH deliverables: `<RUN>/synthesis.json`, and
`<RUN>/summary.md` (in `output_language`, at most 800 words) with a Bash heredoc, because
the harness blocks subagent `.md` writes through the Write tool. On a bridged host both go
through the bridged bash tool. Give it this form; a bare
`EOF` can collide with the text and cut the file:
`cat > "<RUN>/summary.md" <<'SUMMARY_MD_EOF'` … `SUMMARY_MD_EOF`.

### Step 5: Assemble

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step assemble --ticker "<TICKER>"
```

It requires both deliverables, derives the provenance of each dimension from its score
file, and builds and validates `bq_analysis.json`. If it exits non-zero:

- a deliverable is missing → dispatch the synthesis agent ONCE more; if it fails again,
  STOP
- anything else → STOP. A `bq_analysis.json` in the directory is then a PRIOR run's, so do
  not record this run. After any change to a file in `scores/`, start again from Step 4.

### Step 6: Record the run

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.score_business.step record --ticker "<TICKER>" --tokens "<TOKENS>" --duration-s "<SECONDS>" <<'DELTA_SECTION_EOF'
<synthesis.delta_note, rendered in output_language>
DELTA_SECTION_EOF
```

- `<TOKENS>` is the sum of `total_tokens` over every subagent of this run, and `null` when
  any of them returned no usage. `<SECONDS>` is the time since Step 0, and `null` when you
  did not note that time. A total you did not observe is `null`, never an estimate and
  never `0`.
- It writes the BQ section of `run_meta.json`, with a warning when `summary.md` is over 800
  words (do not shorten it for that), and appends `summary.changelog.md`.

If it exits non-zero, STOP: do not report a completed run. Fix what the error names and
run the block again; it does not append the same note twice.

### Step 7: Report to user

Report: the tier decided, what changed, and a link to `<RUN>/summary.md`. Mention
`/investment-thesis <TICKER>` as the next step.

## Gotchas

Read `<captured-abs-ROOT>/.claude/skills/score-business/gotchas.md` for the known failure
patterns. The key ones:

- ADR stocks have unreliable per-share metrics: check `adr_correction.json`.
- Pre-profit companies need adapted scoring: read
  `<captured-abs-ROOT>/prompts/references/growth-stock-analysis.md`.
- Multi-industry companies need explicit industry scoping.
- Array order differs by type. Price bars (`historical.daily` / `weekly`) are OLDEST
  first: `[-N:]` is recent. Statement arrays (`income_statements` / `cash_flows` /
  `balance_sheets`) are NEWEST first: `[0]` is the latest quarter. When unsure, sort by
  `report_period`.
- `[:4]` of a statement array is TTM ONLY when the 4 rows are CONSECUTIVE quarters. Check
  `fiscal_period` first: a PASSED financials category does not guarantee it (annual-only
  filers and young listings pass). On a gap, label the sum "N quarters spanning X months",
  and use the gated `historical_multiples.json` / `fcf_inputs.json` for any TTM number.
