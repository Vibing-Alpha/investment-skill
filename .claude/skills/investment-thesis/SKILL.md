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

Analyse a stock on three independent dimensions (valuation, technical, events),
then synthesize them into a conviction-weighted thesis with entry and
invalidation conditions.

This skill answers: **is this stock worth investing in, and under what
conditions?** How much to buy and which order type belong to `/portfolio`.

**Output** (in `reports/<TICKER>/<session date>/`):
- `investment_thesis.json` — the canonical machine output
- `thesis_summary.md` — the human summary, in `output_language`

`valuation.json`, `technical.json` and `events.json` stay for traceability.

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
`.claude/skills/investment-thesis/SKILL.md` and follow it for the remaining steps.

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

## Conventions for every step

- **`<RUN>`** is `<captured-abs-ROOT>/<REPORT_DIR>`, with the `REPORT_DIR` that Step 0
  prints. **`<BQ>`** is `<captured-abs-ROOT>/<BQ_DIR>`, with the `BQ_DIR` that Step 5a
  prints; after a declined refresh it is an earlier directory than `<RUN>`. To see it
  again later, run the `begin` block of Step 0, which prints it and deletes no file; never
  run `inputs` again for it. Before the `events` block do not run `begin` again: it forgets
  that the user declined a refresh.
- **The computation is in `scripts/thesis/step.py`.** Each block below calls one of its
  subcommands. Each subcommand finds the run directory again by itself, and keeps what it
  cannot find again in `<RUN>/.run_state.json`. Do not do its work by hand.
- **A non-zero exit means STOP** and show the stderr to the user, unless the step says
  to dispatch an agent again. After a second dispatch, run the block that failed again,
  and go on only when it exits 0. Do not work around it, and never write a run's files
  anywhere else: the delta layer cannot find them again.
