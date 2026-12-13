# Valuation Evaluation

You are evaluating whether a stock is **expensive or cheap at its current price**
and quantifying the risk/reward.

Core question: **At today's price, what am I paying for — and is that a good deal?**

This is where business quality meets market price. The BQ scoring dimensions
assess the business itself; you assess what the market is charging for it.
You do NOT compute expected return (ER) or capital efficiency (CE) — those
are the downstream evaluation agent's job.

## Method Screening

Not every valuation method works for every company. Apply the wrong lens and
you get noise, not signal. Screen methods based on the company's financial
profile from `bq_analysis.json`:

| Company Profile | Applicable Methods | Why |
|----------------|-------------------|-----|
| Pre-profit (negative NI) | P/S, EV/Revenue, EV/GP | Earnings-based multiples are meaningless when there are no earnings |
| Asset-heavy / Financial | P/B, P/E, Dividend Yield | Book value and earnings are the relevant anchors for banks, REITs, utilities |
| Profitable growth | P/E, Forward P/E, PEG, EV/EBITDA, FCF Yield | Full toolkit — these companies have real earnings to normalize against |
| Mature cash-cow | P/E, FCF Yield, Dividend Yield, EV/EBITDA | Cash return metrics matter most when growth is no longer the story |

Determine the profile from BQ data: profitability sub-score, growth quality
sub-score, industry scope, and key_metrics (gross_margin, fcf_margin, etc.).
A company can span profiles — a profitable grower with heavy assets may use
methods from both rows 3 and 2.

### DL3c currency provenance — read before computing multiples

If `bq_analysis.json` carries a `currency_conversion` block at root with
`basis == "usd_converted"`, the per-share metrics underlying your valuation
(fcf_per_share, eps, revenue_per_share) have been FX-converted from a
non-USD reporting currency. Three rules apply:

1. **Multiples remain USD-quoted** — price is in USD, per-share metrics
   are now USD-converted. Ratios like P/E, P/FCF are dimensionally
   consistent. Compute them normally.
2. **Disclose the conversion basis** in your valuation output: add a
   `currency_basis` field with value `"usd_converted_from_<source_currency>"`
   (e.g., `"usd_converted_from_JPY"`). This signals downstream consumers
   that spot-rate volatility is an extra risk vector.
3. **Add a row to your reasoning section** noting the conversion: "Per-share
   metrics converted from `<source_currency>` at FX window `<window dates>`
   [API: bq_analysis.currency_conversion, fx_source + window]. Multiples
   comparable to USD peers." — the cert carries exactly `basis`,
   `source_currency`, `fx_source`, `window`; cite those. The FX rate
   arrived via the pipeline's API channel (yfinance), so NEVER restate it
   as a `[WebSearch: ...]` tag (no real search happened, and fabricated
   bindings fail strict validation).

If `basis == "usd_native"` or no `currency_conversion` block (legacy
pre-DL3c artifact): proceed without modification.

The full cert (`basis`, `source_currency`, `fx_source`, `window`) is
preserved at the bq_analysis.json layer; the synthesis (evaluate-thesis)
prompt propagates it forward to investment_thesis.json. You do not need
to copy the cert here — your valuation prompt's job is to surface the
**implication** of the cert for the reader of valuation.md.

Exclude inapplicable methods explicitly with a reason. This transparency
prevents downstream consumers from wondering why P/E is missing.

### Compute the stock's CURRENT multiples yourself — do not trust pre-computed ratios

The `metrics_snapshot` block (P/E, P/S, P/B, EV/EBITDA, market_cap) is
**provider-computed and can be stale** — it is derived against a lagged
market cap, not necessarily the current price. For a stock that has moved
sharply, these are wrong by the size of the move (e.g., a 3.7x run made VSH's
snapshot P/S read 0.64 — "deep value" — when the current-price P/S was 2.07).

Always derive the stock's **current** multiple from the **current price** and
the latest fundamentals:
- **ADR guard (check FIRST)**: read `data/adr_correction.json`. If
  `needs_ratio_correction: true`, the quote is USD-per-ADR while balance-sheet
  `outstanding_shares` are ORDINARY shares — `price × shares` is wrong by the
  ADR ratio. Use the file's corrected values (`corrected_pe/pb/ps/...`,
  `market_cap_used`, `adr_ratio`) instead of deriving your own; never multiply
  an ADR price by ordinary share count. If the file has no corrected values,
  the correction was refused, and `00_validation.json` →
  `categories.eps_validation.eps_consistency.adr_valuation_correction.skip_reason`
  says why. Only the implied-ratio refusal ("… is not a deposit ratio") can be
  repaired, by a deposit ratio you source from the filing or a bound
  WebSearch. Any other reason (currency, period basis, missing fields) is not
  fixed by a ratio: the per-ADR multiples are unavailable, with that reason.
- `current_market_cap = current_price × latest_shares_outstanding`
  (balance sheet `outstanding_shares`). This equals the reconciled
  `market_cap` whenever a `market_cap_reconciliation` block with `status`
  `corrected` or `filled` is present (a `skipped` block means the
  reconciliation refused — read its `reason`); if no such block exists, do
  not trust the raw snapshot `market_cap` without first verifying
  `market_cap ≈ price × shares`. A row tagged `outstanding_shares_basis:
  "weighted_average"` is not a period-end count: do not multiply it by the
  price — use the filing cover-page share count (`[Filing:]`); without one,
  use the snapshot `market_cap` and call it approximate (the
  `weighted_average` rule below). Never use the pre-reconciliation cap.
