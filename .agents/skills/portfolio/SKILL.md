---
name: portfolio
description: |
  Portfolio-level assessment and order generation. Use this skill when the
  user wants to review their entire portfolio, get buy/sell/hold recommendations,
  generate IBKR orders, rebalance, or make allocation decisions.
  Trigger phrases: "portfolio", "review my positions", "what should I do",
  "rebalance", "portfolio check", "generate orders", "position sizing",
  or any request about the portfolio as a whole (not individual stock analysis).
  Requires portfolio-state.yaml with holdings/cash.
  NOT for analyzing a single stock (use score-business).
  NOT for building a thesis on one stock (use investment-thesis).
user_invocable: true
---

# Portfolio — Principle-Based Decision + Orders

Assess holdings and watchlist against market conditions and the user's investment
principles, and produce decisions and concrete order recommendations.

Every run ends by writing a **decision log** (`decisions.json` + `decisions.md`). That
log, not the conversation, is the output of this skill: it is the audit trail, the
follow-up calendar, and what the next run starts from.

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
`.claude/skills/portfolio/SKILL.md` and follow it for the remaining steps.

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

- **`<RUN>`** is `<captured-abs-ROOT>/reports/portfolio/<ET day>`. Step 0 prints the day in
  its `IN_FLIGHT_CHECKED` line. If a later step prints a path of another day, midnight ET
  has passed: start the run over.
- **A path that a step prints or that the evidence names is relative to
  `<captured-abs-ROOT>`.** Put the root before it for Read.
- **The computation is in `scripts/portfolio_step.py`.** Each block below calls one of its
  subcommands, and each finds the run directory again by itself. Do not do its work by
  hand, and do not write its files yourself.
- **A non-zero exit means STOP** and show the stderr to the user, unless the step says to
  correct the input and run it again. Do not work around it, and never write a run's files
  anywhere else: no later run finds them there.
- **Unknown is not neutral.** A missing value supports no conclusion in either direction.
- **One session at a time, and no edit in flight.** All runs of a day share one directory
  without a lock, so two sessions can log one's decisions against the other's prices. Do
  not edit `portfolio-state.yaml` or `strategy.yaml` while a run is in flight: the log
  refuses a run whose state or policy moved. A later rerun on the same day is fine; the
  earlier log is archived.
- **Advisory only.** You propose orders and the user places them. Never describe an order
  as submitted, placed or executed (`rules/portfolio-safety.md`).

## Preflight: Money-path config

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.config_gate check --portfolio
```

If it exits non-zero, STOP and show its stderr to the user. Produce no numbers.
If the shell cannot find `scripts/py.sh`, the clone is older than this skill: tell the user to
update the clone (in `<captured-abs-ROOT>`: `python3 -m scripts.update apply`).

## Step 0: Review the prior run

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step review
```

It finds the newest prior `decisions.json`, an earlier run today included, and prints its
PATH, status, confirmation status and the follow-ups that are due. It does **not** print
the decisions or the orders. With no prior run it says so, and you go on.

- **Non-zero exit: STOP**, and follow the remedy it prints (repair the prior log, or move
  it away so that an older one resolves). You MUST NOT use a log that failed the review as
  evidence.
- `STALE:` means the bytes of `portfolio-state.yaml` changed since the prior run authored
  its decisions, not that those decisions are void. `UNCOVERED:` lists the tickers they do
  not cover. Both are advisory, and neither lets you skip the reading below. No `STALE:`
  is no proof: a later run that day which failed before its log hides the change.
- `NOTE in-flight` names a ticker whose newest analysis, of today or of the last session,
  is not finished. This run reads that ticker's earlier evidence, and its state in Step 3
  does not say so: write it in the log's `notes`. It is not a stop.

**Gate: read the prior `decisions.json` at the printed path before Step 1.** An unread
prior `reduce` ends in a contradictory `hold`. For every prior decision whose `action` is
neither `hold` nor `skip`, you MUST read its FULL `principle_cited` (the decisive clause is
not always the leading `#N`), its `rationale` (it can record a ruling of the user), its
`invalidation_trigger`, and ALL linked `orders_proposed` entries. You MUST also read
`user_confirmation.{accepted_orders,rejected_orders,modified_orders,decision_notes}` and
`execution_outcomes.{orders_filled,orders_unfilled}`: without them you could propose again
an order the user rejected or already filled.

Then, when you author today's decisions:

- For each such ticker, today's decision MUST state **carry forward / supersede / drop**,
  and why. A ticker that is no longer in the holdings or the watchlist has no decision:
  put its verdict in the log's `notes`.
