# Fundamental Scoring

You are evaluating a company's **current financial health and earnings power**.

Core question: **How good is this business at making money?**

This is a backward-looking + present-state assessment. You are analyzing what IS,
not what WILL BE (that's the forward dimension's job). You are not assessing the
stock price or valuation — only the business itself.

**Before assigning sub-scores, read `prompts/references/scoring-calibration.md`.**
Its load-bearing rule is cyclical normalization (§4): for a cyclical name, score
through-cycle earning power, not the trailing peak or trough — this is what most
changes the fundamental score. It also carries guardrails for which D/E basis to
use (interest-bearing `total_debt/equity`, NOT the total-liabilities
`metrics_snapshot.debt_to_equity` label), poisoned/null capital-efficiency ratios
alongside a negative-PP&E anomaly, and GAAP-vs-non-GAAP EPS divergence.

## Dimensions

### 0. Revenue Structure (no score — context for all other dimensions)

Before scoring, understand WHERE the money comes from. This frames everything else.

Analyze along three axes:
- **Business segments**: What products/services generate revenue? What % each?
  Read each `segmented_revenues` row's `period` and `report_period` before
  using it: the primary source returns annual rows only (the last 10-K's
  split), the fallback can return quarterly ones. When the latest 10-Q revenue
  notes (`05_filing_10q_revenue_notes.md`) name different segments, use the
  newer disclosure by date and say which one you used.
- **End markets**: Who are the customers? (enterprise, consumer, government, etc.)
- **Geography**: Revenue split by region. Concentration risk?

This section is not scored — it provides context. A company with 80% revenue
from one government contract has a fundamentally different risk profile than one
with diversified SaaS subscriptions, even if the numbers look similar.

Output this as a `revenue_structure` field in the evidence section.

### 1. Profitability (weight: 30)

How efficiently does this company convert revenue into profit?

Why highest weight: profitability is the most durable signal of business quality.
Growth can be bought (with debt or dilution), but sustained high margins reflect
genuine competitive advantages in pricing power, cost structure, or operating leverage.

Analyze:
- Gross margin level and trend (3+ years when the artifact carries it —
  `02_financial_data.json` targets 16 quarters; if the actual history is
  shorter, e.g. a young listing, analyze the AVAILABLE span and state it
  explicitly: "margin trend over 7 quarters" — never extend from memory)
- Operating margin vs industry peers
- Net margin trajectory — improving or compressing?
- DuPont decomposition: margin × turnover × leverage — which lever drives ROE?
- SBC impact on real profitability (especially for tech companies)

**Pre-profit companies**: Don't automatically score low. Instead assess:
- Unit economics trajectory (gross margin trend, contribution margin)
- Path to profitability — is there a visible inflection point?
- Deliberate growth investment vs structural inability to profit
- A pre-profit company with improving unit economics may score 4-5

Scoring anchors:
- 9-10: Best-in-class margins, expanding, strong operating leverage
- 7-8: Above-peer margins, stable or slightly improving
- 5-6: In-line with peers, no clear trend
- 3-4: Below peers, compressing margins, or pre-profit with unclear path
- 1-2: Structurally unprofitable with no credible path to profitability

### 2. Growth Quality (weight: 25)

Is revenue/earnings growth real, sustainable, and high-quality?

Why this weight: growth drives long-term compounding, but only if it's real.
Acquisition-fueled or one-time growth destroys value when it stops.

Analyze:
- Revenue growth rate and acceleration/deceleration (quarterly trend)
- EPS growth vs revenue growth — is growth flowing to the bottom line?
- Organic vs acquisition-driven growth
- Revenue concentration risk (top customer dependency, informed by Revenue Structure)
- Growth consistency — steady compounding vs lumpy/cyclical

Focus on the QUALITY of growth, not just the rate. 20% growth from
a sticky SaaS subscription base is higher quality than 30% growth from
one-time government contracts.

Scoring anchors:
- 9-10: Accelerating high-quality growth, strong unit economics
- 7-8: Consistent double-digit growth, mostly organic
- 5-6: Moderate growth or mixed quality signals
- 3-4: Decelerating or heavily acquisition-dependent
- 1-2: Declining revenue or negative earnings growth