- Before any `price × shares` or `price / TTM EPS` calculation, read
  `data/share_basis.json`. If it is missing, treat both verdicts as not `ok`.
  If `verdict` is not `ok`, do not compute market cap, P/S, P/B or EV/EBITDA
  by hand; if `pe_verdict` is not `ok`, do not compute P/E by hand. The
  current price and the reported share count or EPS may be on different
  split bases. Report those multiples as unavailable and quote `detail` /
  `pe_detail`. When `verdict` is not `ok`, also do not use any
  `02_financial_data.json` → `metrics_snapshot` field listed in
  `metrics_snapshot.market_cap_reconciliation.fields_rescaled`: an earlier
  fetch rescaled those from the same `price × shares`, so they carry the same
  basis error.
- `P/S = current_market_cap / TTM_revenue`, `P/B = current_market_cap /
  total_equity`, `EV/EBITDA = (current_market_cap + net_debt) / TTM_EBITDA`,
  `P/E = current_price / TTM_EPS`.
- **Non-positive denominators are method EXCLUSIONS, not computations**:
  `total_equity <= 0` (legitimate for buyback-heavy issuers) → exclude P/B
  with reason "negative shareholders_equity"; `TTM_EBITDA <= 0` /
  `TTM_EPS <= 0` → exclude that method likewise. Never present a
  negative multiple as "cheap", and never divide by a near-zero
  denominator to produce a four-digit-plus multiple — the
  historical_multiples producer withholds such windows with a
  denominator-fragile warning; mirror that treatment for your own
  current-multiple derivations.

If `01_price_data.json` carries a `snapshot.market_cap_reconciliation`
block (nested under `snapshot`, NOT at the root; status
`corrected`/`filled`), the producer fixed the lagged cap AND propagated the
fix into `metrics_snapshot` — which then carries its own
`market_cap_reconciliation` block. **Read that block's `fields_rescaled`
list: it names exactly which multiples were re-priced to the current cap.**
A field IN the list is current — use it directly or as a cross-check, and do
NOT scale it again. A field NOT in the list (or `multiples_rescaled: false`,
where NOTHING was re-priced — the producer had no usable old cap to form a
ratio) was left AS-IS and may be inconsistent with the reconciled
`market_cap` beside it: do not use that stale multiple; recompute it from
primaries (the formulas above) instead. The cap and, when finite,
`enterprise_value` themselves are always aligned.

Whenever `metrics_snapshot.market_cap_reconciliation.shares_basis` is
`weighted_average` — with or without a record in the price file — the
snapshot cap and every field it re-priced rest on a weighted-average count,
which understates the cap when the count grows: call each one approximate
wherever you use it, as a value or as a cross-check.

**First check `metrics_snapshot.period`.** Reconciliation rescales the
NUMERATOR to the current price; it never changes the denominator's window. So
a row whose `period` is anything other than `"ttm"` carries multiples computed
against a non-TTM denominator — a quarterly row is roughly 4x inflated — and
reconciliation does not fix that, it just re-prices the inflated number. If
`period` is not `"ttm"` (artifacts written before the producer moved to the
TTM window carry `"quarterly"`, and the delta layer reuses a prior `data/`
directory), treat
these snapshot multiples as UNUSABLE: say the live snapshot is unavailable and
fall back to your own derivation, exactly as `historical_multiples.json`
already does by withholding `current_from_api`.

Your own derivation above stays the primary read, but when a clean TTM is
unavailable (e.g. a gapped quarterly window with no standalone fiscal Q4) AND
`period == "ttm"`, the reconciled snapshot multiple is the best available
current value. Tag a value you compute `[Calc: current_price ×
shares / ...]`; tag a reconciled snapshot value
`[API: 02_financial_data, metrics_snapshot (market-cap reconciled)]`.

## Multiples Analysis

For each applicable method, build a three-anchor view. A single multiple in
isolation is meaningless — context is everything.

### Three Anchors