- For each due follow-up: did the event happen, and did its `what_to_watch` condition
  trigger? If it did, address the rule it names.
- If the user never confirmed the prior run, say so.
- You MUST never infer a fill or a non-fill from what is absent. `open_orders` is synced by
  hand, so the broker's side is unknown unless the user states it.

## Step 1: Read the portfolio state

**If the user has reported a fill that completed BEFORE this run**, sync it first, with the
write protocol of Step 9 (diff → the user confirms → keep the prior file → write →
Preflight → restore on failure). Then start the run over: all that follows is derived from
this file.

Read `<captured-abs-ROOT>/portfolio-state.yaml`: `holdings`, `cash`, `watchlist`,
`open_orders`, `symbol_aliases` (broker and data vendor use different symbols), and every
other top-level field.

`open_orders` must be the broker's FULL set of working orders, synced together with the
holdings and the cash. Preflight cannot check that: it proves only that the key exists and
that each entry has a ticker, a type, and positive shares and price. It does not check the
type's vocabulary, and an entry such as `{action: buy, type: limit_sell}` is treated as a
BUY. A missing order is how a working sell of a full position goes unseen, so if the list
looks incomplete or an entry contradicts itself, ask the user.

## Step 2: Compile the policy

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step policy
```

If it exits non-zero, STOP. A `strategy.compiled.yaml` on disk is then a previous run's
policy: do **not** use it. **Relay the `CONSTRAINTS` line to the user, every run.** When
it says `none`, say that no numeric floors will be enforced. All that the user reads is in
the `output_language` of `<captured-abs-ROOT>/strategy.yaml` (default `zh-CN`). JSON field
names and source tags stay English.

**Then READ `<captured-abs-ROOT>/strategy.compiled.yaml`.** Its `hard_constraints`,
`soft_principles` and `principle_notes` go into the decision word for word. Without this
read you would author decisions with no principles, and the log would still attest them.
The file is always complete, the default principles included: never write or patch it.

## Step 3: Classify, and refresh what is stale

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step classify
```

One line per ticker, in the order of the state file, with `fund` at the end for a
registered fund:

- `fresh`: last full BQ younger than 14 days and thesis at most 7 days old
- `stale_bq`: the newest BQ lost important data; or, for a ticker with a thesis, the last
  full BQ is 14 days old or more, or there is no valid one
- `stale_thesis`: thesis (or ETF thesis) older than 7 days, or the BQ it was built from is
  degraded, gone or replaced. With a young thesis, tell the user it is the source
- `bq_only`: a BQ and no thesis
- `none`: no analysis. It is not in the plan below, because there is nothing to refresh.
  Say which command creates it (`/score-business`, or `/etf-thesis` for a fund)

If a ticker is stale, show the user this plan BEFORE you refresh anything:

```
BQ refresh, then thesis (N):   TICKER, ...
Thesis refresh (N):            TICKER, ...      ~30s, ~10k tokens each
ETF thesis refresh (N):        TICKER, ...
No refresh needed (N):         TICKER, ...

Proceed?  [a] all  [s] skip stale  [c] customize
```

Give no BQ estimate and no total: `/score-business` decides its tier when it runs. Then:

- `[a]`: refresh one ticker after the other, in alphabetical order. A stock takes
  `/score-business` and then `/investment-thesis` (`stale_thesis`: the thesis alone). A
  **fund takes `/etf-thesis <ticker>` alone**. A ticker with no `fund` mark can still be a
  fund: the stock skills find that out and forward it.
  If a cascaded skill stops on `cannot complete: WebSearch budget used up`, STOP this run:
  no Step 4, no decisions, no orders. List the tickers not refreshed and
  tell the user how the host says to get more searches (often a new message), then to run
  `/portfolio` again. When `/investment-thesis` was the one that stopped, run it for that
  ticker first: its new BQ makes the old thesis look fresh.
- `[s]`: go on with the analysis on disk. Stale tickers are not dropped. Put a prominent
  "⚠ stale data" note in the decision summary, and give each such ticker's state and age in
  its rationale, from the evidence of Step 5: `bq.full_age_days` for `stale_bq`,
  `thesis.age_days` for `stale_thesis`, and for a fund the date in the `thesis_path` of its
  manifest row. An age that is not there is `unknown`.
- `[c]`: let the user choose tickers, then do `[a]` for those.

Wait for the user's choice, with no timeout. When no reply can come (an unattended run),
take `[s]`, write `defaulted: no reply` beside the stale note, and never present it as the
user's choice.

