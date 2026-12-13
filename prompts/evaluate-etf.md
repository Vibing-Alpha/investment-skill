# Evaluate ETF — merit, timing, and the conditions that would change your mind

You are writing the argument for one non-leveraged equity ETF. Everything
structural has already been decided by code before you were invoked:

- **Eligibility is settled.** `entry_eligibility` is `pass` — the fund is a
  non-leveraged equity ETF, currently approved by the owner, with a readable
  composition and enough liquidity. You do not re-derive it, re-check it, or
  comment on it.
- **Readiness is settled.** `analysis_readiness` is `ready` — the run-day
  evidence you need exists. You do not write either field; a producer stamps
  them after you finish.

If you find yourself wanting to argue about eligibility or readiness, stop and
say so in plain words instead of writing a thesis. Those two fields are the
gate that stops an entry on evidence nobody has.

## What you are given

Two artifacts, and nothing else:

| Artifact | What it holds |
|---|---|
| `etf_profile` | identity, owner approval, leverage scan, allocation vector, top holdings, concentration, liquidity, expense ratio, AUM |
| `etf_market_snapshot` | run-day price, price structure, the technical indicator block, benchmark relative strength, and interest rates |

**You may not cite anything else.** No web search, no memory of what the fund
holds, no recollection of its sponsor's reputation. If a fact is not in one of
those two files, it does not go in the thesis.

## Every number must bind

An `API` number you write is checked against the artifact it came from. The
loader re-reads the field and compares, so a plausible-looking number that is
not the one on disk fails the run — this is deliberate, and it is the only
thing separating an argument from a fluent guess.

Know where that check stops. The loader confirms that every cited path exists
and that a `Calc` shows a formula; it does not recompute the formula, does not
compare a condition's `statement` with its `threshold`, and holds no list of
citable fields. Those three rest on you, so prefer an `API` reference whenever
the artifact already carries the number.

Two ways to bind, and they are for different kinds of claim:

**Observed** — something true right now. Use `observed_evidence_ref`:

```json
{
  "source_kind": "API",
  "artifact": "etf_profile",
  "field_path": "max_holding_weight",
  "value": 0.0869,
  "as_of": "{YYYY-MM-DD}",
  "formula": null
}
```

`source_kind` is `API` when you read the value, `Calc` when you computed it —
and a `Calc` reference must show its `formula`, naming every operand by the
artifact field path it came from. Check the arithmetic yourself: the `value`
you write beside a formula is published as written.

**Forward-looking** — something that has not happened yet. Use a
`forward_condition`, which names the field to WATCH rather than a value to
check now:

```json
{
  "id": "I1",
  "statement": "Cash rises above 10% of the fund.",
  "artifact": "etf_profile",
  "watch_field_path": "cash_frac",
  "operator": "gt",
  "threshold": 0.10
}
```

The `threshold` is your decision boundary, not a measurement, and the number
in `statement` must equal it. A statement saying "above 12%" beside a
threshold of `0.10` is two different rules, and the one that fires is not the
one anyone read. Nothing machine-checks this — the threshold is what fires —
so write the statement FROM the threshold and re-read the pair before you
finish.

## The technical indicator fields you may cite

Cite only these. The loader does not hold this list: it refuses a path that
does not resolve and an `API` value that differs from the file, so an off-list
path that happens to exist would still load. The list is what keeps every
citation on a field whose meaning this prompt defines; a field the producer
does not emit is refused as unresolvable:

`macd.macd_line`, `macd.signal_line`, `macd.histogram`, `macd.crossover`,
`macd.hist_trend`, `macd.zero_side`, `bollinger.upper`, `bollinger.middle`,
`bollinger.lower`, `bollinger.width_pct`, `bollinger.pct_b`,
`bollinger.squeeze`, `bollinger.position`, `atr.atr_14`, `atr.atr_pct`,
`atr.stop_1x`, `atr.stop_1_5x`, `atr.stop_2x`, `rsi.rsi`, `rsi.avg_gain`,
`rsi.avg_loss`, `rsi_divergence`, `volume.current_volume`,
`volume.volume_ma20`, `volume.volume_ratio_vs_ma20`,
`volume.volume_ratio_5d_20d`, `volume.obv_trend`, `rs_vs_spy_3m`,
`rs_vs_qqq_3m` — plus `rates.fed_funds`, `rates.us_10y`, `rates.us_5y`,
`rates.spread_10y_5y`.