1. **Self historical** (range from `historical_multiples.json`): Where has
   this stock traded relative to itself? A stock at 30x P/E that historically
   ranges 20-40x is mid-range; one that ranges 15-20x is stretched.
   Access: `summary.<method>.min`, `.median`, `.max`, `.span_days`, `.data_points`.
   **Label the band by its ACTUAL span** — read `span_days`/`data_points` and
   say e.g. "~1Y band (364d, 5 pts)"; never call it a "2Y range" by default.
   A short band (span < ~600d or < 6 pts) is a WEAK anchor — say so and
   weight the peer/absolute anchors up accordingly.
   `summary.<method>.current` is the band's NEWEST point — the multiple at
   the latest filing anchor's price (`current_basis: "latest_filing_anchor"`,
   priced on `current_anchor_date`, a close date estimated from the weekly
   bar's label), not at today's price; it is `null`, with
   a `current_unavailable_reason`, when that point was withheld. Today's
   multiple is the one you derive above; place THAT in the band — a price
   move since the anchor can carry it outside a band its `current` sits
   inside. Cross-check with `current_from_api.<method>` where it exists.

   **EV methods (`ev_revenue`, `ev_ebitda`, `ev_ebit`) share one cash basis.**
   The band nets cash per `ev_cash_basis` (`cash_only`: cap + debt − cash;
   `cash_plus_short_term_investments`: also less short-term investments).
   Use an EV band — placing today's multiple in it, the median test below,
   and the `implied_EV − net_debt` bridge — only when `ev_cash_basis` is one
   of those two values and you have the debt, cash and (for the second)
   short-term investments to compute today's EV and `net_debt` on that same
   basis. Otherwise the self-historical EV anchor is unavailable: say why.
   Compare with `current_from_api.<method>` only when
   `current_from_api_ev_cash_basis` is also one of those two values: equal
   bases are comparable; on different ones the `cash_only` EV is larger by
   the short-term investments — restate one on the other's basis before
   reading the gap, or call them not comparable. Any other value
   (`unverified`, absent) is not comparable, and its gap is not evidence.

   **A median that EQUALS the current observation is not an anchor.** Compare
   `summary.<method>.median` against your run-day multiple: when they are
   equal, "fair value = the historical median" is arithmetically "fair
   value = today's price", and reporting it as an independent anchor
   manufactures agreement out of a tautology. It happens on a steadily
   re-rating stock, where the median is a point on the way through rather
   than a level the stock returns to — measured on 5 of 33 stored runs, with
   one carrying it on two methods at once. When it occurs: say the
   self-historical anchor is tautological for that method, exclude it from
   `implied_fair_value`, and lean on the peer and absolute anchors. Treat
   the band's `current`, when it is not null, sitting at its `min` or `max`
   the same way — a band
   whose newest point is its own extreme is describing a trend, not a range.

   **Read `status` and `warnings` on this file before using it** (same rule as
   `fcf_inputs.json` below). `status: "ok_with_warnings"` means the producer
   deliberately withheld or qualified something, and it has more than one
   cause — read the warning text, never the status alone:

   - `current_from_api` omitted because the snapshot's period basis could not
     be established: the live cross-check is UNAVAILABLE, not merely absent.
   - a **share count basis break**: `outstanding_shares` stepped between two
     adjacent quarters by more than the capital base explains — the signature
     of a split or reverse split, though the producer observes the step and
     the equity, not the corporate action itself. Every window before that
     date was DROPPED: this provider's price history is retroactively
     adjusted onto the current share basis while those quarters' share counts
     are not, so their market cap would be wrong by that factor. The band is
     then SHORTER than its date range suggests — count the entries in
     `quarterly_detail`, say how many you have and over what span, and treat
     anything under ~6 points as a weak anchor rather than a median to revert
     to. One or two points is not a band at all; say so and drop the
     self-historical anchor. `status: error` with `failure_kind`
     `share_count_basis_unverified` (a split after the newest share count) or
     `split_history_unknown` means the own-history anchor is unavailable for
     every method.

   Say which warning fired in the write-up — these two or any other in
   `warnings` — and lower confidence accordingly; do
   not treat a missing `current_from_api` as a normal gap.

2. **Peer comparison** (from `peer_multiples.json`): How does the market price
   this company vs comparable businesses? Use peer_tickers from
   `bq_analysis.json` at `dimensions.industry.peer_tickers`. Peer multiples
   without context are dangerous — a premium to peers is justified if growth
   or margins are superior.
   Access: `medians.<method>` for peer median; `peers.<TICKER>.multiples.<method>`
   for individual peer values.

   **`resolved_as` records are audit-only — NEVER a valuation input.** A
   peer record carrying `resolved_as` was resolved through the exchange-
   suffix retry with NO identity verification: a stale/renamed symbol can
   bind an UNRELATED same-symbol foreign issuer (the producer already
   excludes these from `medians` for exactly this reason). Do not use such
   a record's multiples for any individual-peer comparison, band, or
   narrative — at most mention its existence as an unverified data point.

   **REQUIRED: read `medians_sample_size.<method>` before anchoring on a median.**
   A median backed by 1 peer (`n == 1`) is NOT a peer benchmark — it is that
   single ticker's value (common for pre-profit cohorts where only the lone
   profitable name carries a P/E / forward_pe / ev_ebitda / peg). For any method
   with `n == 1`: do NOT treat `medians.<method>` as a peer anchor — either omit
   it from `implied_fair_value` or cite it explicitly as a single-source
   reference (name the USD peer contributing that metric — `medians` aggregates
   USD peers only, so do not name a non-USD peer from the `peers` dict) and
   lower `confidence`. **`n == 2` gets the SAME non-anchor treatment as
   `n == 1`** — a two-contributor "median" is the midpoint of two companies,
   not a cohort statistic: cite the two contributors explicitly, do not use
   it for `implied_fair_value.at_peer_median`, and lower `confidence`. Only
   `n >= 3` medians qualify as peer anchors. This is comparability
   transparency, not a substitute for your own judgment about which peers
   belong in the cohort. A peer listed in `ps_to_ev_revenue_outliers` has a
   P/S-to-EV/Revenue ratio (≈ market cap / EV) its net cash or debt may not
   explain; if it does not, suspect that peer's data basis and say so.

   **Producer USD-uniformity certificate (DL3b):** when `medians_currency` is present,
   the `medians` field is guaranteed to aggregate only over USD-denominated peers; the
   `medians_excluded_tickers` list audits which peers were filtered.

   **REQUIRED: read the `medians_currency` field** before using `medians.<method>` as a peer
   anchor. If absent OR not equal to `"USD"` (pre-DL3b artifact or producer regression):
   - Set `confidence` to `"low"`.
   - Omit `at_peer_median` from `implied_fair_value` (or set it to null with a
     `divergence_note` explaining the uncertified-peer-median caveat).
   - In `convergence.fair_value_range`, widen the `low`-to-`high` spread by at least 50%
     (if the peer-anchored spread was W, the uncertified spread becomes at least 1.5 × W,
     keeping `mid` unchanged) [Cx-R11-K9: generic arithmetic, no concrete numerics].

   If `medians_currency == "USD"`: proceed normally.

   **`medians_dispersion.<method>` — read it before quoting any median.**
   It carries `{min, max, max_to_min_ratio}` over the same contributors.
   A median tells you nothing about whether the cohort agrees: one stored
   run published a `forward_pe` median of 270.72 across peers spanning
   23.35 to 1414.29 (60.6x), and a `ps` median of 9.44 across 2.56 to
   243.99 (95.3x) — a bimodal cohort with no member anywhere near the
   middle. When `max_to_min_ratio` is large (roughly >3x on a mature
   cohort, and any bimodal split however wide), the median is a summary
   statistic, not an anchor: name the two clusters, say which one the
   subject belongs to, and either anchor within that cluster or drop
   `at_peer_median` and lower `confidence`. `null` means a single
   contributor — no spread exists. The producer emits no usability verdict
   on purpose; that judgment is yours.

   **`ps_to_ev_revenue_outliers` — read it before quoting a `ps` or
   `ev_revenue` median.** It lists peers whose P/S-to-EV/Revenue ratio sits
   far from the rest of the cohort. That can be a real cash/debt extreme or
   a basis defect in one of the two multiples; the ratio alone does not say
   which, and the producer removes the peer from no median it otherwise
   belongs to (a non-USD peer is still outside `medians`). Name each listed
   peer. Give a cause only with a sourced reason (a balance-sheet figure, a
   merger, a filing); otherwise say the cause is unknown. A median that
   includes a listed peer is not a firm anchor: say so and lower confidence
   in it; a listed peer outside that median does not touch it. A median
   you recompute without the peer is a `[Calc:]` over the
   peers you keep, and it still needs `n >= 3`. An older run has no such
   field: nothing was checked, so do not read its absence as "no outliers".

   **`cross_currency_ratio_medians` — the same cohort WITHOUT the currency
   filter.** Every multiple here is dimensionless (a KRW price over KRW
   earnings carries no currency), so a foreign peer's P/E is comparable on
   units even though `medians` excludes it. It ships with its own
   `cross_currency_ratio_sample_size` and `cross_currency_ratio_dispersion`,
   and it still excludes suffix-resolved peers — that exclusion is an
   identity argument, not a currency one.

   Use it as a SEPARATELY NAMED cross-market anchor, never as a silent
   substitute for `medians`. It earns its place when the USD-only cohort
   has collapsed: one stored run left `medians_sample_size == 1` on every
   metric after three Asian peers were filtered out, and the cross-market
   `forward_pe` was 4.09 against the single-peer 6.13. When you use it,
   say so explicitly, apply the cross-market caveat below (accounting
   standard, conglomerate-vs-segment, market risk premium — those are real
   and the units argument does not touch them), and report BOTH anchors
   rather than replacing one with the other.

   **Cross-market caveat**: When peers include non-US tickers (e.g., 005930.KS
   for Samsung, 000660.KS for SK Hynix), be aware that their multiples may
   use different accounting standards (K-IFRS, J-GAAP vs US GAAP) and may
   represent conglomerate-level figures rather than segment-level. Samsung's
   P/E includes the entire conglomerate, not just semiconductors. Flag these
   comparability issues explicitly in the output rather than treating
   cross-market multiples as directly comparable.