## Step 4: Market snapshot and split check

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step market
```

It fetches prices, run-day indicators, price structure, regime inputs and rates for every
holding, watchlist name and open order into `<RUN>/macro.json`, and checks it for missing
evidence and for splits.

**Non-zero exit: STOP before Step 5.** Relay the lines that name the cause:

- `STOP holding`: a held ticker has no usable price, or no close at the anchor session. The
  line says which outage it is.
- `STOP regime index`: SPY, QQQ or ^DJI has no close, so the regime cannot be read.
- `UNRECONCILED` with a **known split**: `portfolio-state.yaml` still has pre-split
  numbers. Copy the share count, the per-share `cost_basis` and every working order on
  that ticker from the broker, once the broker shows the adjusted position. Set
  `synced_as_of: <date>` on the holding (on each order, for a ticker that is not held).
  Write with the protocol of Step 9 and start the run over. The arithmetic in the line is
  a hint from the last pre-split log, not a verdict: a trade since then changes it.
- `UNRECONCILED` with an **unknown history**: run this step again. No split date exists to
  attest to, so a state sync cannot clear it.

After an `UNRECONCILED` line, also name the tickers under `pre_split_thesis` in
`<RUN>/.split_check.json`, so that the user can refresh those theses with the sync.

**On exit 0**, act on what it prints:

- `NOTE <ticker>` (watchlist or open order): no price, or no close at the anchor. It cannot carry a `buy`
  or `add` this run. Say so now: the log refuses such an entry at Step 8, after the user
  may have acted on it.
- `NOTE hollow structure`: the ticker is anchored, but its moving averages and drawdown are
  unknown, and it can carry no breakout-path entry.
- `NOTE quote`: relay it to the user together with every limit price that depends on it. A
  limit set from a stale quote does not fill.
- `NOTE regime gauge`: a principle that reads the gauge cannot conclude from it. If one of
  the user's principles reads VIX and `VIX.close` is null, STOP.
- **A pre-split thesis is reported at exit 0 too.** Read `pre_split_thesis` in
  `<RUN>/.split_check.json`. For `unknown_history`, run this step again (a thesis refresh
  does not touch the snapshot). For any other `reason`, run the ticker's thesis skill on a
  session after the split and then the block below, or author `hold` / `skip` on it and
  give that reason. Until then every order on it is refused, and so is a `buy`, `add`,
  `reduce` or `exit`. When a refresh stops on `cannot complete: WebSearch budget used up`,
  author `hold` / `skip` on that stock and on the stocks not yet refreshed; a fund's refresh
  needs no search. `carried_by_refusal` (a held fund whose refreshes keep refusing) names
  what clears it.

After a thesis refresh that follows this step, check the splits again:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step splits
```

To trade a ticker this step did not fetch, add it to the watchlist and start the run over.

## Step 5: Gather the evidence, then decide

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step prepare
```

It settles which tickers are funds, collects the evidence per ticker, and seals the
versions of the state, the policy, the theses and the ETF artifacts you decide on. If it
exits non-zero, STOP. After any analysis you refresh from here on, run `splits` and then the
block below. Read the new evidence, decide again on every ticker it touches (action,
rationale, orders), and do Step 6.

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step refresh
```

It stops when `portfolio-state.yaml` or the policy in `strategy.yaml` moved. Never run
`prepare` in its place: that would log decisions made on the old holdings as made on the new
ones.

Read `<captured-abs-ROOT>/prompts/portfolio-decide.md` and reason through it with this
context:

1. **Portfolio state**: the FULL content of `portfolio-state.yaml`, fields such as
   `nav_peak_usd` / `nav_peak_as_of` included: a drawdown principle reads them. Every
   decision on a ticker with an open order must reconcile that order in its rationale
   (keep / cancel / supersede).
2. **Policy**: `hard_constraints`, the numbered `soft_principles` and all of
   `principle_notes`, word for word from Step 2. The notes carry weight: `framework` says
   how to read the principles, `fundamental_break_definition` is the only mandatory-exit
   trigger, and `conflict_priority` and `leverage_policy` bind too.
3. **Market**: `<RUN>/macro.json`. Its `ticker_indicators` and `ticker_price_structure`
   govern entry timing and momentum, not the thesis's older `entry_favorability`. Price,
   indicators and structure can each be missing alone. The strategy's own regime reading
   uses the `regime_inputs` block, never the live `market` values.