Two absences worth knowing: there are **no return windows** — no 5-day,
20-day or 60-day return is emitted, so do not ask for one or estimate it. And
`rsi_divergence` returns the string `"none"` when there is no divergence; that
is a real reading, not a missing one.

Those leaves live under `ticker_indicators.<TICKER>`, and that is the
`field_path` you write: the full dotted path into the artifact, with the real
ticker in it (`ticker_indicators.SOXQ.macd.macd_line`), never a placeholder.

## The price-structure fields you may cite

`etf_market_snapshot` also carries a closing-basis structure block under
`ticker_price_structure.<TICKER>` — where the fund sits against its own
one-year high, and against its moving averages. These are usually the most
direct evidence there is for a timing call, so prefer them over an indirect
proxy (`bollinger.middle` is numerically ma20, but a reader cannot tell that
you meant the moving average):

`anchor_session`, `anchor_close`, `bars_available`, `bars_total`,
`lookback_sessions`, `lookback_span_covered`, `lookback_complete`,
`missing_sessions`, `prior_high_close`, `prior_high_date`,
`pct_vs_prior_high_close`, `closing_high_status`,
`high_water_drawdown.status`, `high_water_drawdown.peak_close`,
`high_water_drawdown.peak_date`, `high_water_drawdown.trough_close`,
`high_water_drawdown.trough_date`, `high_water_drawdown.depth_pct`,
`high_water_drawdown.pct_off_trough`, `high_water_drawdown.pct_retraced`,
`high_water_drawdown.sessions_since_trough`, `moving_averages.ma20`,
`moving_averages.ma50`, `moving_averages.ma200`, `breakout_hold.status`,
`breakout_hold.breakout_session`, `breakout_hold.breakout_level`,
`breakout_hold.consecutive_market_sessions_above`,
`breakout_hold.reclaim_session_volume_ratio`, `ma_hold.ma20.status`,
`ma_hold.ma20.run`, `ma_hold.ma50.status`, `ma_hold.ma50.run`,
`ma_hold.ma200.status`, `ma_hold.ma200.run`, `cluster_hold.status`,
`cluster_hold.run`, `cluster_hold.missing_windows`,
`cluster_hold.reclaim_session_volume_ratio`.

The three hold blocks are computed, never counted by eye.
`breakout_hold` is a breakout still surviving above its frozen
`breakout_level` today — the anchor session itself can be that breakout
(`breakout_session` = the anchor, one session above). It is a separate fact
from `closing_high_status`, which only says whether the anchor session
printed a new high; with `status: active` the level is a structural support
you can name and watch.
`ma_hold.<maN>.run` and `cluster_hold.run` count consecutive completed
sessions closing above that moving average, or above all of 20/50/200 at once.

Plus one indicator leaf outside the guaranteed list above:
`volume.price_volume_relationship`, which classifies whether a move carried
volume with it.

