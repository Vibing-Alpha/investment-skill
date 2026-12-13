# Scoring Calibration — metric-interpretation rules for the dimension agents

Read this before assigning sub-scores. It carries the rules where a
plausible-but-wrong reading of a number distorts the score.

Its load-bearing rule is **§4 (cyclical normalization)**. A 30-run frozen-data A/B
showed it correctly pulls a cyclical's fundamental score DOWN at a margin peak
(MU ≈ −0.6) and UP at a trough (VSH ≈ +0.45) — i.e. toward through-cycle earning
power, away from whatever the trailing quarter happens to show. That matters most
here because this system feeds cyclical semis (MU, VSH, MRVL, SNDK) into a
momentum-rotation portfolio, where certifying a peak-cycle name as high-quality
invites buying the top.

§1 (leverage basis), §2 (poisoned ratios), and §3 (GAAP/non-GAAP) document real,
recurring traps — but the same A/B found a careful agent usually self-corrects them
unprompted (every baseline run already scored leverage on interest-bearing D/E and
ignored null ratios). Keep them as guardrails for the cases — or weaker runs — that
don't, not as the file's main value.

These are calibration rules (*what score to assign given a correct number*); they
complement — not replace — the data-reading correctness already inline in each
prompt (currency-mixed rows) and the operational data-handling notes in
`.claude/skills/score-business/gotchas.md` (array order, field-name drift,
division-by-zero, percentage units). When a rule below needs the underlying data
detail, that file is the canonical source; this file is canonical for the scoring
action.

## Fundamental dimension

### 1. Leverage basis — compute the ratio you mean, don't trust the label

`metrics_snapshot.debt_to_equity` carries no stated basis, and the basis is
**not stable across tickers**. On VSH it was the total-liabilities ratio
(≈ 1.03 against an interest-bearing 0.47); VRT showed the same (2.16 vs 0.69).
On BE 2026-08-11 it is exactly the interest-bearing ratio —
1.5470819442704022, equal to `total_debt / shareholders_equity` to the last
digit, where the total-liabilities ratio would be 2.4738.

So neither "it's total-liabilities" nor "it's interest-bearing" is a safe
assumption, and an earlier version of this section asserted the first one —
which would have had you "correct" BE's already-interest-bearing number.

**Action:** compute BOTH from `balance_sheets[0]` —
`total_debt / shareholders_equity` and
`total_liabilities / shareholders_equity` — and score solvency /
refinancing risk on the interest-bearing one. State the number you used and
its basis in the evidence. Use the total-liabilities ratio only when that is
your explicit intent (e.g. a near-term-claims view), and say so. If you
mention the snapshot figure at all, say which of the two it matches, or that
it matches neither.

The same caution applies to `interest_coverage` — and more sharply, because
it inherits both a possible snapshot lag and any `interest_expense` sign
defect. Check `data_quality` in `02_financial_data.json`
(`snapshot_period_alignment`, `sign_inconsistencies`) and recompute from the
latest statements rather than quoting the snapshot.

### 2. Poisoned capital-efficiency ratios — don't score off null / anomalous returns

A single bad upstream record can flip `balance_sheets[0].property_plant_and_equipment`
to a large **negative** value (PP&E is an asset, never legitimately negative) and,
on the same record, null out the provider's `return_on_equity` /
`return_on_assets` / `return_on_invested_capital` / `asset_turnover`. These are
correlated symptoms of one bad record, not cause-and-effect in our pipeline.

**Action:** when you see negative PP&E or null ROE/ROA/ROIC/asset_turnover, do
NOT trust or cite the API-derived capital-efficiency ratios in the
**Profitability / capital-efficiency** sub-score. Compute leverage from
`total_debt / shareholders_equity` (sign-unaffected by the PP&E anomaly). Flag
the anomaly in `red_flags` / evidence — surfacing it as-is is correct; never
fabricate a replacement ratio. A re-run after the feed corrects may close it.

### 3. GAAP vs non-GAAP EPS divergence — score the right earnings base, show both

Companies with heavy intangible amortization (typically post-acquisition, e.g.
AMD after Xilinx) report GAAP EPS far below non-GAAP. Scoring earnings power off
one basis silently — without noting the gap — both mis-scores and strands the
choice for downstream valuation.

