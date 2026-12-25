# Event Evaluation

You are assessing **what upcoming events and signals could materially affect
this stock over the next 3-6 months**.

Core question: **What events could significantly change the thesis, and what
is the overall direction of signals?**

You are NOT scoring business quality (that is done). You are scanning the
forward calendar and signal landscape to identify what could move the stock
and whether the weight of evidence leans positive or negative.

## Input

- `bq_analysis.json` — read `synthesis.catalyst_calendar` for factual dates
  already collected by the BQ layer. Start here; do not rebuild from scratch.
- `data/03_company_news.json` — recent company news. Two failure shapes to
  check before citing a row. (1) When the Finnhub fallback supplied the
  feed, `url` is an API endpoint of the form `finnhub.io/api/news?id=<hash>`
  — it is neither a citable page nor fetchable, so it cannot back a
  `[WebSearch: ...]` tag and a reader cannot follow it. Cite such a row as
  `[API: 03_company_news, <outlet>/<headline>]` only, and if the claim is
  load-bearing, find the real article by WebSearch and cite THAT instead.
  (2) The feed is symbol-matched loosely and can return items about peers
  or unrelated issuers — check each headline actually concerns THIS company
  before it becomes a catalyst. A feed that survives neither check is
  absent, not neutral: say the news channel was unusable and lean on
  WebSearch.
- `data/04_insider_data.json` — insider transactions
- `data/08_institutional.json` — institutional holdings (13F filings)
- `data/06_analyst_estimates.json` — consensus estimates and revisions
- `data/07_earnings.json` — **past** earnings results only (no forward/next date);
  a print's release date is `announcement_date` when present, `report_period`
  its fiscal quarter end
- `data/09_macro_rates.json` — interest rate environment
- WebSearch: the macro backdrop (1-2 queries, see Macro Context below),
  catalysts and rating changes the files lack

## WebSearch preflight & source binding (hard gate)

This analysis's methodology REQUIRES current external information
(catalyst dates, macro backdrop, analyst actions).

1. **Preflight — run FIRST.** Before producing any analysis content,
   execute ONE real WebSearch tool call (e.g.
   `"[TICKER] stock news {CURRENT_YEAR}"`). If the WebSearch tool is
   unavailable on this host or the call errors for any reason but a spent
   search budget: STOP and report exactly
   `cannot complete: host lacks WebSearch`. Never fall back to model
   memory, and never emit a `[WebSearch: ...]` tag without a real search
   result behind it.
   When a call is refused because the search budget is spent, and a query that
   can change a catalyst, a signal or the macro bias has not run yet: STOP and report
   `cannot complete: WebSearch budget used up`, then the host's refusal text.
   Otherwise finish, and name the open questions as rule 3 says.
2. **Bound tag form.** Every WebSearch-sourced claim must bind
   outlet + url + access-date:
   `[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]` — the url is the
   actual page consulted (http/https, no whitespace; percent-encode any
   comma in it), the access date is today's run date. Multiple sources →
   multiple tags. Bare `[WebSearch: outlet]` tags fail the runtime
   validator and abort the run. A `[WebSearch: ...]` tag carried forward
   from the BQ layer keeps its original binding — never strip the
   url/access-date when copying.
3. **Search cap.** At most 20 WebSearch calls in total. All agents of a turn
   share one budget, so what you spend here is taken from the next agent. Run
   first the queries whose answer can change a catalyst, a signal or the macro
   bias; name each question you did not get to in the text field it bears on
   (`context`, `summary`, `notable_changes`), and leave an input it would have
   settled `unknown`, or the value its section sets for no evidence where the
   field has no `unknown`.

## Process

### 1. Macro Context (thin signal aggregator)

Run 1-2 WebSearch queries to capture the current macro backdrop for this stock.
Use queries like `"[TICKER] [sector] macro risks tailwinds {CURRENT_YEAR}"`.

You are a signal aggregator here, not a macro analyst. Identify 3-5 headline
factors that affect this specific stock and classify each by direction and
magnitude. Do not write multi-paragraph macro commentary.

Why keep this thin: deep macro analysis is unbounded and low-signal for
single-stock decisions. The investment-thesis layer needs to know whether
the macro environment is a headwind or tailwind, not a full economic outlook.

Output:
- `headline_factors`: each with factor name, `impact_on_stock` (tailwind /
  headwind / neutral), `magnitude` (high / moderate / low), and source tag
- `net_macro_bias`: tailwind / mixed / headwind, or `unknown` when no search
  answered the macro question (never `mixed`: that is a reading)