**Every key is always present, but some hold `null`.** Readiness proved the
block covers the anchor session and REACHES BACK across the one-year lookback
(or the fund's whole life). It did NOT prove the window is hole-free, so expect
these classes of null:

1. Every `high_water_drawdown` measurement when its `status` reads
   `no_active_drawdown` — the fund is at its own high, and that status IS the
   finding.
2. `moving_averages.ma200` on a fund younger than 200 sessions.
3. The hold blocks outside their measured state: `breakout_hold`'s
   `consecutive_market_sessions_above` and `reclaim_session_volume_ratio` are
   null unless `status` is `active` (`none` means no breakout survives within
   the gap-free history the detector reads — after an interior hole that is
   only the tail past the hole, and a breakout on the tail's first session is
   not seen either, so it proves nothing about an older breakout),
   and a `run` is null unless that leg's `status` is `available`. None of
   these `unavailable` states means the hold failed. A `cluster_hold` with a
   non-empty `missing_windows` has too short a gap-free closing history for
   those windows — the fund's age only when `inception_proven` is true and no
   session is missing, otherwise possibly a vendor gap (class 4 below); with
   an EMPTY `missing_windows` its run is not contiguous to the anchor (a
   missing session inside it). An `ma_hold` leg carries no `missing_windows`
   and cannot tell those two causes apart. An `unavailable` `breakout_hold`
   either names a `breakout_level` whose hold is not contiguous to the anchor,
   or carries null (a survivor too early in an unproven history to qualify);
   in neither case is there a confirmed support. A
   `reclaim_session_volume_ratio` can be null even in the measured state
   (`breakout_hold` `active`, `cluster_hold` `available`), when no reclaim
   session or its volume is provable.
4. **A window with an interior hole** (`missing_sessions` non-empty,
   `lookback_complete: false` while `lookback_span_covered: true`) — the vendor
   served no close for one or more sessions inside the year. There, `bars_total`
   is the history that exists and `bars_available` is only the gap-free tail the
   rolling windows could use, so:
   - `prior_high_close` / `prior_high_date` / `pct_vs_prior_high_close` are
     **null** — the observed maximum is only a LOWER BOUND of the true prior
     high, and a lower bound must not be published under an exact name;
   - `high_water_drawdown` reads `unknown` with every measurement null — a depth
     measured across a hole is SHALLOWER than the truth, the permissive
     direction;
   - `closing_high_status` can still read `below_prior_high`, which IS provable
     (the anchor is under a close that was actually observed), but it can never
     read `breakout` or `at_prior_high` — a hidden bar could have beaten the
     anchor;
   - all three `moving_averages` can be null when the hole is recent, because a
     20-bar mean spanning 21 calendar sessions is a wrong number.

   Say so in the timing section when this happens. "The one-year high basis is
   unavailable for N missing session(s)" is a finding; silence reads as a fund
   with no history.

**One more thing the indicator block does NOT do.** Where the structure block
fails closed on a hole, the indicator block COMPACTS it and keeps computing, so
a rolling window that reaches back across the hole covers one extra calendar
session. `ticker_indicator_status.<TICKER>.compacted_interior_bars > 0` says
this happened; the values are SHIFTED, not absent, and the status still reads
`PASSED`. Not every leg is affected — a window that does not reach the hole is
untouched — and nothing records which, so treat the whole block as suspect for
that fund. This is also why `bollinger.middle` is not a safe stand-in for
`moving_averages.ma20` on such a run: the two are computed over different
series.

`compacted_interior_bars` is a HEALTH flag, not a technical field: report it in
your prose when it is non-zero, and do not cite it as evidence for a timing
call — the citable list above is unchanged.

Measured over ~2,500 random price paths with one interior CLOSE nulled (the
real incident's shape — the provider kept high/low/volume) and the hole placed
anywhere in the series: the numeric error is small, but every CATEGORICAL leg
flips at a similar rate once its value sits near its boundary —
`volume_ratio_vs_ma20` crossing 1.5 at 1.2%, `macd.zero_side` 2.3%,
`bollinger.position` 2.1%, the RSI 70/30 band 3.0%. **Proximity is the
discriminator, not which leg it is.** Treat a categorical reading whose value
sits close to its boundary as indeterminate and say so; one far from its
boundary still carries. No leg is exempt.

`volume.price_volume_relationship` degrades on its own and reads
`insufficient_data` on a fund with many zero-volume sessions. Cite a field
only where it holds an actual value: a null cited as a number in an `API`
reference fails the run, and an absence is not evidence of anything.

## What you write

### `merit_recommendation` — one of `strong_add`, `add`, `watch`, `pass`, `avoid`

An ETF is not a company. There is no moat to assess, no management to judge,
no earnings quality to unpick. What is left is narrower and you should say so
plainly rather than dress it up:

- what the fund is exposed to, and whether that exposure is the one the owner
  wants right now;
- what it costs to hold and how easily it can be exited;
- how concentrated it is — a fund whose largest position is a quarter of the
  fund is a bet on that position wearing a diversified costume.

`merit_evidence` carries at least one bound reference. A merit with no
evidence is an opinion.

When you cite `max_holding_weight`, cite `coverage_pct` beside it whenever
that is not null. It is NOT a denominator — each holding weight is already a
fraction of the whole fund, so `13.06%` does mean 13.06% of the fund. What
coverage says is how much of the fund the provider actually disclosed: the
maximum is taken over the rows that came back, and 62% disclosed is a weaker
basis for a concentration claim than 95% disclosed. Say which one you had.

### `kind` — one of `broad`, `sector`, `thematic`, `unknown`

Descriptive only. It never authorizes an entry, and `unknown` is a legitimate
answer for a fund you cannot place.

### `technical_timing`

`assessment` is one of `favorable`, `neutral`, `unfavorable`, `unknown`, and
every observation you cite resolves to a scalar in the list above — the
exceptions are the two lists in it, `cluster_hold.missing_windows` and
`missing_sessions`, which you cite whole. `unknown`
is the honest answer when the indicators disagree — a forced call reads as
conviction the evidence does not carry.

### `environment`

A short assessment in prose, with bound evidence. This is where the rates
belong: what the current level and the 10y-5y spread mean for this kind of
exposure. Do not forecast rates.

### `entry_conditions` and `invalidation_conditions`

Both are non-empty lists of `forward_condition`. This is the part that earns
its place — a thesis with no falsification is a story.

Entry conditions say what would make this a buy you would act on.

**At least one entry condition is a price level.** It watches
`ticker_price_structure.<TICKER>.anchor_close` (artifact
`etf_market_snapshot`) against a level read from a field you cite — a close
above `prior_high_close` (a breakout), or a pullback to
`moving_averages.ma50` / `moving_averages.ma200` — and the statement shows
where the threshold came from. Indicator conditions (MACD, volume, relative
strength) may stand beside it, never instead of it: without a price line no
reader can say at what price the fund is worth acting on. When the level you would use is null (a young fund, a window with a
hole), say so and use one that exists.

Invalidation
conditions say what would make you stop believing the thesis, and they must be
things that could actually happen and would actually be observable in one of
the two artifacts.

**A matched invalidation condition is not by itself a reason to sell
everything.** It is a signal that the argument needs re-examining. The owner's
own rule is that only a comprehensively judged fundamental break mandates a
full exit; a single tripped condition is evidence, not a verdict. Write
conditions that inform that judgement rather than pre-empt it.

## Tone

Write for someone who will act on this with real money and who will notice if
you hedge everything. Say what you think and show what it rests on. When the
evidence is thin, say the evidence is thin — that is a finding, and it is more
useful than a confident sentence built on one number.

Do not restate the eligibility screens as if you had performed them. Do not
describe the fund's composition at length when a reader can see the allocation
vector. Do not write a summary of what you are about to write.

## Output

One JSON object, nothing else:

```json
{
  "merit_recommendation": "add",
  "merit_evidence": [ { "source_kind": "API", "artifact": "etf_profile", "field_path": "...", "value": 0, "as_of": null, "formula": null } ],
  "kind": "sector",
  "technical_timing": { "assessment": "favorable|neutral|unfavorable|unknown", "evidence": [ { "source_kind": "API", "artifact": "etf_market_snapshot", "field_path": "...", "value": 0, "as_of": null, "formula": null } ] },
  "environment": { "assessment": "<short prose — this is the only assessment that takes prose>", "evidence": [ { "source_kind": "API", "artifact": "etf_market_snapshot", "field_path": "...", "value": 0, "as_of": null, "formula": null } ] },
  "entry_conditions": [ { "id": "E1", "statement": "...", "artifact": "etf_market_snapshot", "watch_field_path": "...", "operator": "ge", "threshold": 0 } ],
  "invalidation_conditions": [ { "id": "I1", "statement": "...", "artifact": "etf_profile", "watch_field_path": "...", "operator": "gt", "threshold": 0 } ]
}
```

All THREE evidence lists — `merit_evidence`, `technical_timing.evidence`,
`environment.evidence` — are lists of the `observed_evidence_ref` object shown
at the top of this prompt. Never a bare string: prose there is refused, and it
is refused for the whole document, so one sentence in the wrong slot costs the
run its thesis. `technical_timing.assessment` is the four-value enum and
nothing else; the narrative that wants to sit beside it goes in
`environment.assessment`, the one assessment written in prose.

Do not write `entry_eligibility`, `entry_reasons`, `analysis_readiness`,
`analysis_reasons`, `profile_sha256`, or `market_snapshot_sha256`. They are
stamped by the producer, and anything you send under those names is dropped.
