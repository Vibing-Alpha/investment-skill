# Investment Thesis — Known Failure Patterns

## Data Issues

### Partial trading day volume — SUPERSEDED, do not apply the old heuristic
`scripts/indicators.py` now decides this deterministically from
`snapshot.time` and drops an unproven trailing bar from every block before
computing. Read `indicators.json:input_completeness` and treat it as
authoritative; `prompts/evaluate-technical.md` says how.

**Do NOT judge it by volume.** The old rule here — "last bar's volume <50%
of the 20-day average means partial-day data" — was measured against all 42
stored price artifacts and is wrong 2 times in 3: BE 2026-08-11 sits at 0.49
and MRAAY 2026-08-05 at 0.12, and both are COMPLETE sessions (a genuinely
quiet day and genuinely thin OTC trading). Applying it there marks real
sessions as unusable and lowers confidence for no reason.

### Price staleness
BQ data may be days old when thesis is run. For volatile stocks (ATR >5%),
even one day changes ER/CE materially. If price data is >2 trading days
old, warn the user that valuation metrics may be stale.

### Cross-market peer tickers
Peers like 005930.KS (Samsung) or 000660.KS (SK Hynix) use K-IFRS, not
US GAAP. Samsung's P/E is conglomerate-level, not semiconductor-segment.
Direct multiple comparison is misleading — flag the accounting basis
difference in valuation output.

## Valuation Pitfalls

### Cyclical stocks: low trailing P/E trap
Memory, commodity, and cyclical semiconductor stocks show low trailing P/E
at cycle peaks. This is NOT cheapness — it is the market pricing in
earnings mean-reversion. At a peak or trough the
earnings methods, forward P/E included, set no `mid`
(`prompts/evaluate-valuation.md`, Fair Value Range rule 4); normalized or
mid-cycle earnings belong in a scenario.

### Pre-profit companies
If TTM FCF is negative, reverse DCF cannot run, and nothing else changes: the
methods that set `mid` follow TTM net income, not FCF.

### GAAP vs non-GAAP EPS divergence
Companies with large amortization (e.g., AMD post-Xilinx) show GAAP EPS
far below non-GAAP. If the GAAP/non-GAAP ratio of the same four quarters is
<0.7, flag it; trailing P/E then sets no `mid`, and forward P/E still can.

### Valuation producer fail-close — expected, not a retryable crash
`historical_multiples` and `extract_fcf` legitimately emit `status: error` for
whole classes of issuer (correct DL4/DL3c behavior, NOT a producer bug to retry);
`reverse_dcf` is then **`status: skipped`** — the orchestrator doesn't invoke it
when `fcf_inputs.json:status == error` (§3.3 caller-chain gate), and it self-skips
on invalid/null FCF. The fail-close classes:
- **Non-consecutive quarters** (any non-Dec-FYE filer whose standalone fiscal Q4
  lives only in the 10-K) → `fcf_selection_reason:
  insufficient_quarters_for_aligned_window`. The FMP fallback back-fills THIS
  cohort (and missing-fiscal-Q4) — verify the producer actually ran before
  assuming fail-close. (FMP does NOT fix the next two.)
- **Unknown ADR ratio** → `adr_ratio_correction_required`.
- **Non-USD annual-only statements** → `fx_unsupported_annual_path`.
- **Year-to-date CUMULATIVE cash-flow row** → `fcf_selection_reason:
  cumulative_cash_flow_suspected`. US 10-Q cash flows are YTD by construction;
  when a provider does not de-cumulate them the row's quarter KEY is still
  well-formed, so DL4 accepts it and summing the window double-counts earlier
  quarters. This is a DATA defect, not weak cash generation — do not read it
  as such. When `historical_multiples.json` also suppressed `ev_ebitda` for
  it (check its `warnings`), report the two omissions as one cause. FMP does
  not fix this.

Action: emit the skipped `reverse_dcf` stub exactly as `prompts/evaluate-valuation.md`
specifies (its `reason` rule: `quote_not_usd` for a quote in another currency, the joined
`errors` when `status == "error"`, otherwise `fcf_selection_reason`) — do NOT
fabricate a successful DCF or hand-build the producer artifact. With DCF /
2Y-self-history unavailable, fall back to peers + reconciled `metrics_snapshot` +
forward consensus + scenario — these usually still yield a per-share fair value,
so ER stays computable. The synthesis agent emits `expected_return: null` ONLY
when a scenario target is null or skipped (all of them in the un-anchorable
cohort), never merely because DCF/history is unavailable; CE follows
mechanically downstream (no agent fabricates a number; valuation itself does not
emit ER/CE). For an ADR, resolve value via the home-line ticker's dimensionless
multiples × FX × ADR-ratio — never the yfinance `metrics_snapshot` market_cap alone; such a
value serves a scenario and sets no `mid`.

### Peer-set hygiene
`prompts/evaluate-valuation.md` carries the peer-multiple rules (USD-only
`medians`, the `n == 1` "not a peer anchor — omit or cite single-source at lower
confidence" rule, cross-market accounting-basis caveat), and `scripts/peers.py`
already drops tickers it can't quote (delisted → silently absent, logged in
`errors`). Rule 2 of Fair Value Range also refuses a median with the company's
own supplier or customer: a supplier carrying a much higher gross margin drags
the median up and makes the target look falsely cheap. A median recomputed
without it serves scenarios only, and needs n ≥ 3.

## Technical Analysis

### MA200 approximation
indicators.py computes from 6 months of daily data — not enough for true
MA200. The technical agent approximates from weekly data. Note this as
approximate in the output.

## Alpha Discovery

### Jevons Paradox in efficiency technologies
When a company publishes memory/compute efficiency technology (e.g.,
Google TurboQuant) AND simultaneously increases hardware procurement,
the efficiency gain is being absorbed by demand growth. The market may
overreact to the efficiency announcement — check the publisher's own
procurement behavior as the more reliable signal.

## Delta Era

### `events.json` meta block is Gate 4 load-bearing
If the events agent doesn't emit `meta.output_version == "8.0"`, Gate
4 fails on every rerun and events is never reused. The agent prompt
at `prompts/evaluate-events.md` spells out the exact required shape —
don't drift from it.

### `meta.generated_at` is provenance, NOT in the rewrite allow-list
Every reuse preserves `meta.generated_at` verbatim as the anchor for
"when was this content freshly generated". The `rewrite_stale_date_fields`
helper deliberately excludes it from its allow-list. If you see a
stale-looking `generated_at` on a reused events.json, that's correct
— it's the original generation date, not today's rerun date.

### `reuse_meta.reused_from` must preserve the chain
On each reuse, copy the prior's `reuse_meta.reused_from` verbatim if
present; otherwise normalize prior's `meta.generated_at`. Do NOT reset
to "today" or "prior run's date" — that would shrink the classifier's
since_date window on each reuse and miss material news.

### Anchor extracted ONCE before mutation
`read_prior_events_run_date` must be called BEFORE
`rewrite_stale_date_fields` or any other mutation of the prior events
doc. Step 2 stores the anchor; Step 3 threads it through verbatim.
Re-deriving in Step 3 would fail on chained reuses.