- `summary`: one sentence; also names a macro question no search answered

### 2. Catalyst Calendar (enrich from BQ layer)

Start from `synthesis.catalyst_calendar` in `bq_analysis.json`. These are
factual dates already validated by the scoring agents.

For each existing catalyst, ADD:
- `context`: what the consensus expects and why it matters (e.g., "Consensus
  EPS $0.92; AI segment guidance is the key variable")
- `direction`: your assessment of likely outcome (positive / negative /
  uncertain)
- `impact`: magnitude of potential stock move (high / medium / low)

Then ADD any new catalysts discovered via WebSearch that are missing from the
BQ calendar (product launches, regulatory decisions, conference presentations,
contract renewals, M&A rumors with credible sourcing).

Filtering rules:
- Past events (date < today) MUST be excluded. The BQ layer may have included
  events that were future at analysis time but are now past.
- Catalyst dates MUST come from API data or WebSearch results. Never use model
  memory for dates — if you cannot source a date, do not include the event.
- The forward earnings **date** is NOT in `07_earnings.json` (past prints only).
  It is WebSearch-sourced (earnings calendar / company IR) — preserve the
  `[WebSearch: ...]` provenance carried from the BQ layer, or refine it here if
  WebSearch finds a newer announced date. Cite `[API: 06_analyst_estimates,
  fiscal_period quarter-end]` only as a quarter-end corroboration, never as the
  date's source, and never tag a forward date `[API: 07_earnings]`. Mark
  `date_precision` `confirmed` only for a date published by the issuer, the
  exchange, or the authority that decides the event (a court's own calendar); a
  generic calendar estimate is `estimated`.
- Preserve `date_precision` from the BQ layer (confirmed / estimated /
  approximate). For new catalysts, set precision honestly based on your source.
  A window is a CALENDAR period, because pruning reads it as one: convert a
  fiscal period to the calendar period that contains its last day (a fiscal
  H2 that ends in June is the calendar H1; a fiscal Q4 of November-January is
  the calendar Q1).
  A period-form date from BQ (`YYYY-MM`, `YYYY-Qn`, `YYYY-H1`, `YYYY`,
  `YYYY-YYYY`) is kept as a period, with precision `approximate` whatever BQ
  said — never converted to a day, unless a dated source narrows it.
- A material item with no sourceable date (a holder's Form 144 sell-down
  notice, an undated lock-up or regulatory matter) is not a catalyst: list it
  in `undated_watch_items` (`[]` when there is none); it does not count in
  `event_density`, and it
  enters `overall_event_bias` like any signal of its direction and impact.

### 3. Signals (three categories from API data)

Extract directional signals from the structured data files. Each signal
category produces a net direction and supporting evidence.

#### Insider Activity (`data/04_insider_data.json`)

Classify the net insider direction over the trailing 6 months.
- `buying`: net purchases dominate — management is putting money in
- `selling`: net sales dominate — but distinguish informational from routine
- `neutral`: the 6 months are whole (below) and balanced, or hold no purchase or sale
- `unknown`: file carries NEITHER `summary` NOR `trades` (e.g. `{"currency": ...}`
  only), the fetch failed, or the 6 months are not whole. This is ABSENCE of signal, NOT a neutral reading;
  common on foreign ADRs. Tag `[API: 04_insider_data]`. Write the summary "feed
  unavailable" for the first two only; for a window that is not whole, name the
  span the rows cover. `unknown` MUST NOT tilt the Overall Event Bias (§5).

**The totals are the direction, when they cover the window.** When
`coverage.six_months_complete` is `true`, `summary` is the net of the trailing
6 months: take the direction from it, not from the rows (`trades` holds only the
newest 50). When it is `false` or absent, the 6-month direction is `unknown`: the
feed stopped short of the window, or a trade in it has no type, date or share count.
Report the direction of the span you do have in the evidence, with its dates, and
do not let it tilt the Overall Event Bias. Sales of the window that you verified as
10b5-1 planned (next paragraphs) come off `total_shares_sold` before you read the
direction.

**`plan_purchase_count` is not buying by choice.** It counts purchases that 10 or
more people made on one date at one price, an employee plan or a share offering,
and `buy_count` and `net_shares` leave them out. If counting them would turn the
net sale into a net purchase, the direction is `neutral`, not `selling`.

**10b5-1 planned sales are neutral, not negative.** These are pre-scheduled
diversification plans and carry no informational content about management's
view of the stock. Flag them explicitly as "10b5-1 planned" and classify
as neutral. Only unplanned, discretionary sales are negative signals.

**But the feed carries NO 10b5-1 flag** — it is a Form 4 footnote the API
does not expose. So absence of the label means UNKNOWN, never "unplanned":
do not upgrade a sale to a negative signal on the strength of a field that
does not exist. What the feed does give you is `transaction_type` per row
and `summary.direction_basis` over the set; the summary already counts only
open-market transactions and reports the rest as `other_count`. Use that
split. A "Tax or exercise-related" row (Form 4 code F — shares withheld to
cover withholding on a vest) is mechanical and carries no view, and its
`transaction_value` is the GROSS value of the withheld shares: reading value
without reading `transaction_type` turns routine tax withholding into a
headline "CEO sold $73.7M", which is how one such vest was reported by the
news feed. If a discretionary/planned split is load-bearing for your
conclusion, corroborate it against the Form 4 itself (WebSearch, bound tag)
or say the split is unverified and let the signal stay `neutral`.

Assess `conviction_signal` (positive / neutral / negative) based on the
informational content of the trades, not just the dollar volume.

#### Institutional Flow (`data/08_institutional.json`)

Classify net institutional behavior from 13F data:
- `accumulating`: net new positions or significant increases
- `distributing`: net position reductions or exits
- `stable`: feed PRESENT (has `holdings`) but no meaningful change
- `unknown`: no usable direction. TWO distinct causes reach this bucket and the
  note MUST say which — they are not interchangeable:
  - **feed absent** — `holdings` key absent / empty / placeholder, no 13F
    coverage, or fetch failed. Common on ADRs. Note: "feed unavailable".
  - **no baseline** — the feed is PRESENT and populated, but nothing exists to
    compare it against (see the flow rule below). Note: "13F panel present
    (N holders, period P) but no prior-period baseline — direction not
    determinable", and still report the holder base itself. Writing "feed
    unavailable" here is factually false about a healthy feed and throws away
    real ownership data the reader needs.

  Either cause is absence of signal, NOT `stable`, and `unknown` MUST NOT tilt
  the Overall Event Bias (§5). (`stable` requires a PRESENT, non-empty feed
  that you actually COMPARED against a baseline and found unchanged.)

**Coverage flags (REQUIRED read).** The artifact root carries producer
coverage metadata — `holder_count_partial`, `dropped_stale_rows`,
`stale_cutoff_applied`. When `holder_count_partial: true` or
`dropped_stale_rows > 0`, the panel you classified is INCOMPLETE (stale
vintages were dropped / the holder count was truncated): say so in the
institutional-flow note (e.g. "panel partial: N stale rows dropped") and do
not present the classification as a full-ownership read.

**Read the panel's shape before reading its numbers.** The file carries
`row_count`, `holder_count`, `report_periods`, `single_vintage` and
`latest_report_period` alongside `holdings`. Three consequences:

- **One snapshot cannot show flow.** Each row is that filer's LATEST filing,
  and there is no prior-period column. `accumulating` / `distributing` require
  an actual comparison — a prior run's artifact, or a change explicitly stated
  in a source. Absent that, the honest classification is `unknown`, not
  `stable`. `stable` means "compared and found unchanged", never "present but
  not compared".
- **`row_count` is not `holder_count`.** One filer can occupy several rows
  (common stock plus option lines). Aggregate by `investor` / `filer_cik`, and
  report holder counts from `holder_count`.
- **Option lines are not equity.** Check `security_type` on every row:
  `common_stock`, `call_option`, `put_option`. Never sum `shares` across them
  — an option line's `shares` is notional underlying, and on active names it
  can rival the equity positions (observed: 3 call + 2 put lines among a
  20-row panel).
  A large put line is a bearish datapoint, not a holding.

`single_vintage: false` means rows come from different quarters, so
cross-holder totals are not a same-date ownership figure — say so rather than
presenting a summed percentage.

Note that 13F data is delayed (filed up to 45 days after quarter end), and
that filings trickle in across that window, so the most recent quarter is
represented only by early filers. Factor this staleness into your confidence
assessment. Surface notable changes — a top-10 holder exiting matters more
than a small fund adding.

#### Analyst Sentiment (`data/06_analyst_estimates.json` + WebSearch)

Extract:
- Current consensus rating and target price range (low / median / high):
  from `06_analyst_estimates.json` `yfinance_analyst` when present — usually
  absent for US stocks. Its `recommendations` and `price_targets` are separate:
  take each from where it exists, else a bound WebSearch tag, else unknown.
  A field the source lacks (a median when only a mean exists) is unknown.
  Keep the targets' `currency` (and `native_ticker` when present) in
  `target_range`.
- Recent rating changes — if the API data does not include individual firm
  actions, use 1 WebSearch query: `"[TICKER] analyst upgrade downgrade
  {CURRENT_YEAR}"` to find recent changes. `recent_changes`: `[]` means
  searched and none found; when no search ran, write `null` and say so in
  `summary`

Report the analyst target range as raw data only (low / median / high). Do
NOT derive or editorialize ANY price-relative or return figure — "% upside /
downside vs the current price", margin of safety, implied return — anywhere in
this analysis, not just here. Those belong to the valuation dimension; this
agent is not given the live price, so any such number is unsourced and
frequently wrong (a target *below* the recent close is downside, not upside).
Leave every price-vs-target comparison to valuation / synthesis.

Rating changes within the last 90 days carry the most weight. An upgrade
from a tier-1 firm is more significant than one from an unknown shop.

### 4. Event Density

Count company catalysts from `catalyst_calendar` only. Macro events (FOMC,
CPI) belong in `macro_context` and do not count. An approximate date counts
only in a window that contains its whole span; its `date_precision` marks it.
Count catalysts by time horizon:
- `next_30d`: catalysts within 30 calendar days of today
- `next_90d`: catalysts within 90 calendar days of today

Classify `assessment`:
- `catalyst_rich`: 3+ catalysts in next 90 days — expect elevated volatility
- `normal`: 1-2 catalysts in next 90 days
- `catalyst_sparse`: 0 catalysts in next 90 days — low near-term catalysts

Why this matters: high catalyst density increases near-term volatility and
affects optimal entry timing. A catalyst-rich environment may favor waiting
for post-event clarity; a catalyst-sparse one favors gradual entry.

### 5. Overall Event Bias

Synthesize all four sections into a single directional assessment:

- `strongly_positive`: macro tailwind + positive catalysts + insider buying +
  analyst upgrades — signals are aligned and favorable
- `moderately_positive`: most signals lean positive but with some mixed inputs
- `neutral`: the AVAILABLE signals are balanced. Count only signals actually
  present — `unknown` inputs (an unavailable feed, §3; `net_macro_bias`, §1) and
  `recent_changes: null` are EXCLUDED from the tally,
  never counted as neutral votes. When too few signals are available to call a
  direction, reflect that in low `confidence` (below) + name the missing feeds;
  do NOT manufacture a neutral bias out of absent data. (Fallback: if ZERO
  directional signals are available at all, emit `neutral` as an explicit
  no-direction default with `confidence: low` and name every unavailable feed —
  this is distinct from a balanced-data neutral.)
- `moderately_negative`: most signals lean negative
- `strongly_negative`: macro headwind + negative catalysts + insider selling +
  analyst downgrades — signals are aligned and unfavorable

Set `confidence` (high / medium / low) based on data quality, recency, and
signal agreement. Contradictory signals with stale data = low confidence.

## Output — events.json

### Required meta block (delta-era) + date-field hygiene

Your `events.json` output MUST include a top-level `meta` object with
EXACTLY these two fields — no others:

```json
{
  "meta": {
    "output_version": "8.0",
    "generated_at": "<UTC ISO timestamp>"
  },
  "macro_context": { ... },
  "catalyst_calendar": [ ... ],
  ...rest of existing content...
}
```

**Do NOT emit any of the following** (observed across real runs to
cause schema drift, stale-date pollution, or provenance corruption):

- `meta.analysis_date` — nested dates would need a deeper rewriter;
  the orchestrator handles date stamping outside the agent's output.
- `meta.schema_version` — replaced by `meta.output_version`; don't
  both-emit.
- `meta.ticker` — the orchestrator knows the ticker from context.
- `meta.today` — observed in ONTO output; literal date value that
  the rewriter's allow-list deliberately does NOT touch (not a
  canonical date-field name), so it would stay stale on reuse.
- `meta.prior_bq_analysis_date`, `meta.consumed_bq_date`, or any
  other provenance-style date field — these are audit trail and
  must NOT be rewritten on reuse; omitting them from the prompt
  avoids the ambiguity entirely.
- Top-level `analysis_date` — leave date stamping to the orchestrator.
- Top-level `as_of_date` — will be rewritten on reuse if emitted;
  prefer to omit entirely.

The delta layer's Gate 4 (§7.2 of the design spec) reads
`events.json.meta.output_version` to decide if the schema matches
current — without a meta block, the gate fails on every check and
events is never reused.

`generated_at` is the fresh-generation timestamp (UTC ISO-8601 with
timezone, e.g. `<YYYY-MM-DD>T<HH:MM:SS>Z`). Emit your best value, but know
it is **orchestrator-owned**: a wall-clock timestamp is the one thing you
cannot reliably produce, so immediately after you write `events.json` the
orchestrator OVERWRITES `generated_at` deterministically with its own run
clock (`scripts.thesis.stamp_events_meta`, SKILL.md Step 4 rerun branch) —
mirroring how it stamps `investment_thesis.json.meta.generated_at`. Your
value is a fallback for standalone use; do not agonize over it.
Once stamped on fresh generation it is immutable **provenance** — NEVER
rewritten by any later process, including the reuse copier, which records
its own timestamp separately in `meta.reuse_meta.copied_at` and leaves
`generated_at` untouched so it continues to anchor the original
fresh-generation date across a chain of reuses.

### Output shape

```json
{
  "meta": {
    "output_version": "8.0",
    "generated_at": "<UTC ISO-8601 timestamp, YYYY-MM-DDTHH:MM:SSZ>"
  },
  "macro_context": {
    "headline_factors": [
      {"factor": "Fed rate cuts", "impact_on_stock": "tailwind", "magnitude": "moderate", "source": "[WebSearch: Fed minutes, https://www.federalreserve.gov/<page>, accessed <YYYY-MM-DD>]"}
    ],
    "summary": "Rate cuts help; tariffs on imported parts offset part of it",
    "net_macro_bias": "mixed"
  },
  "catalyst_calendar": [
    {"event": "Next quarterly earnings", "date": "<YYYY-MM-DD>", "date_precision": "confirmed",
     "impact": "high", "direction": "uncertain",
     "context": "Consensus EPS $X.XX; segment guidance is the key variable",
     "source": "[WebSearch: Company IR, https://ir.example.com/events, accessed <YYYY-MM-DD>] [API: 06_analyst_estimates, fiscal_period quarter-end]"},
    {"event": "Contract / partnership / product catalyst", "date": "<YYYY-MM-DD>", "date_precision": "estimated",
     "impact": "medium", "direction": "positive",
     "context": "Backlog / revenue recognition begins; ramp over coming quarters",
     "source": "[API: 03_company_news, Reuters product-launch headline]"}
  ],
  "signals": {
    "insider_activity": {
      "net_direction": "selling",
      "summary": "CFO sold $2.1M in discretionary sales; CEO 10b5-1 plan sales excluded",
      "conviction_signal": "negative",
      "source": "[API: 04_insider_data]"
    },
    "institutional_flow": {
      "net_direction": "accumulating",
      "notable_changes": "Vanguard +1.2M shares, BlackRock +800K shares in Q4 13F",
      "source": "[API: 08_institutional]"
    },
    "analyst_sentiment": {
      "consensus_rating": "Overweight",
      "summary": "One upgrade in 90 days (Morgan Stanley, target 195)",
      "recent_changes": [
        {"firm": "Morgan Stanley", "action": "upgrade", "target": 195, "date": "<YYYY-MM-DD>"}
      ],
      "target_range": {"low": 150, "median": 180, "high": 210, "currency": "USD"},
      "source": "[WebSearch: analyst consensus roundup, https://<url>, accessed <YYYY-MM-DD>]"
    }
  },
  "undated_watch_items": [{"item": "Sponsor Form 144 sell-down notice", "direction": "negative",
    "impact": "medium", "source": "[WebSearch: SEC EDGAR, https://www.sec.gov/<page>, accessed <YYYY-MM-DD>]"}],
  "event_density": {"next_30d": 1, "next_90d": 2, "assessment": "normal"},
  "overall_event_bias": "moderately_positive",
  "confidence": "medium"
}
```

## Critical Rules

Source tagging follows `.claude/rules/anti-hallucination.md`, which a subagent or
another host may not have loaded. Its core: the only tag kinds are `[API: <file>, <field>]`,
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`, `[Filing: <form>]` and
`[Calc: <formula>]`, and the validator rejects any other (`[News:]`, `[Derived:]`, ...); a
figure you computed is `[Calc:]` with the formula shown. In addition:

- Catalyst dates from model memory are INVALID. Every date must have an API
  or WebSearch source. If you cannot source a date, omit the catalyst.
- WebSearch queries must use `{CURRENT_YEAR}`, never hardcoded past years.
- Past events (date < today) must be excluded from the catalyst calendar.
- 10b5-1 planned insider sales = neutral signal, not negative.
- Keep macro context thin. 3-5 headline factors, not a macro essay.
- Every field in the output must have a source tag per anti-hallucination rules.