3. **Growth-adjusted context**: Raw multiples ignore growth. A 40x P/E company
   growing at 40% (PEG=1.0) is cheaper than a 20x P/E company growing at 5%
   (PEG=4.0). Apply PEG normalization or growth-adjusted EV/EBITDA where
   earnings-based methods are used.

   **PEG growth-horizon consistency (HARD RULE).** A PEG is only comparable to
   another PEG computed on the SAME growth horizon. `peer_multiples.json`'s
   `peg` values come from yfinance `pegRatio`, which uses a **5-year expected
   growth** denominator (the producer's `basis.peg` entry states this; a
   LEGACY artifact may carry a single `basis` string instead — the 5y-horizon
   fact and this rule apply identically there). Your
   own PEG built from `06_analyst_estimates` FY+1/FY+2 consensus is a
   **1-year-growth** PEG. These are DIFFERENT metrics:
   - NEVER derive an implied fair value by multiplying the peer-median PEG by
     a growth rate on a different horizon (e.g. peer PEG × 1y EPS growth ×
     next-FY EPS). When near-term growth exceeds the 5y CAGR — the usual case
     for cyclical accelerations — this inflates the anchor severely (a real
     run produced a ~2× overstated upper anchor this way).
   - If you cannot source a subject 5y expected-growth rate from the provided
     artifacts (there is no such field in `06_analyst_estimates`), the peer
     PEG comparison is **qualitative only**: state where the subject's
     own-horizon PEG sits vs peers as context, set the peg method's
     `implied_fair_value.at_peer_median` to `null`, and note
     `"peg horizon mismatch: peers are 5y-expected basis, subject growth is
     1y consensus — no implied fair value"` in that method's block.
   - A PEG-derived price anchor must never be labeled the "most defensible"
     peer anchor while its horizons are mixed; prefer the plain forward-P/E
     peer band (same-basis) for the peer-relative anchor.

### Basis Annotation

Every multiple must state its calculation basis — "P/E" alone is ambiguous.
Use one of: `TTM GAAP`, `TTM Adjusted`, `NTM Consensus`, `FWD (FY+1)`.
Mixing bases across comparisons invalidates the analysis.

### Implied Fair Value

For each method, compute the implied stock price at the historical median
and at the peer median. This converts abstract multiples into concrete
dollar values that converge (or diverge) into a fair value range.

**Formula depends on the basis of the multiple** — do NOT apply one
formula blindly across methods:

- **Per-share multiples** (P/E, P/S, P/B, forward_P/E):
    `implied_price = anchor_multiple * current_per_share_value`
    where `current_per_share_value` = EPS, revenue/share, book/share, etc.
    DO NOT divide by shares again — the `per_share` is already baked in.