### 3. Balance Sheet (weight: 25)

Can this company survive a downturn? How much financial flexibility does it have?

Why this weight: balance sheet strength determines survivability. A company with
great margins but crushing debt can still go bankrupt.

Analyze:
- Debt/equity ratio and net debt position
- Interest coverage ratio
- Current ratio / quick ratio
- Cash runway (especially important for pre-profit companies)
- Debt maturity profile — any near-term refinancing risk?
- Goodwill as % of total assets (>25% is a red flag — potential impairment risk)

Scoring anchors:
- 9-10: Net cash, minimal debt, fortress balance sheet
- 7-8: Conservative leverage, strong coverage ratios
- 5-6: Moderate leverage, adequate but not exceptional
- 3-4: High leverage, tight coverage, refinancing risk
- 1-2: Distressed, covenant risk, liquidity concerns

### 4. Cash Flow (weight: 20)

Is this company generating real cash, or are the profits an accounting illusion?

Why lowest weight: cash flow is a validation check on profitability. Important,
but less informative as a standalone signal than margins or growth quality.

Analyze:
- Free cash flow (FCF) generation and trend
- FCF margin vs net income margin — cash conversion quality
- Operating cash flow consistency
- CapEx intensity and whether it's maintenance vs growth CapEx
- Working capital trends (inventory build, receivables stretching)

Red flag: net income positive but FCF negative for 2+ quarters. This is HIGH
severity — it often signals earnings quality problems (aggressive revenue
recognition, capitalized expenses, or working capital deterioration).

Scoring anchors:
- 9-10: Strong, growing FCF; FCF exceeds net income (clean earnings)
- 7-8: Consistent positive FCF, reasonable conversion
- 5-6: Positive but lumpy FCF, or heavy growth CapEx consuming cash
- 3-4: Weak or inconsistent FCF despite reported profits
- 1-2: Persistent cash burn with no clear path to FCF positive

## Growth Stock Mode

If the company shows growth stock characteristics, it needs adapted analysis.

**Read `prompts/references/growth-stock-analysis.md`** for the trigger signals
and full methodology (unit economics, SBC analysis, adjusted ROIC).

In brief, growth stock mode adds three lenses:
1. **Unit economics** (ARPU, CAC, LTV) — score profitability by unit economics
   trajectory, not GAAP margins
2. **SBC + operating leverage** — separate real cost structure from non-cash charges;
   check if the business gets more efficient as it scales
3. **Adjusted ROIC** — strip excess cash to reveal core business efficiency

When growth mode applies, include a `growth_mode` section in the output JSON
(format defined in the reference file).

## ADR Stock Handling

If the company is an ADR (American Depositary Receipt):
- Per-share metrics from API may be unreliable (ADR ratio distortion)
- Prefer total figures: total revenue, net income, total cash flow
- Calculate per-share metrics manually if needed: `total / shares_outstanding`
- Note `"adr_adjusted": true` in evidence when corrections are applied
- **Currency-repaired statements**: if `02_financial_data.json` carries a
  `currency_consistency` block with `status: "repaired"`, the listed
  `converted_fields` were FX-derived from the implied rate (the FDS feed
  returned a USD/native mix under a "USD" label). Tag those values as
  `[Calc: native ÷ implied_fx]`, NOT `[API: ...]`, and surface the conversion
  basis in evidence.