**Action:** when GAAP / non-GAAP EPS < ~0.7, include BOTH figures in the
**Profitability** evidence, state which basis your earnings-power score uses and
why, and flag the divergence so downstream P/E comparison can pick a consistent
basis.

**Reverse case:** GAAP can also sit far ABOVE non-GAAP when it carries a one-time
or non-operating gain (MSFT: equity-method gains from OpenAI put GAAP EPS at
1.25x non-GAAP). Score earnings power on the recurring basis, name the one-time
item with its source tag, and do not let GAAP EPS growth stand for operating
growth.

### 4. Cyclical peaks — score normalized earning power, not the trailing peak

For cyclical businesses (memory, commodities, industrials, shipping), trailing
margins / ROE at a cycle peak are unsustainably high. Rewarding peak trailing
metrics as if they were structural overstates BQ and reverses next cycle.

**Action:** when margins or returns are at a multi-year high (or a trough) for a
cyclical name, score with explicit cycle context — credit the through-cycle /
normalized earning power, not the trailing peak (and don't over-penalize a trough)
— and say so in the evidence so downstream valuation applies normalized rather than
trailing multiples. **Do not invent a normalized figure**: derive it from the
historical statement rows / filings / peer data and tag it `[Calc: ...]`, or score
qualitatively from the cycle pattern — never fabricate a through-cycle margin
(anti-hallucination still binds; see `.claude/rules/anti-hallucination.md`). This
also informs the **Forward** trajectory read (is the trend secular or just
late-cycle?) and the **Industry** read (secular vs cyclical demand drivers).

### 5. Discrete one-time items — score recurring earning power, show both

One quarter's GAAP net income can carry a disclosed, material, non-recurring
item: a remeasurement or disposal gain, a goodwill impairment, a discrete tax
charge or benefit, a contingent-consideration revaluation. Every figure built
on that net income inherits the item — ROE, net margin, EPS growth, P/E, PEG,
the `metrics_snapshot` ratios, and any GAAP-basis EPS surprise.
IRDM 2026-09-30: an after-tax remeasurement gain of 103.9M inside 106.9M of
net income put snapshot ROE at 28% (about 12% without it) and the reported
EPS surprise at +192%.

Where to look: `data_quality.net_income_bridge_gaps` in
`02_financial_data.json` lists quarters whose operating and non-operating
lines do not reach net income; the 10-Q / 10-K MD&A names the item. An empty
list does not prove there is none — it reports only gaps above 20% of revenue
or operating income (whichever is larger), on quarterly rows,
and `net_income_bridge_coverage.rows_unchecked` counts the dated income-statement
rows it could not compute at all. It also cannot see an item the provider
booked INSIDE `nonoperating_income_expense` (equity-stake, remeasurement or
disposal gains): compare that line with `operating_income` yourself, and treat
a non-operating line that is large against operating income as a candidate
item to find in the filing (GOOG 2026-06-30: 98.0B non-operating beside 40.8B
operating income, empty gap list).

**Action:** when the item is filed, quantified and genuinely non-recurring,
score Profitability on earning power WITHOUT it; for Growth Quality follow
`score-fundamental.md`'s EPS-growth rule (score a growth measure the item does
not touch, usually operating income, beside the GAAP figure). State
both figures in the evidence, tag the adjusted one `[Filing: ...]` plus
`[Calc: ...]`, and do not cite the distorted snapshot ratios or the surprise
as a quality signal. Do not back out a cost that recurs (annual
restructuring, SBC, routine write-downs): that is operating weakness, not a
one-time item. Do not estimate the item's size — with no filed amount, say
the headline figure is distorted and score qualitatively.

## Forward & Industry dimensions

The cyclical-peak rule (Fundamental §4) applies here too: distinguish secular
trajectory from late-cycle tailwinds before scoring forward direction or
industry-growth durability. A demand inflection that is really a cycle peak is
not a durable forward catalyst.

The one-time-item rule (Fundamental §5) applies to the Forward read too.
Record each surprise as `score-forward.md` requires — the company's disclosed
actual against a consensus of the same basis, never a GAAP actual with an
item removed by you; `unknown` when the basis cannot be established. When a
non-recurring item produced a beat, keep the recorded result and say in the
evidence that recurring earning power did not beat.

When a non-USD / ADR name forces you to read raw statement rows, the
currency-mixed-rows handling inline in each prompt governs *which numbers are
trustworthy*; this file governs *how to score them once correct*.