4. **Per-ticker evidence**: `<RUN>/.evidence.json`. It has the state, the BQ summary with
   its degradation fields (`bq.validation_status` and `bq.degraded_categories` are the
   prompt's `meta.` fields of those names), and the path of the thesis. Read each
   `investment_thesis.json` it names in full. `data_freshness` and `freshness_note` are
   disclosure and not a gate: old fundamentals get a sentence in the rationale. A ticker
   with `no analysis available` is flagged as that in the log.
5. **Earnings window**: `orders.earnings_window_days` from `strategy.yaml` (default 7; say
   "defaulted"), and each ticker's `next_earnings_date`, resolved by the rule below.
6. **ETF manifest**: the `rows` in `<RUN>/.etf_manifest.json`, by `row_kind`:
   - `stock`: ordinary equity.
   - `etf_thesis`: a fund with a usable thesis. Use its `decision_context` as given;
     eligibility, readiness and merit were computed by code and are not yours to derive
     again or overrule. A fund has no BQ, ER, CE or earnings: rank it as an allocation
     candidate, not by CE.
   - `etf_refusal`: the fund cannot be entered. Say why (`entry_reasons` /
     `analysis_reasons`). If `decision_context` is present the fund is HELD, and those exit
     conditions are still in force: show them beside the current evidence.
   - `etf_unavailable`: no buy of this fund. State the fact and its `reason`, and do not
     judge the fund by its name.
   - `etf_unresolved`: its identity is unknown, and that blocks EVERY buy in the set, stock
     buys included. Say so. The remedy is the identity source, not a way around the gate.

   **A matched invalidation condition is not a mandate.** Only a fundamental break, judged
   as a whole under `fundamental_break_definition`, mandates a full exit. Without that
   judgement, a held ETF that may not be entered is limited to hold, reduce or exit, and
   one on the watchlist to skip.
7. **Splits**: `<RUN>/.split_check.json`. The price levels in a `pre_split_thesis` thesis
   support no trigger, entry or exit. For every ticker in `split_dates`, cleared ones
   included, each price level carried from a run dated before the split (the prior
   `invalidation_trigger`, `orders_proposed`, `rejected_orders`) is pre-split too:
   supersede it with that reason, and never read it as fired.

**Resolving `next_earnings_date`.** In the thesis or BQ `catalyst_calendar` and in
`events.json`, take the event whose own text denotes an earnings or results print, with the
nearest date on or after the run date. A print after the close today counts.

- Accept `date_precision` `confirmed` and `estimated`. The window is a soft deferral, so
  caution near a probable print is intended.
- The date is `unknown` only when no such event exists or the only match is `approximate`.
  Never infer it from the text of another event. An unknown date defers nothing.
- Carry the event's `source`, and `events.json:meta.generated_at` as its `as_of` (or
  `unknown`).
- With `events_refused` in the ticker's evidence the date can have moved: keep it, and say so
  in the decision and in `decisions.md`.

Produce one decision per ticker, with specific order recommendations.

## Step 6: Validate the orders