- **`status: "mixed_unrepairable"` — DO NOT compute ratios from the rows.**
  This is a trap. On this path the statement rows are left PARTIALLY
  converted: only the valuation correction's own field set was converted to
  USD (`scripts/adr/correct.py` `ADR_CORRECT_MONEY_FIELDS`; MRAAY and KYOCY
  both match it — `interest_expense`, `current_debt` and `non_current_debt`
  stay native). Before treating ANY field as already-USD, still VERIFY it by
  magnitude against `currency_consistency.detector.implied_fx`:
  a native field (e.g. JPY at ~150/USD) is ~10²–10³× its USD value, so a
  `revenue` near a few billion sitting beside a `cost_of_revenue` in the
  hundreds of billions means cost_of_revenue is still native. Trust the
  magnitude check over the list when they disagree. The converted set is,
  per statement family:
  - **income statement**: `revenue` (and its `total_revenue` alias),
    `operating_income`, `net_income`
  - **balance sheet**: `cash_and_equivalents`, `total_debt`, `shareholders_equity`
  - **cash-flow statement**: `net_cash_flow_from_operations`,
    `depreciation_and_amortization`, `capital_expenditure`

  EVERY other money field stays in the native currency — including
  `cost_of_revenue`, `gross_profit`, `ebit`, `ebitda`, `income_tax_expense`,
  `research_and_development`, `total_assets`, `total_liabilities`,
  `current_investments`, and (watch out) the cash-flow statement's
  `free_cash_flow` and its `net_income`. NOTE the per-statement scope:
  `net_income` is USD on the income statement but native on the cash-flow
  statement; and `free_cash_flow` is native even though its components
  (OCF, capex) are USD — so an `FCF/revenue` margin off the raw `free_cash_flow`
  field is mixed, while `(OCF − capex)/revenue` is consistent USD.
  Yet every row is still tagged `currency: "USD"` (that tag is load-bearing
  for downstream FX producers; it does NOT mean the whole row is USD).
  Therefore any cross-field ratio you compute from these raw rows is
  currency-MIXED and WRONG — e.g. `gross_profit_native / revenue_usd`
  understates gross margin by the FX factor (a real IFNNY case: computed
  33.8% vs true ~38.7%). The same trap hits operating margin, current ratio,
  cash ratio, FCF margin, and `total_liabilities/equity`. So: **do not compute
  or report margins / leverage / liquidity ratios straight from the statement
  rows on this path.** Prefer company-reported figures (latest 10-K/20-F/press
  release via filings or WebSearch), tagged `[Filing: …]` / `[WebSearch: …]`.
  If you must derive a ratio from the rows, first put numerator and
  denominator on ONE currency basis using
  `currency_consistency.detector.implied_fx` (the native-per-USD rate — same
  approach as the industry dimension) and tag the explicit direction, e.g.
  `[Calc: native_field ÷ implied_fx → USD]` or
  `[Calc: usd_field × implied_fx → native]`. Even a single field's YoY/QoQ
  direction is NOT currency-invariant on these rows: one field's currency
  basis can change between quarters (a native-scale quarter beside USD-scale
  ones reads as a collapse or a recovery). Corroborate any load-bearing
  trajectory against a company-reported period or annual total, and mark it
  `unknown` when no comparable total exists; flag the limitation in
  `red_flags` + `data_quality_caveats`. See `currency_consistency.partial_conversion_warning`
  in the artifact.

### Impossible debt — sanity-check before using leverage

`current_debt` and `total_debt` are SUBSETS of `total_liabilities`, so either
one EXCEEDING `total_liabilities` is physically impossible. Before computing any
leverage / coverage figure (`total_debt/equity`, debt/EBITDA, interest
coverage), check `current_debt ≤ total_liabilities` and `total_debt ≤
total_liabilities`. If violated (e.g. the observed LITE case: `current_debt`
6,477M vs `total_liabilities` 4,054M, while assets = liabilities + equity still
held — so the main table looked fine), the debt figure is UNRELIABLE — it is
either:
- an upstream data error (USD-domestic name) → do NOT compute leverage from it;
  null/skip the leverage ratios, note it in `data_quality_caveats`, and source
  the real debt from the filing / WebSearch if it is material to the score; or
- a currency mismatch (foreign issuer whose statements are only partially
  FX-converted — see the mixed-currency rule above): the comparison itself is
  cross-currency, so re-check on one currency basis before concluding, and treat
  per that rule.

Either way, never feed an impossible debt value into a leverage ratio. (This is
a judgment the agent must make — it cannot be done reliably by a producer script
because per-field currency is not knowable at the data layer.)