- **Dispatch prompts carry concrete absolute paths.** A subagent inherits neither your
  shell variables nor your cwd. If you reach the repo through a bridged bash tool, name
  that tool and the root in the prompt: the subagent's own Write lands in its own
  container (`.claude/rules/skill-architecture.md` #8).
- **A dispatch refused for the concurrency limit is not an agent failure.** Wait for a
  running agent to finish, then retry. Never do an agent's work inline; the one
  exception is the alpha scan of Step 6.5.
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
  not fetch, do not allocate, and do not guess from the ticker's name.

## Execution

### Step 0: Name the run

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step begin --ticker "<TICKER>"
```

If it exits non-zero, STOP and tell the user why (an invalid ticker is the usual reason).
Note what it prints: `REPORT_DIR` (the run directory, named by the trading session being
analysed, not by the calendar day), `PRIOR_THESIS_DIR` (empty on a first thesis) and
`BQ_DIR` (the newest valid BQ analysis, or empty).

### Step 1: Ensure this session's BQ exists

If `BQ_DIR` equals `REPORT_DIR`, the BQ is current: go to Step 2. Do not compare with
today's date; on a weekend the session directory is Friday's.

Otherwise run `/score-business <TICKER>` as a cascade. It decides its own tier. If `BQ_DIR`
is empty, first tell the user that no valid BQ analysis exists and that it runs first.

- **Its tier is `full` and needs confirmation:** ask the user
  "`/score-business <TICKER>` needs full refresh (new 10-Q; ~45s, ~20k tokens).
  Continue? [Y/n]".
- **The user declines:** if `BQ_DIR` is empty, STOP: there is no BQ analysis to build
  on. Otherwise fetch the raw data alone, on which Step 3 then always reruns the events,
  and say in `thesis_summary.md` that the full BQ re-analysis was declined:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step probe-fetch --ticker "<TICKER>"
```

- **The cascade or this fetch fails** (API outage, circuit breaker): STOP the thesis with
  an error that names the failure, and report `cannot complete: WebSearch budget used up`
  unchanged when that is what stopped it: `/monitor` and `/portfolio` act on that text.

### Step 2: Classify the news since the last events analysis

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step news --ticker "<TICKER>"
```

If it exits non-zero, STOP: an earlier output of this session could drive the reuse
decision. If `CANONICAL_ANCHOR` is empty there is no prior events analysis: skip the
classifier and go to Step 3.

Otherwise the block has cleared any old classifier output and written the news window:
every article and SEC filing since the anchor. Spawn ONE subagent with
`<captured-abs-ROOT>/prompts/delta/classify-news.md`
as its instructions and `<RUN>/.news_window.thesis.json`
as its input. Do not pass `03_company_news.json`, which holds only the 10 newest
articles. The rubric is at `<captured-abs-ROOT>/.claude/rules/delta-materiality.md`.
Instruct it to WRITE its output to `<RUN>/.classifier_output.thesis.json`. (The
`/score-business` leg classified a different window into `.classifier_output.json`;
neither replaces the other.)

If the block printed `covered=false`, dispatch all the same: events will be re-analysed
whatever the classifier says, and its material headlines are the leads for that.

### Step 3: Decide events reuse

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step events --ticker "<TICKER>"
```

If it exits non-zero, STOP. It applies the reuse gates (news, estimates, catalysts,
schema, 7-day ceiling, new quarter, unsearched questions, and events that an earlier run
refused and never replaced), carries the decision out, writes the audit record and prints
one of:

- `EVENTS=reused` — a prior run's events were carried forward. Skip Step 4.
- `EVENTS=kept` — this session's own fresh events stay. Skip Step 4.
- `EVENTS=rerun` — do Step 4. An older `events.json` of this session stays until the new
  one has passed its check; Step 5a refuses to start before that.

When stderr says the classifier output was refused (malformed, unhealthy, or its window
not covered or not read whole), pass synthesis no `low_signal_*` values, and add that
reason to `run_meta.warnings`:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.delta.run_meta warn --run-dir "<RUN>" --ticker "<TICKER>" --warning "<REASON>"
```

### Step 4: Events — rerun only

Spawn the events agent with `<captured-abs-ROOT>/prompts/evaluate-events.md` on
`<RUN>/data/` (output: `<RUN>/.new/events.json`). It MUST have WebSearch. Also
give the agent these leads, from the files that exist: the `material_list` of
`<RUN>/.classifier_output.thesis.json`, and the `SEC EDGAR` rows (title, date, url) and
the `gaps` of `<RUN>/.news_window.thesis.json`. A lead is not a source: the agent
confirms it by its own search and cites what it found.

- The agent reports `cannot complete: host lacks WebSearch` → STOP the run. Do not
  synthesize a thesis from memory-era events.
- When it reports `cannot complete: WebSearch budget used up`, STOP, and
  tell the user how the host says to get more searches (often a new message),
  then to run the same command again: Step 1 reuses this session's BQ if a valid
  one exists.

When the agent has written the file, stamp the run clock onto it, validate it and put it in
place as `<RUN>/events.json`:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step events-check --ticker "<TICKER>"
```

It refuses a file that it could not stamp, or that has a missing section, an outdated
`output_version` or an unbound `[WebSearch:]` tag, and clears it. When it says that the file
could NOT be cleared, STOP and pass that line on. Otherwise dispatch the events agent ONCE
more with the error inlined; if the check fails again, STOP.

### Step 5: Valuation + Technical (always fresh)

**Step 5a — deterministic inputs.** This computes the indicators, historical multiples,
FCF inputs, share basis, peer multiples and reverse DCF that the agents READ, then marks
this session's thesis not completed and clears its old agent outputs, alpha files included:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step inputs --ticker "<TICKER>"
```

If it exits non-zero, STOP. A `status: error` from `historical_multiples` or
`extract_fcf` is not a failure: they refuse quarters that do not line up (names that
report Q4 only in the 10-K, such as INTC, MU, VSH). Reverse DCF is then skipped and the
valuation agent marks those lenses UNAVAILABLE. Do not retry it. Note the printed
`BQ_DIR`.

**Step 5b — analysis agents.** Run both in parallel on this run's data:

```
Agent V: <captured-abs-ROOT>/prompts/evaluate-valuation.md → <RUN>/valuation.json
Agent T: <captured-abs-ROOT>/prompts/evaluate-technical.md → <RUN>/technical.json
```

Agent V also gets the path `<BQ>/bq_analysis.json`: after a declined BQ refresh, `<RUN>`
has none. Both MUST first read
`<captured-abs-ROOT>/.claude/skills/investment-thesis/gotchas.md` for the known failure
patterns of their domain. Do NOT give either of them
`strategy.yaml` or any `principles:` / `mandate` content: the evidence layer has no user
lens, and a lens here would be applied a second time in Step 6.

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step agents-check --ticker "<TICKER>"
```

If it exits non-zero, dispatch the agent it names ONCE more; if it fails again, STOP.

### Step 6: Synthesis (with events_reuse_context if reused)

Spawn the synthesis agent with `<captured-abs-ROOT>/prompts/evaluate-thesis.md` and these
inputs:

- `<BQ>/bq_analysis.json`
- `<RUN>/valuation.json`, `technical.json`, `events.json`
- `<RUN>/data/fcf_inputs.json` and `historical_multiples.json`: the prompt's DL3c
  fallback reads their markers when BQ has none
- `<RUN>/data/01_price_data.json`: its daily bars and `splits`, and
  `<RUN>/data/indicators.json`: its `input_completeness`, for the prior-conditions rule
- `<captured-abs-ROOT>/strategy.yaml`, for the prompt's Step 3 mandate lens only. It can be
  absent: say so in the dispatch. Do NOT paste its `principles:` field; that is
  `/portfolio`'s input
- when `PRIOR_THESIS_DIR` is not empty, its `investment_thesis.json`, for the `delta_note`
  and the prompt's prior-conditions rule, and, if it exists, its `valuation.json`, for the
  `delta_note` only
- the prompt's `events_reuse_context` block ONLY when Step 3 printed `EVENTS=reused`.
  After `kept` or `rerun` the events come from this session, and the block would claim a
  provenance they do not have

The agent MUST write BOTH deliverables: `<RUN>/investment_thesis.json`, and
`<RUN>/thesis_summary.md` (in `output_language`, under 600 words) with a Bash heredoc,
because the harness blocks subagent `.md` writes through the Write tool. On a bridged host
both go through the bridged bash tool. Give it this form; a bare `EOF` can collide with the text and cut the file:
`cat > "<RUN>/thesis_summary.md" <<'THESIS_MD_EOF'` … `THESIS_MD_EOF`.

Put these two rules in the dispatch:

**Numbers in `thesis_summary.md`** are quoted VERBATIM from the JSON artifacts, with the
field's own framing: "安全边际 −15.2%" (mid/price − 1) is not "高于中值 15.2%" (price/mid − 1
is another ratio). One exception: `capital_efficiency` is computed after synthesis, so the
summary may state it as `round(expected_return / abs(max_downside), 4)` when ER > 0, or
`round(expected_return, 4)` when ER <= 0.

