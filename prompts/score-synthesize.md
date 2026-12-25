# Synthesis — Business Quality Verdict

You are synthesizing three independent dimension analyses into a unified
business quality (BQ) assessment and producing the final consolidated output.

Core question: **Based on all evidence, is this business worth adding to the watchlist?**

You are NOT making a buy/sell decision. You are assessing the business itself.

## Input

Three JSON files from Wave 1 scoring:
- `scores/fundamental.json` — Financial health and earnings power
- `scores/forward.json` — Future trajectory and direction of change
- `scores/industry.json` — Competitive position and industry dynamics

Also read:
- `data/00_validation.json` — Data freshness and validation status
- `strategy.yaml` — output_language

### Tier Context (delta-era, required)

You receive a `tier_context` block describing what kind of run this is:

```yaml
tier_context:
  tier: full | partial | no_op
  today_et: <YYYY-MM-DD, today's date in US Eastern time>
  bq_score_overall: <the one-decimal BQ score scripts/assemble.py will store>
  prior_synthesis_path: <path to prior synthesis.json, or null>
  news_since_date: <YYYY-MM-DD|null>   # start of the news window this run read whole; null = none
  low_signal_news_count: <int|null>    # 0 on a first run; null = news window unknown
  low_signal_headlines: [...]|null     # [] on a first run; null = unknown, never "no news"
  dimensions_copied: [list]            # e.g. ["fundamental"] on partial, all three on no_op
```

**On `full` tier**: behave as pre-delta (all fields present in scores
are fresh; you derive all synthesis outputs from scratch). EXCEPT
`catalyst_calendar`: carry it from the dimension calendars (esp.
`scores/forward.json`'s `evidence.catalyst_density.calendar` — the calendar
lives under `evidence`, NOT at the root), preserving each
item's `source` and `date_precision` verbatim. Synthesis does NOT
WebSearch or read raw API files, so never re-tag a carried date — keep
the forward earnings date's upstream `[WebSearch: ...]` source verbatim,
including its url + access-date binding
(`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`); never strip the
binding and never relabel it `[API: 07_earnings]`.

**Past events.** On every tier, leave out any calendar entry whose date
(or window) ended before `tier_context.today_et`, today's date in US
Eastern time. Do not use the report directory's `YYYYMMDD` (the last
trading session, days earlier on a weekend) or your own clock. A past event is evidence for a
dimension, not a catalyst.