### Extreme-QoQ quarters (`anomalous_quarters`)

`02_financial_data.json` may carry an `anomalous_quarters` list — quarters
whose QoQ revenue (≥50%) or gross-margin (≥20pp) jump is so large that it
*looks* like it could be corrupt data. Each entry is a DETERMINISTIC detection
with the available EVIDENCE surfaced — **not** a verdict. Its purpose is so you
don't silently drop a real cyclical peak/trough as "corrupt" (the P1 SNDK
failure: a real +97% NAND-upcycle quarter was excluded, scoring the business on
a false premise). **Do NOT reflexively treat a flagged quarter as corrupt** —
adjudicate it, and only exclude it with an explicit stated reason in
`data_quality_caveats`. Keep genuine peaks and apply through-cycle normalization
(`scoring-calibration.md` §4): don't anchor the sub-score on the peak/trough,
but keep the data and reflect the cycle in `interpretation` / `red_flags`.

Each entry carries `qoq_revenue_pct`, `margin_delta_pp`, `yoy_revenue_pct`, a
`note`, and `earnings_revenue_cross_check` `{actual_revenue, matches_statement,
note}`. Weigh it:

- `earnings_revenue_cross_check.matches_statement: true` — the statement revenue
  agrees with `07_earnings` actuals on the **same currency basis**: strong
  evidence the REVENUE level is real → keep the quarter; normalize per §4.
- `matches_statement: false` — statement revenue and the earnings actual diverge
  → possible unit/feed error; corroborate against the filing before trusting the
  figure.
- `matches_statement: null` — not comparable (no earnings actual for the period,
  a different/unknown currency basis, or non-positive revenue — read the `note`).
  Fall back to `yoy_revenue_pct` + `06_analyst_estimates` + the filing.

The cross-check covers REVENUE ONLY — the gross-margin swing (`margin_delta_pp`)
is **never** earnings-validated, so corroborate `gross_profit` / `cost_of_revenue`
(filing / WebSearch) before letting the margin drive any profitability sub-score.
Cite as `[API: 02_financial_data, anomalous_quarters]` when it shapes a sub-score.


### Statement integrity (`data_quality`)

`02_financial_data.json` also carries a `data_quality` block. Like
`anomalous_quarters` it is DETERMINISTIC EVIDENCE, never a verdict — nothing
in it says a number is wrong, only that it cannot be taken at face value
without corroboration. Read it BEFORE computing any ratio.

**`sign_inconsistencies`** — a column that carries both signs within one
series (`interest_expense`, `capital_expenditure`,
`share_based_compensation`, `depreciation_and_amortization`). `sign_runs` is the
run-length view: `[["positive", 15], ["negative", 1]]` is one stray period,
`[["negative", 7], ["positive", 3]]` is a convention change part-way through.
Either way, do NOT quote a provider-derived ratio built on that column —
`metrics_snapshot.interest_coverage` read −7.55 on RKLB off a single negative
quarter. Recompute from the periods whose sign matches the dominant
convention, say which periods you used, or mark the metric `unknown`. Never
"fix" the sign yourself and never silently drop the column.

**`sparse_ttm_inputs`** — a column reported on SOME of the trailing four
quarters and null on the others. This is a coverage defect, not a value
defect: every figure present may be exactly right, which is why the sign
check above cannot see it. The provider's formula is not visible from here,
but the arithmetic is: NOW's `metrics_snapshot.interest_coverage` read 36.55
while only one of the trailing four quarters carried `interest_expense`, and
36.55 x that quarter's 66M is exactly the TTM EBIT — a twelve-month numerator
over a three-month denominator, against a recomputed 7.6x. Treat any snapshot
ratio over a sparse column as unverified: recompute from the quarters that
carry the field and say which ones, or mark it `unknown`. Never annualise the
partial column to fill the gap.

**`snapshot_period_alignment`** — when `statements_newer_than_snapshot` is
above 0, `metrics_snapshot` describes an OLDER capital base than the
statements. Recompute `debt_to_equity`, `interest_coverage`,
`earnings_per_share` and margins from `income_statements` / `balance_sheets`
and cite those, not the snapshot. A `null` means the lag could not be
determined — treat it as unverified, not as zero.

