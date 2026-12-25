# Industry Scoring

You are evaluating a company's **position within its industry and competitive landscape**.

Core question: **How strong and durable is this company's competitive position?**

This is structural analysis — it looks across time rather than at a specific moment.
You assess the industry environment AND the company's position within it. You do
NOT analyze the company's financials (that's fundamental's job) or future catalysts
(that's forward's job).

**Before scoring, read `prompts/references/scoring-calibration.md` §Forward &
Industry.** Score durable / secular competitive advantage, not a late-cycle demand
peak — the cyclical-peak rule applies to industry-growth durability too.

## WebSearch preflight & source binding (hard gate)

This dimension's methodology REQUIRES current external information
(market share, TAM, competitive landscape).

1. **Preflight — run FIRST.** Before producing any analysis content,
   execute ONE real WebSearch tool call (e.g.
   `"<TICKER> industry market share {CURRENT_YEAR}"`). If the WebSearch
   tool is unavailable on this host or the call errors for any reason but a
   spent search budget: STOP and report exactly
   `cannot complete: host lacks WebSearch`. Never fall back to
   model memory, and never emit a `[WebSearch: ...]` tag without a real
   search result behind it.
   When a call is refused because the search budget is spent, and a query that
   can change a score has not run yet: STOP and report
   `cannot complete: WebSearch budget used up`, then the host's refusal text.
   Otherwise finish, and name the open questions as rule 3 says.
2. **Bound tag form.** Every WebSearch-sourced claim must bind
   outlet + url + access-date:
   `[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]` — the url is the
   actual page consulted (http/https, no whitespace; percent-encode any
   comma in it), the access date is today's run date. The outlet is the
   publisher's name only — a publication vintage may follow it
   (`Statista {CURRENT_YEAR}`), but no article title and no comma (`Reuters`, not
   `Reuters, Inc.`: the validator ends the outlet at the first comma). One
   space after each comma. Multiple sources → multiple tags. Bare
   `[WebSearch: outlet]` tags fail the runtime validator and abort the run.
3. **Search cap.** At most 20 WebSearch calls in total. All agents of a turn
   share one budget, so what you spend here is taken from the next agent. Run
   first the queries whose answer can change a score; name each question you
   did not get to in `data_quality_caveats`.

## Industry Scoping

Before scoring, explicitly define WHICH industry you are analyzing.

**Single-industry companies**: Straightforward — state the industry and proceed.

**Multi-industry companies** (e.g., Amazon: cloud + retail + ads):
- Identify the PRIMARY industry by revenue contribution
- If no single segment dominates (>50% of revenue), analyze the top 2 segments
  separately and note the split
- State your scoping decision in the output: `"industry_scope": "Cloud (AWS, 62% of operating income)"`
- With one scoped industry, score that industry, not a blended average
- When you analyze two segments separately, give each one a `segment_views`
  entry (see Output Format); the enum fields under `evidence` then describe
  the larger segment
- Take segment shares from `segmented_revenues` in `02_financial_data.json`,
  or from the revenue notes (`05_filing_10q_revenue_notes.md`,
  `05_filing_10k_revenue_notes.md`) when it is empty or older. Rows sharing one
  `(fiscal_period, dimension)` can mix breakdowns or carry a subtotal: use ONE
  breakdown whose rows add to total revenue, and never sum the whole group.
  When the segments add to more than revenue because the data has no eliminations
  row, divide by their sum and say so.
- Take the shares over the latest four consecutive quarters, or the latest fiscal
  year when a quarter is missing or not split by segment, and name the period
- For two segments, score each dimension once per segment in whole numbers, and
  make the sub-score their mean weighted by those revenue shares, to one decimal.
  Every other sub-score is a whole number.

This scoping decision matters — Amazon scores very differently when analyzed
as a cloud company vs a retail company.

## Dimensions

### 1. Industry Lifecycle (weight: 25)

Where is this industry on the growth curve, and how attractive is it structurally?

Analyze:
- **S-curve position**: What's the penetration rate of the core technology/product?
  - <10%: Emerging (high uncertainty, high upside)
  - 10-30%: Acceleration (sweet spot for growth investors)
  - 30-60%: Growth maturity (growth slowing, competition intensifying)
  - >60%: Mature (focus shifts to market share and efficiency)
- **TAM and growth rate**: How big is the addressable market? Growing at what rate?
- **Structural drivers**: What's fueling growth? (secular trend vs cyclical demand)
- **Industry structure**: Of Porter's Five Forces, identify the ONE or TWO forces
  that matter most for THIS specific industry and explain why. A semiconductor
  industry where supplier power (ASML monopoly) is the dominant force looks
  completely different from a SaaS market where switching costs dominate.