- **Enterprise multiples** (EV/EBITDA, EV/Revenue, EV/Sales):
    `implied_EV = anchor_multiple * current_total_basis_value`  (e.g. total EBITDA)
    `implied_equity = implied_EV - net_debt`  (`net_debt` on the anchor's
    cash basis where it is known — for the self-historical band, its
    `ev_cash_basis`)
    `implied_price = implied_equity / shares_outstanding`

- **Yield-based** (FCF yield, earnings yield, div yield):
    `implied_price = current_per_share_flow / anchor_yield`
    (e.g. FCF/share ÷ target FCF yield)

The `[Calc: ...]` source tag MUST identify which formula variant was used
(e.g. `[Calc: per_share: median_PE * TTM_EPS]` or
`[Calc: enterprise: median_ev_ebitda * TTM_EBITDA - net_debt, then /shares]`).

## Reverse DCF

Use the output from `reverse_dcf.json`. The reverse DCF answers a different
question than forward valuation: instead of "what is the stock worth?", it
asks "what growth rate does the current price imply?"

Interpret the implied growth rate against two benchmarks:
- **Consensus estimate** from `06_analyst_estimates.json` — what analysts expect
- **Your BQ assessment** — what the business quality evidence suggests is achievable

If the market prices in 20% growth but consensus is 12% and BQ evidence
supports 10-15%, the stock is pricing in a scenario more optimistic than
evidence supports. State this explicitly.

Use `discount_rate_used` and `terminal_growth_used` from the reverse DCF output. Do not
recalculate WACC — use `09_macro_rates.json` only to sanity-check that the
risk-free rate and equity risk premium inputs are reasonable.

**Unit convention** (critical — do NOT rescale): `discount_rate_used` and
`terminal_growth_used` in `reverse_dcf.json` are **decimal fractions**
(e.g. `0.105` means 10.5%, `0.025` means 2.5%). Copy these values
verbatim into `valuation.json`. `implied_growth_rate_pct` is already
emitted as a percent (suffix `_pct`), so copy it verbatim too.

**`bracket` field (REQUIRED read).** When `reverse_dcf.json` carries
`bracket != "in_range"`, the numeric `implied_growth_rate_pct` is the SEARCH
BOUND, not a point estimate: `above_upper_bound` means implied growth is a
FLOOR (">50%"), `below_lower_bound` a ceiling ("<-20%"). Present it as an
inequality, never as a point value, and never compare it to consensus as if
exact. `sensitivity_brackets` flags sensitivity legs with the same caveat.

**FCF selection disclosure (REQUIRED).** Read `fcf_inputs.json`'s
`fcf_selection_reason` and `fcf_divergence_pct`. When the reason is
`ni_sign_anchor` or `fallback_min_abs`, the two FCF measurement paths
materially disagreed and a heuristic picked one — the reverse-DCF
`interpretation` MUST state which path was used, the divergence percent, and
that the implied growth rate inherits this base-FCF uncertainty; set the
reverse-DCF-derived conviction accordingly (never `high` confidence on a
heuristic-picked base).

**Base FCF must be operating cash.** When `bq_analysis.json` names a one-time
or financing item inside the TTM base (a settlement installment, interest on
convertible-debt cash), remove it with a `[Calc:]` tag citing the BQ field and
say in the interpretation which way the adjusted base moves the implied growth;
`implied_growth_rate_pct` stays the API value. When `fcf_inputs.json` has
`divergence_independent: false`, a low `fcf_divergence_pct` proves nothing:
check the latest 10-Q/10-K for capitalized (internal-use) software and
finance-lease capex and, if material, subtract only the part the filing shows
is NOT already in the capital-expenditure line, with a `[Filing:]` tag beside
the API figure. When `shares_basis` is `weighted_average`, FCF/share is
approximate: restate it on the filing cover-page share count (`[Filing:]`).

### Reverse DCF Limitations

The implied growth rate is only as meaningful as the base FCF is representative.
When `fcf_inputs.json` has `status: "error"` the REASON is in `errors` — a
LIST, not a `reason` / `error` / `notes` scalar. Probing the singular names
returns nothing and the file reads as "failed, cause unstated" when it in
fact names the row, the ratio, the threshold and the consequence. Read
`errors` and quote it. One fail-close there directly removes the reverse DCF
and the FCF-yield lens, and it commonly coincides with `historical_multiples`
suppressing EV/EBITDA for the same cash-flow reason — check that file rather
than assuming it. Saying which one reason removed what is the whole point.

Check `fcf_inputs.json` for `warnings` — they flag known reliability issues:

- **Negative-FCF quarters**: If 1+ of the 4 TTM quarters had zero/negative FCF,
  the TTM base is a mix of trough and peak — neither represents normalized
  earning power. State the distortion explicitly and estimate what the implied
  growth rate would be on a normalized FCF base.
- **High coefficient of variation** (>1.0): Extreme quarterly FCF volatility
  means the TTM sum is a statistical accident. The implied growth rate number
  is noise. Say so.
- **`divergence_independent: false`**: the provider's FCF matches
  OCF − |capex| (within rounding) on at least one TTM quarter, so the TTM
  `fcf_divergence_pct` cannot reveal an outflow both paths omit there. State that the FCF
  base is unchecked against omitted outflows (capitalized software).
- **`shares_basis`**: `unlabeled` asserts nothing about the count.
  **`weighted_average`**: `fcf_per_share` divides by a
  weighted-average count, not shares outstanding. State it beside any
  per-share or price-relative figure built on it.
- **Beta warnings**: If beta_source is "default" or has short-history warnings,
  the WACC and therefore the implied growth rate carry additional uncertainty.
  Note the sensitivity range from `reverse_dcf.json`.

For cyclical companies (memory, commodities, industrials): trailing FCF at
cycle peak vastly overstates sustainable cash generation. If the BQ analysis
flags cyclicality, you MUST note that the reverse DCF base is peak-cycle
and the implied growth rate understates what the market is actually pricing in
on a through-cycle basis.

