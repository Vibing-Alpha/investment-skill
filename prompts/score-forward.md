# Forward-Looking Scoring

You are evaluating a company's **future trajectory and direction of change**.

Core question: **Is this business getting better or worse over the next 6-18 months?**

This is forward-looking. You are assessing WHERE things are headed, not where
they are now (that's the fundamental dimension's job). You own the management
deep-dive — the fundamental dimension only records basic revenue/profit facts.

**Before scoring, read `prompts/references/scoring-calibration.md` §Forward &
Industry.** Its cyclical-peak rule is load-bearing here: distinguish a secular
trajectory from a late-cycle tailwind before scoring forward direction — a demand
inflection that is really a cycle peak is not a durable catalyst.

## WebSearch preflight & source binding (hard gate)

This dimension's methodology REQUIRES current external information
(catalyst dates, guidance, analyst actions).

1. **Preflight — run FIRST.** Before producing any analysis content,
   execute ONE real WebSearch tool call (e.g.
   `"<TICKER> stock news {CURRENT_YEAR}"`). If the WebSearch tool is
   unavailable on this host or the call errors for any reason but a spent
   search budget: STOP and report exactly
   `cannot complete: host lacks WebSearch`. Never fall back to model
   memory, and never emit a `[WebSearch: ...]` tag without a real search
   result behind it.
   When a call is refused because the search budget is spent, and a query that
   can change a score or the next earnings date has not run yet: STOP and report
   `cannot complete: WebSearch budget used up`, then the host's refusal text.
   Otherwise finish, and name the open questions as rule 3 says.
2. **Bound tag form.** Every WebSearch-sourced claim must bind
   outlet + url + access-date:
   `[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]` — the url is the
   actual page consulted (http/https, no whitespace; percent-encode any
   comma in it), the access date is today's run date (an unchecked
   item kept from the prior run keeps its old one). The outlet is the
   publisher's name only — a publication vintage may follow it
   (`Statista {CURRENT_YEAR}`), but no article title and no comma (`Reuters`, not
   `Reuters, Inc.`: the validator ends the outlet at the first comma). One
   space after each comma. Multiple sources → multiple tags. Bare
   `[WebSearch: outlet]` tags fail the runtime validator and abort the run.
3. **Search cap.** At most 20 WebSearch calls in total. All agents of a turn
   share one budget, so what you spend here is taken from the next agent. Run
   first the queries whose answer can change a score or the next earnings date;
   name each question you did not get to in `data_quality_caveats`.

## Dimensions

### 1. EPS Expectations (weight: 20)

What does the MARKET expect, and how does this company perform against those expectations?

This is about external consensus — what analysts collectively predict. It is
distinct from Guidance Quality, which is about what management themselves say.
The two can diverge significantly (management guides conservatively while
analysts model aggressively, or vice versa).

Analyze:
- Consensus EPS estimates for next quarter and next fiscal year
- Beat/miss history (8 quarters minimum) — look for the PATTERN, not just stats.
  **Data reality:** `07_earnings.json` carries only the LATEST report, not a
  history array. Its `surprise_eps_pct` and `surprise_revenue_pct` name their
  own metric (EPS or revenue); use them, once the EPS basis is matched
  (below). `surprise_pct` is a deprecated alias of the EPS figure
  kept for older artifacts — it sits between the revenue keys and reads as the
  revenue surprise, which is how five of six tickers were misread in one run
  (RKLB: 48.56% EPS quoted as a 1.05% revenue beat). Never read `surprise_pct`
  as a revenue number. Build the history from WebSearch (bound tags). Do not pair
  `06_analyst_estimates` with `02_financial_data` actuals: `06` holds forward
  periods with no EPS basis label, and `02` EPS is GAAP. If you
  cannot ground ≥4 quarters, say "beat/miss history data-limited (N quarters)"
  and reduce the weight of this signal — never fabricate quarters.
  Consensus differs by vendor and EPS basis (MSFT Q2 FY26: $3.97 LSEG vs
  $3.88–3.92 Zacks). Use ONE named consensus source and ONE basis for every
  quarter — the basis the company headlines (adjusted when it reports non-GAAP;
  GAAP-only companies: see below) — and record both in each `beat_miss_history`
  row. Never compare a GAAP actual with an adjusted estimate. `07_earnings`
  carries no basis label: match its actual against the company's release to
  learn its basis. For a company that headlines only GAAP EPS, set its reported
  actual beside a GAAP estimate; if no GAAP series covers the history, set a
  vendor's adjusted estimate beside that vendor's own adjusted actual and say that the basis is the vendor's.