**Return a `delta_note`** in the final message: one paragraph, at most 3 sentences, on what
THIS run concluded. It is not a JSON field. On a first thesis it is "First thesis run — no
prior to diff" + the headline stance. Quote ER / max downside / CE, current and prior, at
the JSON's own precision. When the prior `convergence.mid_rule` is absent or differs from
this run's, or its `mid_basis` differs, the note says that `mid`, margin of safety and
stance are not comparable with the prior run, and reports no move in them. Report a CE move
only when both runs have ER > 0; otherwise report the ER move; when either ER is null, say
which run has none.

### Step 6.3: Check, stamp and validate (Steps 6.3 and 6.4)

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step thesis-check --ticker "<TICKER>"
```

It requires both deliverables, stamps `meta`, computes `capital_efficiency` (never the
agent's own arithmetic) and validates the artifact against
`scripts/schemas/investment_thesis.py`. If it exits non-zero:

- a deliverable is missing, or `current_price` is not this run's snapshot price (ER then
  rests on the wrong anchor) → dispatch the synthesis agent ONCE more; if it fails again,
  STOP
- anything else, a `SchemaError` included → STOP and show it

### Step 6.5: Alpha Discovery (automatic Phase 1, interactive Phase 2-4)

**Phase 1 — Automatic scan.** It ALWAYS runs, as a cheap subagent or inline by you: pure
pattern matching, no WebSearch. "No significant alpha" is a valid and expected result for
most well-covered names. Compare `<BQ>/bq_analysis.json` with `valuation.json`,
`technical.json`, `events.json`, `investment_thesis.json`, `data/reverse_dcf.json` and
`data/peer_multiples.json` (all under `<RUN>/`) against the 6 patterns of
`<captured-abs-ROOT>/prompts/evaluate-alpha.md`. Write `<RUN>/alpha_scan.json` in the
schema of the prompt's Scan Output section, with at most 3 candidates. Its
`events_freshness` block is mandatory: derive it with
`scripts.delta.alpha_freshness.derive_events_freshness(events_meta, today_et)`, never by
hand.

**Phases 2-4 — Interactive, user-gated.** With no candidates, tell the user "Alpha scan:
no significant divergence detected", record it as below and go to Step 7. Otherwise present
the candidates with AskUserQuestion: (0) skip all, (1..N) investigate candidate N.

- **Where the host has no AskUserQuestion, ask in plain text** with the same numbers and
  WAIT for the reply. A missing tool is no reason to skip these phases; proceeding without
  the user's choice is what must not happen. This holds for every AskUserQuestion below.
- **A missing reply is not a choice.** When no reply can come (an unattended run), take
  the option that changes nothing — 0 (skip) here, `n` at the Step 1 cascade prompt — and
  say `defaulted: no reply` in the run summary, never that the user chose it. An
  unattended run never invents the owner's variant view.

When the user selects a candidate:

- **Phase 2 — Hypothesis Articulation:** ask the prompt's four Phase 2 questions, write
  the hypothesis statement and confirm it with the user. If the user cannot name a
  *specific* disagreement with the consensus, there is no alpha to test: say so
  respectfully, end the alpha work, record it as below and go on to Step 7.
  Do NOT spawn Phase 3 on a non-hypothesis; a false positive is worse than a false
  negative.
- **Phase 3 — Adversarial Testing:** spawn two parallel agents that cannot see each
  other's work. One "balanced" agent does not replace them.

  ```
  Agent Advocate:   Read <captured-abs-ROOT>/prompts/evaluate-alpha.md (Phase 3, Agent A)
                    Output: <RUN>/alpha_advocate.json
  Agent Prosecutor: Read <captured-abs-ROOT>/prompts/evaluate-alpha.md (Phase 3, Agent B)
                    Output: <RUN>/alpha_prosecutor.json
  Both: Data: <RUN>/{valuation,technical,events}.json + <BQ>/bq_analysis.json
        Hypothesis: [the articulated hypothesis]
  ```

- **Phase 4 — Verdict:** read both outputs and `<RUN>/investment_thesis.json` (its
  `max_downside` feeds the conditional CE). Write `<RUN>/alpha_verdict.json` per the
  prompt's Phase 4 and present the verdict to the user.

Record what happened in `<RUN>/.alpha_status.json`; Step 7 reads it:

```json
{
  "phase_1_ran": true,
  "candidates_found": 1,
  "user_selected": 1,
  "phases_completed": ["phase_1", "phase_2", "phase_3", "phase_4"],
  "verdict_rating": "moderate"
}
```

`phases_completed` lists only what ran. Without Phase 4, `verdict_rating` is null.
Without a selection, `user_selected` is null, with `skip_reason` naming which —
`no_candidates`, `user_skipped` or `no_reply`. When Phase 2 found no hypothesis, add
`"phase_2_outcome": "no_testable_hypothesis"`.

### Step 7: Record the run

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.thesis.step record --ticker "<TICKER>" --tokens "<TOKENS>" --duration-s "<SECONDS>" <<'THESIS_DELTA_SECTION_EOF'
<the delta_note of Step 6>
THESIS_DELTA_SECTION_EOF
```

- `<TOKENS>` is the sum of `total_tokens` over every subagent of this run, and `null` when
  any of them returned no usage. `<SECONDS>` is the time since Step 0, and `null` when you
  did not note that time. A total you did not observe is `null`, never an estimate and
  never `0`.
- Add `--alpha-scan-agent` when a subagent, not you, ran alpha Phase 1.
- It writes the thesis section of `run_meta.json` (the agents that ran come from recorded
  state) and appends `thesis_summary.changelog.md`.

If it exits non-zero, STOP: do not report a completed run. Fix what the error names and
run the block again; it does not append the same note twice.

### Step 8: Report to user

Report: events reuse status, thesis conviction, ER / CE, a link to
`<RUN>/thesis_summary.md`, and the alpha scan: candidates found, phases completed, verdict
rating if Phase 4 ran, and the path `<RUN>/alpha_scan.json` (plus `alpha_verdict.json` if
written).