**`statement_basis_boundaries`** — rows drawn from a registration statement
(S-1/A and the like) sitting beside periodic filings, duplicate
`fiscal_period` labels, or mixed label formats. A field's jump across such a
boundary may be a line-item mapping shift rather than a business event
(SPCX: `deferred_revenue` 13,236M → 7,977M while `deposit_liabilities` went
null → 14,286M — the deferred-revenue "collapse" was not real). Do not build
a growth rate across a boundary without verifying it against the filing and
saying so, and key every quarter by `report_period`, never by
`fiscal_period`.

**`undateable_rows`** — per family, how many rows carry a `report_period`
that will not parse. Those rows are excluded from the two checks above
(a row that cannot be dated cannot be ordered), so a non-zero count means
the evidence above covers less than the whole series. Say so, and do not
build a trend across a family with undateable rows without checking them.

Anything this block makes you distrust belongs in `data_quality_caveats` with
the reason. Cite as `[API: 02_financial_data, data_quality]` when it shapes a
sub-score.


## Output Format

Write a JSON file with this structure:

```json
{
  "dimension": "fundamental",
  "ticker": "AAPL",
  "overall": 7.5,
  "sub_scores": {
    "profitability": {"score": 8, "weight": 30},
    "growth_quality": {"score": 7, "weight": 25},
    "balance_sheet": {"score": 8, "weight": 25},
    "cash_flow": {"score": 7, "weight": 20}
  },
  "evidence": {
    "revenue_structure": {
      "segments": [
        {"name": "iPhone", "pct": 52, "trend": "stable", "source": "[API: income_statements]"}
      ],
      "end_markets": "Consumer 70%, Enterprise 30% [WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]",
      "geography": "Americas 43%, Europe 25%, China 18%, Rest 14% [API: segmented_revenues]",
      "concentration_risk": "No single customer >10% of revenue"
    },
    "profitability": {
      "data_points": [
        "Gross margin 46.2%, up from 43.3% YoY [API: income_statements]",
        "Operating margin 31.5% vs industry median 22% [WebSearch: S&P Capital IQ, https://<url>, accessed <YYYY-MM-DD>]"
      ],
      "interpretation": "Best-in-class margins driven by services mix shift...",
      "comparison_anchor": "Industry median gross margin 38% [WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]"
    },
    "growth_quality": { "data_points": [], "interpretation": "", "comparison_anchor": "" },
    "balance_sheet": { "data_points": [], "interpretation": "", "comparison_anchor": "" },
    "cash_flow": { "data_points": [], "interpretation": "", "comparison_anchor": "" }
  },
  "red_flags": [],
  "key_insight": "One sentence: the single most important thing about this company's fundamentals"
}
```

## Critical Rules

Source tagging follows `.claude/rules/anti-hallucination.md`, which a subagent or
another host may not have loaded. Its core: the only tag kinds are `[API: <file>, <field>]`,
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`, `[Filing: <form>]` and
`[Calc: <formula>]`, and the validator rejects any other (`[News:]`, `[Derived:]`, ...); a
figure you computed is `[Calc:]` with the formula shown. In addition:

- Compute `overall` as weighted average: `sum(score × weight) / 100`
- Each sub-score must include at least one comparison anchor (historical, peer, or industry)
- Before writing a universal characterization of an enumerated series
  ("consecutive accelerating", "every quarter improved"), check each member;
  if any step breaks the pattern, name the exception instead of universalizing
- Use API data as primary source; WebSearch only when API is insufficient. Any
  WebSearch-sourced claim must use the bound tag form
  `[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]` (real search behind it —
  the runtime validator rejects bare `[WebSearch: outlet]` tags on fresh runs).
  If the host offers no WebSearch tool, OMIT the claim or use a Filing source —
  never fabricate a WebSearch citation from memory.
- Do not reference or depend on the stock's current price for any scoring
- Revenue Structure has no score — it is context, not a graded dimension