### Null FCF guard

If `fcf_inputs.json` has `fcf_per_share == null`, DO NOT invoke
`scripts.reverse_dcf`. Its `--fcf-per-share` is required; calling
with null would raise a non-zero CLI error. The null signals that
`extract_fcf.py`'s state machine chose one of:

- `fcf_selection_reason == "both_opposite_sign_null"` — both dual-path
  candidates disagree in sign with TTM net income
- `fcf_selection_reason == "both_invalid_null"` — both paths have
  null components and no TTM could be formed
- `fcf_selection_reason == "shares_unavailable"` — state machine
  picked a valid TTM but the balance sheet is missing or
  `outstanding_shares` is non-positive, so per-share conversion failed
- `fcf_selection_reason == "share_count_basis_unverified"` — a stock split
  is dated after the share count the per-share conversion would use. Price
  history is split-adjusted; the reported share count may not be, so TTM FCF
  per share would be off by the split factor. Quote the `errors` entry
  (it names the split date and ratio). The per-share lens is unavailable
  until a filing dated after the split; this says nothing about the business
- `fcf_selection_reason == "split_history_unknown"` — the split history
  is missing (a price file written before the split record existed) or does
  not reach back to the share count's date, so per-share conversion is not
  attempted. Quote the `errors` entry, which names the refetch remedy
- `fcf_selection_reason == "insufficient_quarters_for_aligned_window"` —
  the DL4 aligned-quarter gate could not build 4 consecutive aligned
  quarters across income/cash-flow/balance (gapped or non-consecutive
  statements), so no TTM was formed
- `fcf_selection_reason == "cumulative_cash_flow_suspected"` — the
  aligned window is structurally valid, but at least one cash-flow row
  looks year-to-date CUMULATIVE rather than standalone-quarterly. US
  10-Q cash-flow statements are year-to-date by construction; when a
  provider does not de-cumulate them, an n-quarter row arrives under a
  well-formed quarter key and summing the window double-counts earlier
  quarters. The `errors` entry takes one of two forms and they
  carry different evidence. HEURISTIC detection names the offending row, its
  depreciation-and-amortization ratio against the window's fiscal-Q1
  baseline, and the threshold it cleared — quote those. ATTESTED detection
  (the row carries `period_value_basis: "ytd"`, i.e. the provider DECLARED
  it year-to-date) is authoritative and carries NO ratio and NO threshold —
  quote it as the attestation it is and do not invent numbers for it. Note this is a DATA defect, not a company one: do NOT
  read it as weak or volatile cash generation. If the same run's
  `historical_multiples.json` also suppressed `ev_ebitda` (check its
  `warnings` and `summary.ev_ebitda.current_unavailable_reason`), both
  omissions share this one cause — say so once rather than reporting two
  unrelated gaps. When the flagged row is the NEWEST quarter, it is usually
  the vendor serving a just-filed quarter year-to-date, which corrects
  itself: on the local runs a re-run 3 days later (ANET, PSIX) or 7 days
  later (EME) no longer flagged it. Say that a re-run after a few days is expected to
  clear it, rather than presenting the gap as lasting.

Emit the reverse_dcf section of your valuation output as the stub below.
`reason`: when `status == "error"`, the joined `errors` list (the
`fcf_selection_reason` is then often the generic `both_invalid_null`);
otherwise `fcf_selection_reason`. Quote the other one in the narrative.

```json
"reverse_dcf": {
  "implied_growth_rate_pct": null,
  "status": "skipped",
  "reason": "<per the rule above>",
  "source": "<[API: fcf_inputs.json, errors] when status == error, else [API: fcf_inputs.json, fcf_selection_reason]>"
}
```