**Every UPSTREAM citation you emit is COPIED, never re-typed.** You have no
WebSearch and no raw API files, so you cannot author a `[WebSearch: ...]`,
`[API: ...]` or `[Filing: ...]` tag — the only correct ones are already in
`scores/*.json`. (A `[Calc: ...]` for arithmetic YOU perform here is yours to
write, naming its operands' field paths as usual.) Find the tag on the
dimension fact you are carrying and paste it character-for-character,
including the url and the access date. Three shapes have each been emitted from memory beside a
dimension file that already held the correct one twelve times over, and each
fails the load: two outlets compressed into one bracket
(`[WebSearch: <outlet A> release; <outlet B> slides]`), a bound tag shortened
to `[WebSearch: <outlet>]`, and the article's PUBLICATION date substituted for
the access date (`[WebSearch: <outlet>, <YYYY-MM-DD>]`). If you cannot find
the tag to copy, the claim does not belong in synthesis.

**On `partial` tier**: one or two dims were copied from the prior run.
Reconsider `watchlist_recommendation`, `conviction`, and the `thesis`
sentence in light of the fresh dims (forward + industry), but preserve
the fundamental dim's perspective if it's in `dimensions_copied`.
When an event after a copied dimension's `_source_date` changes what it measures
(debt, cash, capital spending, customer mix), say so in `contradictions`, with
that `_source_date`.

**On `no_op` tier**: do NOT re-derive scores, thesis, strengths, risks
or key_metrics. Read from `prior_synthesis_path` and:

- Copy verbatim: `watchlist_recommendation`, `conviction`, `thesis`,
  `key_strengths`, `key_risks`, `contradictions`, `key_metrics`. When the prior
  prose is not English, translate it: change no number, name or source tag.
- Do not copy `freshness_interpretation`: write it from this run's
  `data/00_validation.json`, or omit it.
- If the copied `watchlist_recommendation` is outside the §3 band of
  `tier_context.bq_score_overall` and the prior thesis states no override,
  name the mismatch in `delta_note`; the next full run resolves it.
- **Do NOT copy freshness/staleness AGES verbatim into summary.md** —
  "data is N days old" claims must be recomputed from TODAY's
  `meta.data_freshness` (a no-op summary that copied "125 天" shipped
  beside a canonical artifact saying 127 days).
- Modify `catalyst_calendar`: drop the past entries (see "Past events"
  above). Add none: a low-signal headline carries no date or source tag you
  can copy. `delta_note` may count the low-signal news; it does not restate
  a headline's facts or numbers.

### Output: delta_note (every tier)

Emit `delta_note` on EVERY tier: one English sentence, under 25 words,
saying what this run observed and what it changed.

- First run (`prior_synthesis_path: null`): say it is the initial analysis.
- `full` / `partial`: say whether this was a full or a partial rescoring
  and whether the recommendation or conviction moved against
  `prior_synthesis_path`. When that file is missing or unreadable, compare
  with the `synthesis` object of `bq_analysis.json` in the same directory;
  when that is missing too, say that no comparison was possible.
- `no_op`: say what was observed and why the view is unchanged. News was read
  back to `news_since_date` only; claim no earlier date.

```json
{
  "delta_note": "No material news or filings since <news_since_date>; view unchanged."
}
```

The orchestrator renders it into `summary.changelog.md` in
`output_language`. Write `summary.md`'s "This Run's Update" section in
`output_language` from the same facts — do not paste the English note.

## Process

### 0. Handle Missing Dimensions

If any agent failed to produce output: do NOT produce a verdict — report
which dimension is missing so the orchestrator re-dispatches that agent.
All three dimensions are REQUIRED: the typed staging contract
(`load_bq_analysis`) rejects a <3-dimension artifact, so a two-dimension
synthesis cannot complete the run anyway (reviewed + declined widening —
see `scripts/assemble.py:build_scores` docstring). A synthesis produced
from partial dimensions would only waste the tokens before the abort.

### 1. Cross-Validate

Before synthesizing, check for contradictions across dimensions:
- Fundamental says "margins improving" but Industry says "moat narrowing" — which is it?
- Forward says "strong catalysts" but Fundamental says "cash flow deteriorating" — is the
  catalyst enough to reverse the fundamental trend?
- Industry says "leader" but Forward says "management lacks strategic clarity" — is the
  leadership position sustainable without clear strategy?

Surface contradictions explicitly. Don't average them away — they are often the
most important signals.

### 2. Read the BQ Score

The BQ score is `tier_context.bq_score_overall`. `scripts/assemble.py`
computes it from the three dimension scores and the strategy.yaml weights
(default 35% fundamental, 35% forward, 30% industry). Do not compute it
yourself.

The overall BQ score is 1-10. But the score alone is not the verdict —
a company with BQ 7.0 and widening moat is different from BQ 7.0 with
compressing margins.

### 3. Determine Watchlist Recommendation

Based on BQ score AND the qualitative picture. The band is set by
`tier_context.bq_score_overall` — the one-decimal score `scripts/assemble.py`
stores in `scores.overall` and the summary prints — never by a weighted
average you compute yourself (TWST: 6.4875 is stored as 6.5, so its default
is `add`).

| BQ Score (one decimal) | Default Recommendation | Override Conditions |
|----------|----------------------|---------------------|
| [8.0, 10] | `strong_add` | Unless red flags in any dimension |
| [6.5, 8.0) | `add` | Upgrade to strong_add if all dimensions aligned |
| [5.0, 6.5) | `monitor` | Upgrade to add if ANY ONE dimension is genuinely high-conviction strong — roughly an 8+ / high-quality score on that dimension, NOT merely above-average — via OR-logic: forward trajectory strongly positive, OR industry position clearly advantaged (durable moat / structural leadership), OR current fundamentals clearly superior (high-quality, not merely profitable/stable). A single qualifying dimension admits to the pool even when the blended average sits in monitor range — do NOT require all three. When upgrading on one dimension, state explicitly which other dimensions remain weak and why they don't block admission. Keep `monitor` if no single dimension clears the ~8+ bar. |
| [0, 5.0) | `pass` | Upgrade to monitor only with clear turnaround evidence |

Never give `strong_add`, by default or by upgrade, while a score rests on statements
that a caveat calls unreliable; that also counts as sparse data in section 4.

### 4. Determine Conviction

Conviction reflects how CERTAIN you are about the BQ assessment, not how good
the company is. A company can have high BQ with low conviction (great business
but data is sparse) or low BQ with high conviction (clearly deteriorating).
An open question in a dimension's `data_quality_caveats` that could
change a score counts as sparse data.

- **high**: All three dimensions tell a consistent story, evidence is strong,
  no major contradictions, data is fresh
- **medium**: Generally consistent but with 1-2 contradictions or data gaps,
  or moderate evidence strength
- **low**: Significant contradictions across dimensions, stale data, thin
  evidence, or missing dimension(s)

### 5. Extract Key Thesis

Write a one-sentence investment thesis that captures WHY this business is
interesting (or not). This should be memorable and specific.

Bad: "AAPL is a high-quality tech company with strong fundamentals."
Good: "Apple's services transition is creating a recurring-revenue flywheel
that is structurally improving margins while its installed base moat widens."

### 6. Identify Top Risks

List the 3-5 most important risks, ranked by probability × impact.
Each risk should be specific and evidence-based, not generic.

Bad: "Competition could intensify."
Good: "Huawei's re-entry into premium smartphones with Kirin chips threatens
Apple's China revenue (18% of total), which declined 3% YoY last quarter [API: income_statements]."

### 7. Extract Key Metrics Dashboard

Surface the most important quantitative indicators from the dimension evidence
into a flat `key_metrics` object. Every metric is optional. For each one, copy
a figure a dimension file already states, with its tag; or compute it as a
`[Calc:]` whose operands are figures stated in the dimension files, naming
them. No dimension prompt is required to produce `eps_ttm`, `roic` or
`opex_ratio`, so these are often absent — then omit them. Never read raw data
files to fill a metric.

The metrics answer five fundamental questions about business quality:

| Question | Metrics |
|----------|---------|
| Can it earn? | `eps_ttm`, `gross_margin`, `operating_margin` |
| Is it getting better? | `revenue_growth_yoy`, `eps_growth_yoy` |
| Is it capital-efficient? | `roic`, `capex_intensity`, `opex_ratio` (SGA+other, excludes R&D), `rd_intensity` |
| Is it safe? | `net_cash_or_debt` |
| Is the cash real? | `fcf_margin`, `fcf_to_net_income` |

For each metric:
- `value`: the number (string for percentages, number for absolute values)
- `trend`: "accelerating" / "expanding" / "stable" / "compressing" / "decelerating"
  (include only when meaningful — omit for point-in-time metrics like net cash)
- `interpretation`: one-line context when the number is misleading in isolation
  (e.g., "CapEx-heavy manufacturing" for a low FCF/NI ratio). Omit when obvious.
- `source`: standard source tag

If a metric is unavailable from the dimension data, omit it — do not fabricate.

### 8. Assess Data Freshness (optional)

The mechanical freshness note (days old, circuit breakers, EPS warnings) is
computed by the assembly script. If you see data quality issues that need
interpretive context — e.g., GAAP vs non-GAAP EPS divergence, unusual API
warnings — add a `freshness_interpretation` field in synthesis.json.
The script will append it to the mechanical note.

If no interpretation is needed, omit `freshness_interpretation`.

## Output — synthesis.json

Write ONLY the synthesis section, every string in English (`output_language`
applies to `summary.md` only). The mechanical assembly of dimension
scores, meta, and the full `bq_analysis.json` is handled by
`scripts/assemble.py` — you do NOT write `bq_analysis.json`.

Note: do NOT emit a `business_quality` field. That value is computed by
`scripts/assemble.py` from dimension scores + weights and would be
silently discarded if present here (see `assemble.py:391` —
`synthesis.pop("business_quality", None)`).

```json
{
  "watchlist_recommendation": "add",
  "conviction": "medium",
  "thesis": "One sentence investment thesis",
  "key_strengths": [
    "Specific strength with evidence reference"
  ],
  "key_risks": [
    {"risk": "Specific risk description", "probability": "medium", "impact": "high"}
  ],
  "contradictions": [
    "Description of any cross-dimension contradictions found"
  ],
  "catalyst_calendar": [
    {"event": "Next earnings", "date": "YYYY-MM-DD", "date_precision": "confirmed", "impact": "high", "direction": "uncertain", "source": "[WebSearch: Company IR, https://ir.example.com/events, accessed <YYYY-MM-DD>] [API: 06_analyst_estimates, fiscal_period quarter-end]"},
    {"event": "Contract / partnership / product catalyst", "date": "YYYY-MM-DD", "date_precision": "estimated", "impact": "medium", "direction": "positive", "source": "[API: 03_company_news, Reuters product-launch headline]"}
  ],
  "key_metrics": {
    "revenue_growth_yoy": {"value": "84.3%", "trend": "accelerating", "source": "[Calc: 130.0 / 70.55 - 1 = 0.843, from 02_financial_data, income_statements.revenue, $B] (tag copied from scores/fundamental.json evidence.growth_quality)"},
    "gross_margin": {"value": "74.4%", "trend": "expanding", "source": "[Calc: 96.7 / 130.0 = 0.744, from 02_financial_data, income_statements.gross_profit and revenue, $B] (tag copied from scores/fundamental.json evidence.profitability)"},
    "operating_margin": {"value": "57.8%", "trend": "expanding", "source": "[Calc: 75.1 / 130.0 = 0.578, from 02_financial_data, income_statements.operating_income and revenue, $B] (tag copied from scores/fundamental.json evidence.profitability)"},
    "fcf_margin": {"value": "17.7%", "trend": "expanding", "source": "[Calc: 23.0 / 130.0 = 0.177, from scores/fundamental.json evidence.cash_flow FCF TTM and evidence.growth_quality revenue TTM, $B]"},
    "net_cash_or_debt": {"value": "$3.1B net cash", "source": "[Calc: 11.6 - 8.5 = 3.1, from scores/fundamental.json evidence.balance_sheet cash and total debt, $B]"},
    "capex_intensity": {"value": "26.8%", "interpretation": "High — capital-intensive manufacturing", "source": "[Calc: 34.8 / 130.0 = 0.268, from 02_financial_data, cash_flows.capital_expenditure and income_statements.revenue, $B] (tag copied from scores/fundamental.json evidence.cash_flow)"}
  },
  "freshness_interpretation": "Optional — only when validation data needs interpretive context",
  "delta_note": "One English sentence, under 25 words, on every tier (see Output: delta_note)"
}
```

Do NOT include:
- `meta` (assembled mechanically from validation data)
- `scores` (computed mechanically as weighted average of dimension scores)
- `dimensions` (copied verbatim from score files by the assembly script)

## Output — summary.md

Write a one-page summary (under 800 words) in the language specified by
`output_language` in strategy.yaml (default: zh-CN). Word budgets here are
counted by `scripts.cli_utils.count_word_equivalents`: in Chinese, Japanese or
Korean two characters count as one word, so 800 words is about 1,600 characters.

**BQ score display rule:** when quoting the
overall BQ score, quote `tier_context.bq_score_overall` — the one-decimal
value `scripts/assemble.py` stores in `bq_analysis.json:scores.overall`. Never print more precision (a
summary saying "7.86" beside a canonical "7.9" reads as two different
scores to the human cross-referencing them).

If the combined `summary.md` (This Run's Update section ≤150 words +
Current View section ≤650 words) exceeds 800 words after you've
truncated low-priority items (low_signal_news list, optional agent
notes), log a warning to `run_meta.warnings` but still emit the
output. The machine artifact `bq_analysis.json` is unaffected; the
≤800 constraint applies only to `summary.md`.

Structure:
1. **Verdict line**: Ticker | BQ score | Recommendation | Conviction | One-line thesis
2. **Key metrics table**: up to 8 of the most telling numbers from key_metrics
   (compact table) — fewer when key_metrics holds fewer
3. **Bull case** (2-3 bullets): What's working, with evidence
4. **Bear case** (2-3 bullets): What could go wrong, with evidence
5. **Key contradictions** (if any): Where the dimensions disagree
6. **Catalyst calendar**: Next 3-6 months of key events — factual dates only,
   no investment impact analysis (mark estimated dates with ~)
7. **Bottom line**: One paragraph synthesis — is this a high-quality business?

This is the ONLY human-facing output from score-business. Make it sharp,
opinionated, and useful for a fast decision on whether to dig deeper.
All evidence references should point back to specific data
(e.g., "[Q3 revenue +12% YoY]") but do not need full source tags — those
are in the JSON.

## DL3c — Currency note (conditional)

A `currency_conversion` block may be present when the underlying
statements are non-USD and were FX-converted to USD by upstream producers
(extract_fcf / historical_multiples / adr/correct). The block is present
iff `basis == "usd_converted"`; USD-native artifacts emit no
`currency_conversion` key (invariant 7).

**Where to read it (synthesis runs BEFORE assembly — `bq_analysis.json`
does not exist yet):** check the gated data artifacts in order —
`data/adr_correction.json`, `data/historical_multiples.json`,
`data/fcf_inputs.json` — and use the first `currency_conversion` block
found (assembly later propagates the same cert to the canonical root).
If none of those files exists or carries the block, there is no
conversion — omit the note.

When the block IS present, render a one-line note immediately under the
Verdict line in `summary.md` and translate to the configured
`output_language`:

> **Currency note**: Statements originally in `{source_currency}`; valuation
> metrics converted to USD at quarter-end FX (`{fx_source}`). FX risk is
> excluded from the intrinsic-value calculation.

Fields read from the `currency_conversion` block:
- `source_currency` — ISO 4217 (e.g. `JPY`, `EUR`)
- `fx_source` — producer identifier (e.g. `yfinance:JPY=X`)

When the block is absent, DO NOT render that note. Absence says nothing
about the currency of the statements: that is `currency` on the rows of
`02_financial_data.json`. The dimension files name a currency other than USD
beside the amount: keep it beside every statement amount you quote (`¥3.76T`,
`JPY 3.76T`), never `$`.

The cert block is propagated by `scripts/assemble.py` (§3.7.4) from any
`post_dl3c_usd_converted` input artifact; consumers of this prompt read it
via the typed loader `scripts/schemas/bq_analysis.load_bq_analysis`.