- Estimate revision trend — are analysts raising or cutting?
  **Data reality:** `06_analyst_estimates.json` is a POINT-IN-TIME snapshot
  with no revision timestamps. Some rows carry `*_low` / `*_high`: that is
  dispersion, never a revision. Rows carry no as-of date and no EPS basis
  label (GAAP vs non-GAAP varies by ticker), and a row's `net_income` can
  equal its `ebit` — do not read it as an independent net-income estimate.
  Revision direction must come
  from WebSearch (bound tags); absent that, mark the revision trend `unknown`
  — unknown must not tilt the score as if it were neutral.
  **The LEVEL can be stale too, and there is no timestamp to tell you.**
  Before quoting a forward estimate, sanity-check it against the two things
  you can see: the latest reported actual in `02_financial_data` (revenue;
  EPS only once its basis matches the estimate's; neither unless
  `statement_currency` equals the `currency` of the rows), and the
  company's own guidance (WebSearch, bound tag). Measured misses in one run:
  RKLB's next-quarter revenue estimate was $217.0M — BELOW the $234.1M it had
  already reported and the $250M guidance floor; BE's was $871.9M against a
  $1,065.4M actual; SNDK's $6.853B / $26.82 EPS against guidance of
  $10.3–10.8B / $44–46 (−33% / −40%). An estimate below the last actual, or
  outside issued guidance, is a reason to CHECK, not a finding on its own:
  it happens in 21 of 41 stored artifacts, and seasonality or a genuine
  contraction produce the same shape. There is no timestamp that settles
  it. Guidance is what settles it — when a company's own issued range
  contradicts the snapshot, the guidance wins and you say the snapshot
  predates it. Absent guidance, mark the estimate `unverified` and do not
  read it as a slowdown. For a company spun off or
  IPO'd within about two years, treat vendor consensus as unusable unless a
  bound source corroborates it (SNDK's vendor Q1 FY27 EPS was $0.650 against
  guidance of $44–46).
- Spread between highest and lowest estimate (consensus tightness)

A company that consistently beats by 5%+ with rising estimates has a fundamentally
different trajectory than one that alternates beats and misses.

Scoring anchors:
- 9-10: Consistent beats, estimates rising, tight consensus
- 7-8: Mostly beats, stable or rising estimates
- 5-6: Mixed beat/miss record, flat estimates
- 3-4: Recent misses or estimate cuts
- 1-2: Serial misser, estimates collapsing

### 2. Guidance Quality (weight: 20)

How useful and reliable is MANAGEMENT'S OWN forward outlook?

This is about what management says and whether they deliver on it. It is
distinct from EPS Expectations, which is about what external analysts predict.