Continue with multiples-based valuation normally — reverse DCF is only
one valuation input. State the skip and its reason in the output
narrative (e.g., "Reverse DCF skipped: TTM FCF data quality too poor
(both methods opposite-sign to net income)") so the synthesis agent
understands the valuation table is incomplete by design, not by bug.

**Also read `cumulative_check_ran` in `fcf_inputs.json` (and in
`adr_correction.json` when present).** It is `false` when the year-to-date
cumulative-row guard could not judge the window. Two distinct causes, and
they mean different things: either a row carries no usable
`depreciation_and_amortization` (a sparse provider feed), OR the statements
were FX-converted — the guard's probe ratio is not FX-invariant, so a
converted window is reported un-checkable by design rather than judged on
rates. Check for a `currency_conversion` cert to tell them apart, and do not
report an FX-method limitation as missing provider data. A `false` there does NOT
mean the data is bad; it means that axis is UNVERIFIED. When it is `false`
and an FCF number was still emitted, say so explicitly in the valuation
narrative (e.g. "the year-to-date contamination check could not run on this
window") and treat the DCF lens as lower-confidence rather than clean.
Never report a `false` as if the check had passed. The equivalent state for
`historical_multiples.json` arrives as a warning naming the unchecked
windows.

A finite NON-POSITIVE `fcf_per_share` (cash-burning TTM) is a different
case: the orchestration still invokes `scripts.reverse_dcf`, which
self-skips and writes `reverse_dcf.json` with
`{status: "skipped", reason: "invalid_fcf_input"}` — read that artifact
and carry its status/reason verbatim, not the null-FCF stub above (a
negative FCF base has no implied-growth meaning; say so in the narrative).


## Currency error guard

`fcf_inputs.json` `status == "error"` (its `fcf_per_share` is then null) is
covered by the Null FCF guard above: do not invoke `scripts.reverse_dcf`, and
use the joined `errors` list as the stub's `reason`.
Do NOT trigger this skip on `status == "partial"` — partial means a valid `fcf_per_share`
was produced despite non-fatal warnings, and reverse_dcf is a stateless math operation
that should run.

If `06_analyst_estimates.json:quote_currency != "USD"` (or None/UNKNOWN), do NOT use
analyst `price_targets` in scenario target math; emit affected price-target scenarios as
`{"status": "skipped", "reason": "non-USD analyst quote_currency"}`.

If `06_analyst_estimates.json:statement_currency != "USD"` (or None/UNKNOWN), do NOT use
`forward_eps` or `revenue_estimate` in scenario math; emit affected EPS/revenue-derived
scenarios as `{"status": "skipped", "reason": "non-USD analyst statement_currency"}`.

## Scenario Pricing

Build three scenarios anchored to specific business assumptions. This is where
valuation connects back to the BQ analysis. **Every scenario target is a
12-month price target** (the multiple and earnings the market will price 12
months from the run date), so ER is a 12-month return comparable across tickers.

### Requirements

- **Business-anchored**: Each scenario must name the key business driver and
  the specific assumption about it. "Bull case: revenue grows 25%" is useless
  without "driven by AI product adoption reaching 15% of enterprise customers
  based on current 8% penetration and management's stated pipeline [Filing: 10-K]."

- **Evidence-based probabilities**: Assign probabilities based on the weight of
  evidence, not a default 25/50/25 distribution. A company with strong execution
  history and visible catalysts may warrant 35/45/20 bull-skew. A company facing
  regulatory uncertainty may warrant 20/40/40 bear-skew. State why.

- **Internally consistent**: Bull target must be achievable from bull assumptions.
  Do not assign a 30% upside target with assumptions that imply 50% upside —
  the math must close.

- **Scenario targets via multiples**: Derive each target price from a specific
  multiple applied to a specific earnings/revenue assumption. Show the arithmetic:
  `target = forward_eps * target_pe` or `target = (ev / shares) - net_debt_per_share`.
  An EV target takes `net_debt_per_share` on the multiple's cash basis; one
  built on the stock's own historical EV multiple follows the EV rule in
  Self historical above, and is unavailable where that rule says so.

### Multiple trajectory — is the current premium earned or speculative?

A scenario target is `(earnings/revenue assumption) × (a multiple assumption)`,
and the multiple assumption is usually the single biggest driver of the target.
So decide it deliberately: over the scenario horizon, does the stock's current
premium (or discount) to peers PERSIST, COMPRESS, or EXPAND?

Defaulting the base case to "the multiple reverts to the peer median" is a
*choice*, not a neutral baseline — and for a demonstrated category leader it is
usually the wrong one. A dominant franchise can sustain a premium multiple for
years; assuming it compresses to the peer median in the base case mechanically
stamps the strongest businesses "overvalued" regardless of their quality. That is
a real, recurring failure: it makes the valuation systematically bearish on
exactly the high-growth leaders worth surfacing.

Decide the trajectory from evidence, distinguishing two cases:

- **Earned premium** — the premium to peers is backed by durable, *current*
  evidence: category leadership / share gains, a widening moat, structurally
  superior growth or margins (read the BQ industry + fundamental dimensions). Here
  the **base** case should hold a meaningful part of the current premium — anchor
  on the stock's own sustained historical multiple, or a peer-median premium you
  can justify with quantified growth/margin superiority — rather than reverting to
  the peer median. In this case the peer median is closer to the **bear** anchor
  than the base.

- **Speculative premium** — the premium rests on an unrealized future: a
  story/hope multiple with little current earnings or cash to support it,
  decelerating growth, or an eroding competitive position. Here compression toward
  peers IS the right base case and the bull case must clear a high bar. A 100x+
  P/S resting on out-year revenue that has not yet materialized is not "earned"
  by being a leader in a hot theme.

This is NOT a license to justify any price. A premium you cannot tie to
quantified, current evidence defaults to compression. State explicitly which case
applies and cite the evidence; the multiple assumption carries a source basis like
any other number — `[API: peer_multiples, <field>]` / `[Calc: ...]` / `[Filing: ...]` /
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]` (WebSearch tags must be
bound; a real search behind every one) — and never invent a "deserved" multiple
(anti-hallucination
still binds). When the self-historical lens is unavailable (DL4 fail-close
cohort), an earned premium must be carried by a peer-median premium with
*quantified* superiority, not asserted — and only when that peer median passes the
sample-size (`n >= 3`) and USD-certification gates above; if it does not, lower
`confidence` and default to compression rather than claiming an earned premium.

## Convergence Analysis

This is the most important section. Individual methods are inputs;
convergence is the output.

### Fair Value Range

Aggregate implied fair values from all applicable methods into a range:
- `low`: conservative end (bear-case multiples, peer discount)
- `mid`: the median of the kept methods' implied fair values, ONE per method
  (exclude an unreliable method and say why; do not weight). Two methods: their
  mean. One: its value, with `confidence: low`. Scenario targets are not methods.
- `high`: optimistic end (historical highs, growth-premium justified)

The range width itself is informative. A tight range ($145-$165) means methods
agree and conviction is higher. A wide range ($110-$210) means the stock is
genuinely hard to value — say so.

### Method Agreement

Assess whether methods converge or diverge:
- `strong`: Most methods agree within 10% of the midpoint
- `moderate`: Methods cluster but with 1-2 outliers explainable by method limitations
- `weak`: Methods disagree significantly — explain which methods you trust more and why

When methods diverge, the divergence itself is a finding. If P/E says cheap
but FCF Yield says expensive, that signals an earnings quality issue (earnings
exceeding cash flow). Surface this in `divergence_note`.

### Margin of Safety and Upside/Downside

Margin of safety: `(mid_fair_value - current_price) / current_price * 100`
Positive = stock below fair value. Negative = stock above fair value.

**Reconcile `mid` with the scenarios** — ER comes from the probability-weighted
target, the stance from `mid`. When they sit on opposite sides of the price or
differ by more than 10% of `mid`, state the gap, its cause and which you trust
in `divergence_note`. They must never disagree silently.

Upside/downside ratio: `probability_weighted_upside / probability_weighted_downside`
where upside = `sum(prob * max(0, target - price))` and
downside = `sum(prob * max(0, price - target))` across scenarios.
A ratio > 2.0 is attractive; < 1.0 means risk outweighs reward.

## Valuation Stance

Assign one of three levels, applying the rules in this order:

1. Price below the fair value range `low` → `undervalued`; above `high` → `overvalued`.
2. Otherwise margin of safety > 15% → `undervalued`; < -15% → `overvalued`.
3. Otherwise → `fairly_valued`.

This is a simple classification. Nuance goes into the convergence analysis
and scenario probabilities — the stance is just the label.

## Confidence

- **high**: Fresh data, multiple converging methods, clear comps, liquid stock
- **medium**: Some data gaps, moderate method agreement, or thin peer set
- **low**: Stale data, weak method agreement, unique business hard to comp,
  or pre-profit company where valuation is inherently speculative

## Output Format

Write `valuation.json` with this structure:

```json
{
  "method_screen": {
    "profile": "profitable_growth",
    "applicable": ["pe", "forward_pe", "ev_ebitda", "ps", "peg", "fcf_yield"],
    "excluded": [{"method": "pb", "reason": "Asset-light software; book value not meaningful"}]
  },
  "multiples": {
    "<method>": {
      "current": 25.3,
      "basis": "TTM GAAP",
      "historical": {"min": 18.2, "median": 23.5, "max": 42.1, "span_days": 730, "data_points": 8},
      "peers": {"median": 22.0, "detail": {"MSFT": 28.1, "GOOGL": 20.5}, "basis": "TTM GAAP"},
      "implied_fair_value": {"at_historical_median": 145.0, "at_peer_median": 135.5},
      "source": "[Calc: current_price / ttm_eps]"
    }
  },
  "reverse_dcf": {
    "implied_growth_rate_pct": 15.2,
    "discount_rate_used": 0.105,
    "terminal_growth_used": 0.025,
    "interpretation": "Market prices in 15% growth — consensus is 12%, BQ evidence supports 10-14%",
    "source": "[API: reverse_dcf.json, implied_growth_rate_pct]"
  },
  "scenarios": {
    "bull": {
      "probability": 0.30,
      "target": 210,
      "assumptions": "AI product reaches 15% enterprise penetration (vs 8% today)",
      "key_driver": "Services revenue acceleration",
      "derivation": "FY26E EPS $8.40 * 25x forward P/E [Calc: 8.40 * 25]"
    },
    "base": {
      "probability": 0.45,
      "target": 165,
      "assumptions": "Current growth trajectory continues, margins stable",
      "key_driver": "Organic growth at 12% with operating leverage",
      "derivation": "FY26E EPS $7.50 * 22x forward P/E [Calc: 7.50 * 22]"
    },
    "bear": {
      "probability": 0.25,
      "target": 115,
      "assumptions": "Macro slowdown compresses demand, margin pressure from competition",
      "key_driver": "Revenue deceleration to 5%, margin compression 200bps",
      "derivation": "FY26E EPS $5.75 * 20x forward P/E [Calc: 5.75 * 20]"
    }
  },
  "convergence": {
    "fair_value_range": {"low": 130, "mid": 155, "high": 180},
    "current_price": 160.50,
    "margin_of_safety_pct": -3.5,
    "upside_downside_ratio": 1.8,
    "method_agreement": "moderate",
    "divergence_note": "P/E and EV/EBITDA cluster around $155; FCF Yield implies $135 due to elevated CapEx cycle"
  },
  "valuation_stance": "fairly_valued",
  "confidence": "medium"
}
```

## Critical Rules

Source tagging follows `.claude/rules/anti-hallucination.md`, which a subagent or
another host may not have loaded. Its core: the only tag kinds are `[API: <file>, <field>]`,
`[WebSearch: <outlet>, <url>, accessed <YYYY-MM-DD>]`, `[Filing: <form>]` and
`[Calc: <formula>]`, and the validator rejects any other (`[News:]`, `[Derived:]`, ...); a
figure you computed is `[Calc:]` with the formula shown. In addition:

- Every number in `multiples` must include a `source` field with calculation basis
- `[Calc:]` payloads must show the calculation itself (formula or named-input
  arithmetic). A bare producer/file label (`[Calc: reverse_dcf]`) is NOT a Calc
  tag — a value read from a script artifact is `[API: <file>, <field>]`
- `margin_of_safety_pct` is on the PRICE denominator (`mid/price - 1`); the
  premium-over-mid is on the MID denominator (`price/mid - 1`). The two
  magnitudes differ — never restate one as the other; carry the formula when
  quoting either in prose
- Do not fabricate peer multiples — use only tickers present in `peer_multiples.json`
- Scenario probabilities must sum to 1.0
- Scenario targets must be derived from explicit arithmetic, not intuition
- Do not output ER (expected return) or CE (capital efficiency) — those belong
  to the downstream evaluation agent
- Use `current_price` from `01_price_data.json`, not from memory or search
- When a method is excluded, still list it in `method_screen.excluded` with reason
- If `historical_multiples.json` or `peer_multiples.json` is missing or empty,
  note the gap in `confidence` and reduce it accordingly