Send the proposed orders as one JSON array (`[]` when there are none):

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step orders <<'PROPOSED_ORDERS_JSON_EOF'
[{"ticker":"MU","action":"buy","type":"market","shares":50,"est_price":90.0}]
PROPOSED_ORDERS_JSON_EOF
```

**`VERDICT=accepted` (exit 0) is the only accepted validation.** Put the stress-test
results in your presentation, and relay every `WARNING` line word for word: a floor that
the user's own resting orders breach is a warning, never a violation, and until the log is
written the user sees it only here.

**`VERDICT=rejected` (exit 1)** is an expected signal. Collect every `VIOLATION` and every
`FAILED SCENARIO` first, then decide the fix; `cash_after` is rounded, so a real deficit
can read `-0.0`. Run the block again with the WHOLE revised array: it validates what you
send, not what the conversation says. After 3 failed attempts, show the user what is
unresolved and ask how to proceed. The log refuses a rejected set.

**Any other non-zero exit** is no verdict. Resend corrected JSON; STOP on a tool failure.

## Step 7: Present and iterate

Present the assessment, the decisions and the orders in the output format of
`portfolio-decide.md`, and answer questions. The user may:

- Change an order: revise the set and run Step 6 again.
- Confirm: the orders stay recommendations, which the user places by hand. If a proposed
  market SELL funds a buy in the same set, say **in this turn**: submit the sell first, and
  wait for the confirmed fill. The user may act now, and the log that carries the
  `execution_note` is not written yet.
- Report fills and ask you to update the holdings: use the protocol below.
- Ask for a missing analysis: run that skill, then refresh as Step 5 says.

### Holdings-update protocol

This is the ONLY way `portfolio-state.yaml` changes. Update positions only when the user
reports actual fills and asks for it. **Agree the change here; Step 9 writes it, after the
log.** The log refuses a run whose state file moved after Step 5.

**Whose fill it is decides, not when it landed:**

- Caused by the recommendations you are presenting now: defer it to Step 9. The log then
  records the recommendation the user acted on.
- Any other fill (completed before the run, or an older working order that filled during
  it): sync it as in Step 1 and **start the run over**. These decisions were made on
  holdings that are now wrong.

**The `nav_peak_usd` bookkeeping.** When a principle is anchored to the NAV peak (a
drawdown circuit breaker):

- **Ratchet**: if NAV (holdings × this run's prices + cash) is above the stored
  `nav_peak_usd`, raise `nav_peak_usd` and set `nav_peak_as_of`. This needs no fill and no
  confirmation, because a stale peak understates every later drawdown. SHOW the
  computation, prices included. It only goes up, and it touches no other field.
- **Reconfirmation**: if the peak or its date is missing, or the date is past the
  principle's staleness bound, the principle fails closed until the user reconfirms. Then
  set `nav_peak_as_of` to the run date, and raise `nav_peak_usd` if the user gives a higher
  value. This too waits for Step 9. If it changes the advice, start the run over after that.

**Agree the change:**

1. Show a before/after **diff** of the exact fields (`MU shares: 50 → 100`,
   `cash: 12000 → 3000`), `open_orders` included. The user confirms **that diff**, not a
   vague "looks good". The ratchet needs disclosure only.
2. Combine every pending change into ONE diff, carry it to Step 9; do not touch the file.

A pending write lives only in this conversation. Tell the user so: if the session ends or the
log is refused, a fill must be reported again, and a new NAV high can be lost.

## Step 8: Write the decision log

Do this on every run, once the orders are stable, whether or not the user has accepted
them. First send the decisions blob: only the fields you author. The schema is in
`portfolio-decide.md`, "Decision Log Output". All six keys are required, and
`candidate_scan` has content when `orders_proposed` is empty.

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step blob <<'DECISIONS_BLOB_JSON_EOF'
{"decisions": [], "orders_proposed": [], "follow_ups": [], "candidate_scan": {},
 "principle_audit_interpretation": "why any principle was not cited", "notes": []}
DECISIONS_BLOB_JSON_EOF
```

If it exits non-zero, fix what it names and send the whole blob again. Never patch the
file on disk. Then check two things that no script can check for you:

- **The two counts in the `WROTE` line** match what you authored. A blob that lost one
  entry still parses: send the whole blob again.
- **The printed `not_cited` list** agrees with your `principle_audit_interpretation`. If
  they disagree, your sentence is wrong and not the list: correct it and send the blob
  again.

Then write the log:

```bash
sh "<captured-abs-ROOT>/scripts/py.sh" -m scripts.portfolio_step log
```

Relay every `[WARN]` line. Tell the user where `decisions.json` and `decisions.md` are
(`<RUN>`), and that `user_confirmation` (now `pending`) and `execution_outcomes` are for **the
user** to fill after they act. Do not offer to fill them: they record real execution.

### If the log write refuses

No log exists, and the validator output is kept. Fix what the message names and run the
step again, with these exceptions:

- **The state or the policy changed during the run**, or `.decision_ctx.json` is missing
  or malformed: discard the run and start over, whatever remedy the message offers.
- **An ETF seal refusal**: the evidence behind an ETF buy changed after the validation.
  Go back to Step 6, which rejects only that buy. Drop it, validate the rest and log them.
  A sell is never withheld for this.
- **The remedy edits `portfolio-state.yaml`** (an absent `open_orders` key): this run is
  over. Make the edit as a Step 1 sync and start over. A pending change of this run is not
  applied; establish it again in the new run.

**Never write state to get past a refusal.** The message does not prove that the file is
unchanged. If a refusal cannot be repaired, the run ends with no log and no state write:
say so, and what the user must report again.

## Step 9: Deferred state writes

Do this only when Step 7 left a PENDING write and Step 8 wrote the log. Apply what was
agreed as **one write**, with no re-derivation and no additions:

1. Copy `portfolio-state.yaml` to `portfolio-state.yaml.bak`.
2. Write the combined change and nothing else.
3. Run the Preflight block again. If it fails, **restore the `.bak`**, then STOP and show
   the stderr. A malformed file left in place stops every later run.

After a restore the change is UNRESOLVED, not cancelled. Say which part:

- a **fill**: the broker moved and the file did not. Sync it before any analysis next run.
- the **ratchet**: nothing recovers it. The next run computes from its own NAV.
- a **reconfirmation**: the next run asks again.

Preflight checks the structure, not the numbers: `1000` for `100` passes it. The control
for wrong numbers is the diff the user confirmed, or the ratchet computation you showed.