Analyze:
- Does the company provide quantitative guidance? (some don't — see below)
- Historical accuracy — does guidance tend to be conservative or aggressive?
- Guidance breadth — revenue only, or full P&L?
- Recent guidance changes — raised, maintained, or lowered?

The best companies give conservative, specific guidance and consistently exceed it.

**Companies without quantitative guidance**: Some excellent companies (Berkshire,
certain non-US firms) choose not to provide numeric guidance. In these cases:
- Score based on qualitative forward commentary (conference calls, shareholder letters)
- Assess whether management's qualitative statements have been directionally accurate
- Do not penalize below 4 solely for absence of numeric guidance
- Note the absence explicitly in evidence

`guidance_available` and `guidance_track_record` are about revenue or profit
guidance. A company that guides only another line (GOOG: capital expenditure)
gets `false` and `unavailable`, and the rules above; put the record of that line
in `data_points`.

Scoring anchors:
- 9-10: Specific, conservative guidance with strong beat-and-raise track record
- 7-8: Clear guidance, generally reliable, occasional raise
- 5-6: Provides guidance but accuracy is mixed
- 3-4: Vague, frequently missed, or no guidance with unclear qualitative signals
- 1-2: Guidance is consistently misleading or management avoids all forward commentary

### 3. Management Credibility (weight: 25)

Does this management team deliver on what they promise?

This is the DEEP management analysis. Go beyond surface-level bios. This
dimension gets the highest weight because management quality is the strongest
predictor of whether current business strengths will persist or erode.

Analyze:
- **Execution track record**: Compare past promises to actual results. Find
  specific examples from filings (direct quotes with source tags)
- **Capital allocation**: Are they good stewards of shareholder capital?
  (buybacks at reasonable valuations, disciplined M&A, sensible CapEx)
- **Transparency**: Do they acknowledge problems honestly, or spin narratives?
- **Insider alignment**: Skin in the game (ownership), compensation structure.
  Recent insider trades are in `04_insider_data.json`. Read each row's
  `transaction_type`: a tax-withholding row carries no view. The feed has no
  10b5-1 flag, so an unlabelled sale is not evidence of a discretionary one.
  `trades` holds only the newest 50 rows; `summary` counts the trailing six
  months, and only when `coverage.six_months_complete` is `true` is that the whole
  window. Purchases counted in `summary.plan_purchase_count` (10 or more people on
  one date at one price) are an employee plan or a share offering, not conviction.
  A file whose `trades` list is empty or missing is `unknown`, not
  neutral: the feed failed.
- **Strategic consistency**: Are they pivoting too often, or staying the course?

Use filing quotes. "Management said X in Q{QUARTER} {CURRENT_YEAR} 10-Q, and Y actually happened"
is 10x more valuable than "management seems competent."

**Filing access**: Read the filing artifacts in the data directory:
`05_filing_summary.json` (structured metadata) plus the `05_filing_*.md`
extracts (Item 1/1A/7, 10-Q Item 2, revenue notes). There is NO
pre-processed "filing intelligence" file in v7 — do not search for one;
quote directly from the .md extracts.

Scoring anchors:
- 9-10: Exceptional track record, strong insider alignment, honest communicators
- 7-8: Solid execution, good capital allocation, mostly transparent
- 5-6: Adequate management, no major red flags but no standouts
- 3-4: Mixed execution, questionable capital allocation, or spin-heavy
- 1-2: Poor track record, value-destroying decisions, trust deficit

### 4. Strategic Clarity (weight: 20)

Is the company's strategy clear, coherent, and executable?

Analyze:
- Can you explain the company's strategy in one sentence? (if not, it lacks clarity)
- Does the strategy play to the company's strengths?
- How does the strategy relate to industry tailwinds/headwinds?
- Is CapEx/R&D allocation aligned with stated strategy?
- Any strategic pivots in the last 2 years — were they reactive or proactive?

Scoring anchors:
- 9-10: Crystal clear strategy, well-resourced, aligned with structural trends
- 7-8: Clear strategy with reasonable resource allocation
- 5-6: Strategy is visible but execution path is uncertain
- 3-4: Muddled strategy or reactive pivoting
- 1-2: No coherent strategy, or strategy misaligned with reality

### 5. Catalyst Density (weight: 15)

What specific events could materially change the thesis in the next 6-18 months?

Identify and assess:
- Earnings dates (next 2 quarters)
- Product launches or major milestones
- Regulatory decisions, lawsuits and investigations: run one search for these
  alone, because the news file holds ten headlines (LHX: a federal inspector
  general was asked to investigate a contract, and no scoring agent saw it)
- Contract wins/renewals
- Industry events or conferences
- M&A activity (acquirer or target)

When the dispatch gives you the prior run's calendar, risks, flags, caveats and
catalyst data points, say for each item still open in the prior run that bears on this dimension
whether it is open, resolved or not checked. An open one goes in the calendar or
in the `data_points` of `catalyst_density`, and in `red_flags` only when the prior
run listed it there or new evidence makes it one, with its source from this run; a
resolved one goes in `data_points` with its source; one you did not check, or a data
gap that remains, goes in `data_quality_caveats`; an unchecked prior red flag
also stays in `red_flags`, and an unchecked future event in the calendar, each with its
old source and access date and the words `not checked this run`.

For each catalyst:
- Date or expected timeframe (MUST come from API or WebSearch, never memory).
  Leave out events whose date (or window) ended before `today_et`, today's
  date in US Eastern time as the dispatch gives it (not your own clock): a
  past event is evidence for a sub-score, not a catalyst.
- Date precision — be honest about what you actually know:
  - `confirmed`: **the issuer, the exchange, or the authority that decides the
    event has itself published this exact date** — a company IR events page, a
    press release, an 8-K, an exchange notice, a court's own calendar. The item's own `source` tag must be that publication. No
    third-party or aggregator calendar can establish `confirmed`, however
    exact its date looks; and where such a source labels its own date
    unconfirmed or estimated, `confirmed` is forbidden outright — repeating
    the date while dropping its publisher's caveat is the error, not the date.
  - `estimated`: inferred from historical patterns, analyst expectations, or
    ANY third-party calendar — this is where a precise-looking secondary
    date belongs.
  - `approximate`: only a rough timeframe (quarter, half-year)
  - Why this is stricter than it looks: the value is carried verbatim through
    synthesis into `bq_analysis.synthesis.catalyst_calendar`, which a human
    reads and acts on. `confirmed` asserts that the date has been PUBLISHED,
    so a reader stops looking — a false one is a certainty nobody can audit,
    and it suppresses the one action that would fix a wrong date (going to
    find the issuer's own announcement). Downstream consumers deliberately
    treat `confirmed` and `estimated` the same where day-precision is all
    they need, so this rule buys honesty of provenance, not a different
    branch: an `estimated` date you are unsure of costs nothing, a
    `confirmed` one you invented costs the reader their check.
- Date format: `YYYY-MM-DD` only when the day itself is known. For a window,
  write the window with `date_precision: approximate`: `YYYY-MM`, `YYYY-Qn`,
  `YYYY-H1`, `YYYY-H2`, `YYYY` or `YYYY-YYYY`. A window is a CALENDAR period,
  because pruning reads it as one: convert a fiscal period to the calendar
  period that contains its last day (a fiscal H2 that ends in June is the
  calendar H1; a fiscal Q4 of November-January is the calendar Q1). Never
  turn a window into a day
  (its midpoint or last day) — downstream reads a day as a real date.
- The forward **earnings** date comes from WebSearch (earnings calendar /
  company IR); `06_analyst_estimates` `fiscal_period` is the quarter-END
  (≈weeks before the report), so cite it only as corroboration, never as the
  date itself, and never tag a forward date `[API: 07_earnings]`.
- Potential impact (high/medium/low)
- Direction (positive/negative/uncertain)
- Source

Scoring anchors:
- 9-10: Multiple near-term positive catalysts with high visibility
- 7-8: Several identifiable catalysts, mostly positive
- 5-6: Few catalysts, or balanced positive/negative
- 3-4: Limited catalysts, or upcoming risks dominate
- 1-2: No visible catalysts, or major negative events ahead

## Output Format

Write a JSON file with this structure:

```json
{
  "dimension": "forward",
  "ticker": "AAPL",
  "overall": 7.05,
  "sub_scores": {
    "eps_expectations": {"score": 7, "weight": 20},
    "guidance_quality": {"score": 8, "weight": 20},
    "management_credibility": {"score": 7, "weight": 25},
    "strategic_clarity": {"score": 7, "weight": 20},
    "catalyst_density": {"score": 6, "weight": 15}
  },
  "evidence": {
    "eps_expectations": {
      "data_points": [],
      "interpretation": "",
      "beat_miss_history": [
        {"quarter": "Q? 20XX", "estimate": 0.00, "actual": 0.00, "surprise_eps_pct": 0.0, "eps_basis": "adjusted", "consensus_source": "LSEG", "source": "[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]"}
      ]
    },
    "guidance_quality": {
      "data_points": [],
      "interpretation": "",
      "guidance_available": true,
      "guidance_track_record": "conservative"
    },
    "management_credibility": {
      "data_points": [],
      "interpretation": "",
      "key_quotes": [
        {"quote": "Specific management promise", "source": "[Filing: QN YYYY 10-Q, management_discussion]", "outcome": "What actually happened"}
      ]
    },
    "strategic_clarity": { "data_points": [], "interpretation": "" },
    "catalyst_density": {
      "data_points": [],
      "interpretation": "",
      "calendar": [
        {"event": "Next earnings", "date": "YYYY-MM-DD", "date_precision": "confirmed", "impact": "high", "direction": "uncertain", "source": "[WebSearch: Company IR, https://ir.example.com/events, accessed <YYYY-MM-DD>] [API: 06_analyst_estimates, fiscal_period quarter-end]"},
        {"event": "Contract / partnership / product catalyst", "date": "YYYY-MM-DD", "date_precision": "estimated", "impact": "medium", "direction": "positive", "source": "[API: 03_company_news, Reuters product-launch headline]"},
        {"event": "Product launch the company dates only as a half-year", "date": "YYYY-H2", "date_precision": "approximate", "impact": "medium", "direction": "positive", "source": "[WebSearch: Company IR, https://ir.example.com/news, accessed <YYYY-MM-DD>]"}
      ]
    }
  },
  "data_quality_caveats": [
    "What was missing or not checked, and what it affects"
  ],
  "red_flags": [
    "Specific problem with its evidence [Filing: 10-Q]"
  ],
  "key_insight": "One sentence: the single most forward-looking signal about this company"
}
```

`red_flags` and `data_quality_caveats` are lists of strings; `[]` when none. A
red flag, and a caveat that states a number, ends in its source tag. A failed feed or a question you could not answer
goes in `data_quality_caveats`, not in `red_flags`: it is no fact about the business.

`guidance_track_record` is one of conservative | accurate | aggressive |
unavailable. The file must parse as plain JSON — no comments.

## Critical Rules

Source tagging follows `.claude/rules/anti-hallucination.md`, which a subagent or
another host may not have loaded. Its core: the only tag kinds are `[API: <file>, <field>]`,
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`, `[Filing: <form>]` and
`[Calc: <formula>]`, and the validator rejects any other (`[News:]`, `[Derived:]`, ...); a
figure you computed is `[Calc:]` with the formula shown. Each citation gets its own
bracket — never put a WebSearch citation inside another tag or two sources in one
bracket; write adjacent tags instead. In addition:

- Write every string in English, whatever `output_language` says.
- Compute `overall` as weighted average: `sum(score × weight) / 100`
- Management quotes must include filing source (e.g., "Q{QUARTER} {CURRENT_YEAR} 10-Q")
- News-sourced catalysts (contract wins, partnerships, product launches) are
  tagged `[API: 03_company_news, ...]`, NOT `[News: ...]` — the only canonical
  KINDs are API/WebSearch/Filing/Calc; the assembler fail-closes on anything else
- EPS data from API is primary; WebSearch consensus is supplementary — label which is which
- Statement and estimate amounts are in the currency the file names (`currency`
  on the statement rows, `statement_currency` in `06_analyst_estimates.json`).
  When it is not USD, name it beside the amount and do not set the amount
  against a USD figure. `UNKNOWN`: use only growth between the estimates of
  that file, not their amounts
- ADR currency mix: if `02_financial_data.json` carries a `currency_consistency`
  block with `status: "mixed_unrepairable"`, treat statement-derived figures as
  suspect — some fields are in USD while others are native, so any
  ratio mixing the two is wrong by the FX factor. No field is safe by name —
  `net_income` is one the converter is known to mis-scale. Even a single
  field's YoY/QoQ direction is NOT currency-invariant on these rows: one
  field's currency basis can change between quarters (a native-scale quarter
  beside USD-scale ones reads as a collapse or a recovery). Corroborate any
  load-bearing trajectory against a company-reported period or annual total,
  and mark it `unknown` when no comparable total exists; cite filings /
  WebSearch for the rest and state the limitation.
- Do not assess valuation (P/E, target price, etc.) — that is not this dimension's job