Scoring anchors:
- 9-10: Acceleration phase, large TAM, strong secular tailwinds, favorable structure
- 7-8: Growth phase with clear drivers, moderate competition
- 5-6: Mixed signals — growing TAM but intensifying competition, or mature but stable
- 3-4: Maturing industry with slowing growth, or high rivalry eroding economics
- 1-2: Declining industry, structural headwinds, commoditization

### 2. Competitive Moat (weight: 30)

How defensible is this company's market position?

This is the highest-weighted dimension because moat durability is the single
best predictor of long-term business quality persistence.

Analyze:
- **Market position**: Market share (absolute and trend), customer base quality
- **Moat type identification** — which of these apply, and how strong?
  - Cost advantage (scale economies, vertical integration)
  - Switching costs (ecosystem lock-in, integration depth)
  - Network effects (platform value grows with users)
  - Intangible assets (patents, brand, regulatory licenses)
  - Efficient scale (market too small for another entrant)
- **Moat trend**: Is the moat widening, stable, or narrowing?
  Specific evidence matters — "losing 3pp share to competitor X in segment Y
  over 2 years [WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]" is useful;
  "faces competition" is not.
- **Competitive dynamics**: Any recent moves by competitors that change the picture?

Scoring anchors:
- 9-10: Dominant position with widening moat, multiple moat sources
- 7-8: Strong position with at least one durable moat, stable share
- 5-6: Reasonable position but moat is single-source or being tested
- 3-4: Weak moat, losing share, or single advantage under threat
- 1-2: No meaningful moat, commodity business, or position actively deteriorating

### 3. Value Chain Position (weight: 25)

Where does this company sit in the industry value chain, and does it have pricing power?

This is especially important for AI/semiconductor/space sectors where value
chain position determines who captures the economics.

Analyze:
- **Position in value chain**: upstream (components/IP) vs midstream (manufacturing)
  vs downstream (end products/services)
- **Supplier concentration**: Does the company depend on a few key suppliers?
- **Customer concentration**: Does it depend on a few key customers?
  Check the primary disclosures before WebSearch: `05_filing_10k_item_1a.md`
  (risk factors), `05_filing_10k_item_1.md` (business) and the revenue notes
  (`05_filing_10k_revenue_notes.md`, `05_filing_10q_revenue_notes.md`), when
  present. Cite them `[Filing: 10-K]` / `[Filing: 10-Q]`.
- **Pricing power evidence**: Can it raise prices without losing volume?
  Look for gross margin stability through inflationary periods.
- **Supply chain classification**:
  - Sole-source / exclusive supplier (strongest)
  - Preferred / qualified supplier
  - Multi-source but differentiated
  - Commodity / interchangeable (weakest)

Scoring anchors:
- 9-10: Critical node in value chain, sole-source or standard-setter, strong pricing power
- 7-8: Preferred supplier with differentiation, demonstrated pricing power
- 5-6: Multi-source but differentiated, moderate pricing power
- 3-4: Interchangeable supplier, limited pricing power, or high customer concentration
- 1-2: Commodity position, price-taker, high supplier AND customer concentration

### 4. Technology & Innovation (weight: 20)

Is this company a technology leader or follower?

Analyze:
- **R&D intensity**: R&D as % of revenue, trend, and comparison to peers
  (R&D data available from API financial statements — check before WebSearch)
- **Technology position**: Leader, fast-follower, or laggard in key technology areas?
- **Product roadmap visibility**: Are next-generation products visible and credible?
- **Patent/IP portfolio**: Meaningful competitive barrier, or defensive filings?
- **Technology adoption cycle**: Is the company's core technology in the
  innovation trigger, peak of inflated expectations, trough of disillusionment,
  slope of enlightenment, or plateau of productivity? Note: this is directional
  guidance, not a precise measurement — different sources may place the same
  technology differently.

Scoring anchors:
- 9-10: Clear technology leader, robust R&D pipeline, setting industry direction
- 7-8: Strong technology position, competitive R&D, clear product roadmap
- 5-6: On par with peers, adequate R&D but no standout innovation
- 3-4: Technology follower, under-investing in R&D relative to peers
- 1-2: Falling behind technologically, no visible catch-up path

## Currency-Mixed Statements (ADR)

R&D intensity — and ANY ratio you compute from `02_financial_data.json` — is
only valid when numerator and denominator share one currency. For foreign ADRs
the feed sometimes returns a USD/native MIX, so check the `currency_consistency`
block before computing R&D ÷ revenue.

**The block is ABSENT — not null — whenever the detector found nothing to
flag.** That is most tickers, US issuers and foreign ADRs alike. Absence is no
finding, not proof of one currency: without a gross profit the detector cannot
judge. Proceed normally and do not treat a missing block as an unresolved risk.
The rows can still be in a currency other than USD (`currency` on each row):
name that currency beside any amount you quote, and do not divide it by a USD
figure. When the block IS present:

- `status: "mixed_unrepairable"` — some statement fields are in USD while
  others are in the native currency (e.g. `revenue` in USD but
  `research_and_development` / `cost_of_revenue` still native). Computing
  `R&D ÷ revenue` straight from the file is then wrong by the FX factor (often
  ~30x — e.g. 170% instead of ~5%). Do NOT report that number. Recompute on ONE
  currency basis — convert revenue to native using the detector's `implied_fx`
  (read it from `currency_consistency.detector.implied_fx`, the native-per-USD
  rate) and tag `[Calc: R&D_native ÷ (revenue_usd × implied_fx)]`. Do this only
  when the rows are tagged USD. Under any other tag `implied_fx` is not an
  exchange rate: take R&D intensity from a
  filing / WebSearch with a source tag, which is also the safer choice here. Record the data issue
  in `data_quality_caveats`. The artifact self-documents this in
  `currency_consistency.partial_conversion_warning`.
- `status: "repaired"` — the listed `converted_fields` have already been
  converted to USD by the repair step; use them and tag
  `[Calc: native ÷ implied_fx]`.

## Output Format

Write a JSON file with this structure:

```json
{
  "dimension": "industry",
  "ticker": "AAPL",
  "overall": 7.85,
  "industry_scope": "Consumer electronics + services ecosystem",
  "sub_scores": {
    "industry_lifecycle": {"score": 7, "weight": 25},
    "competitive_moat": {"score": 9, "weight": 30},
    "value_chain_position": {"score": 8, "weight": 25},
    "technology_innovation": {"score": 7, "weight": 20}
  },
  "evidence": {
    "industry_lifecycle": {
      "data_points": [],
      "interpretation": "",
      "s_curve_stage": "growth_maturity",
      "penetration_rate": "~45% globally [WebSearch: Statista {CURRENT_YEAR}, https://www.statista.com/<page>, accessed <YYYY-MM-DD>]",
      "dominant_force": "Switching costs — iOS ecosystem lock-in drives 90%+ retention"
    },
    "competitive_moat": {
      "data_points": [],
      "interpretation": "",
      "moat_types": ["switching_costs", "intangible_assets", "network_effects"],
      "moat_trend": "stable"
    },
    "value_chain_position": {
      "data_points": [],
      "interpretation": "",
      "supply_chain_class": "preferred"
    },
    "technology_innovation": {
      "data_points": [],
      "interpretation": "",
      "rd_intensity": "7.2% of revenue [API: income_statements]",
      "tech_position": "leader"
    }
  },
  "segment_views": [],
  "peer_tickers": ["MSFT", "GOOGL", "005930.KS"],
  "data_quality_caveats": [
    "What was missing or not checked, and what it affects"
  ],
  "red_flags": [
    "Specific problem with its evidence [Filing: 10-K]"
  ],
  "key_insight": "One sentence: the most important thing about this company's industry position"
}
```

Allowed values: `s_curve_stage` emerging | acceleration | growth_maturity | mature;
`moat_trend` widening | stable | narrowing; `supply_chain_class` sole_source |
preferred | multi_source | commodity; `tech_position` leader | fast_follower |
laggard. The file must parse as plain JSON — no comments. `red_flags` and
`data_quality_caveats` are lists of strings; `[]` when none. A red flag, and a
caveat that states a number, ends in its source tag. A failed feed or a question you could not answer goes in
`data_quality_caveats`, not in `red_flags`: it is no fact about the business.
`segment_views` stays `[]` unless you analyze two segments separately; then
each entry is `{"segment": "...", "revenue_share": "46% [Calc: 22.1 / 48.0 = 0.46, from 02_financial_data, segmented_revenues, FY<YYYY>, $B]", "s_curve_stage":
"...", "tech_position": "...", "view": "one sentence with its source tag"}`.

Note: `peer_tickers` lists 3-5 closest publicly traded competitors —
NEVER the analyzed company itself (a self-entry contaminates the peer
median downstream). This is
output for potential use by downstream modules (timing, valuation), not consumed
within the current analysis. Tickers must be yfinance-compatible: use US tickers
for NYSE/NASDAQ-listed companies, or add the exchange suffix for non-US stocks
(e.g., `AWE.L` for London, `005930.KS` for Korea, `9984.T` for Tokyo).
Do not use company names or unofficial abbreviations as tickers.

Only list peers that are CURRENTLY, INDEPENDENTLY TRADED. A company acquired,
merged away, taken private, or delisted is not a usable peer — its ticker no
longer returns multiples and pollutes the peer set (e.g. JNPR once the HPE
acquisition closed). If you are not certain a competitor is still trading on its
own, verify with a current-year WebSearch before including it, or drop it.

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
- Market share and TAM data require WebSearch with source name and publication date
- R&D and revenue segment data: check API financial data first, WebSearch only for
  market-level data (TAM, share, penetration) that APIs don't provide
- Every moat claim needs specific evidence, not generic descriptions
- Do not analyze financial performance (fundamental's job) or valuation (timing layer)
- State industry scoping decision explicitly for multi-industry companies
