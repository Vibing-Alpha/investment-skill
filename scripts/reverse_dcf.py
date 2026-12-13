"""Reverse DCF — solve for the growth rate implied by the current stock price.

Instead of projecting forward (GIGO-prone), asks:
"What revenue/earnings growth rate does the market currently price in?"

If the implied growth is 5% and you think the company can grow 15%, that's a signal.
If the implied growth is 30% and you think 15% is realistic, that's also a signal.

Uses binary search since DCF value is monotonically increasing in growth rate.
"""

import json
import math
import sys
from typing import Dict, Optional


def _dcf_value(
    base_fcf_per_share: float,
    growth_rate: float,
    discount_rate: float,
    terminal_growth: float,
    projection_years: int = 10,
) -> float:
    """Calculate DCF fair value per share for a given growth rate.

    Args:
        base_fcf_per_share: Current trailing FCF per share.
        growth_rate: Annual growth rate (e.g., 0.15 for 15%).
        discount_rate: WACC / required return (e.g., 0.10 for 10%).
        terminal_growth: Long-term sustainable growth (e.g., 0.025 for 2.5%).
        projection_years: Explicit forecast period.

    Returns: Present value per share.
    """
    if discount_rate <= terminal_growth:
        return float("inf")

    pv_sum = 0.0
    fcf = base_fcf_per_share
    for t in range(1, projection_years + 1):
        fcf *= (1 + growth_rate)
        pv_sum += fcf / (1 + discount_rate) ** t

    # Terminal value (Gordon Growth Model)
    terminal_fcf = fcf * (1 + terminal_growth)
    terminal_value = terminal_fcf / (discount_rate - terminal_growth)
    pv_terminal = terminal_value / (1 + discount_rate) ** projection_years

    return pv_sum + pv_terminal


def solve_implied_growth(
    current_price: float,
    base_fcf_per_share: float,
    discount_rate: float = 0.10,
    terminal_growth: float = 0.025,
    projection_years: int = 10,
    tolerance: float = 0.001,
    max_iterations: int = 100,
) -> Dict:
    """Solve for the growth rate implied by the current stock price.

    Uses binary search on the growth rate that makes DCF value = current price.

    Args:
        current_price: Current stock price.
        base_fcf_per_share: Current trailing FCF per share.
        discount_rate: WACC / required return.
        terminal_growth: Long-term sustainable growth rate.
        projection_years: Explicit forecast period (default 10).
        tolerance: Convergence tolerance for price match.
        max_iterations: Maximum binary search iterations.

    Returns: Dict with implied_growth_rate and sensitivity analysis.
    """
    # Second line of defense for the dual-path extract_fcf null-guard.
    # Accepts None (upstream path selected no valid FCF) and 0/negative
    # (upstream produced an invalid number). Returns the same skipped
    # shape as the valuation prompt's first-line guard — one contract
    # regardless of which defense tripped. Reason is split so the
    # operator log tells you WHICH input was bad.
    # NaN bypasses a bare `<= 0` guard (NaN comparisons are all False) and
    # then poisons every bound check below the same way — the binary search
    # would collapse onto lo and emit a confident -20% growth from garbage
    # inputs. `not (x > 0)` is True for NaN, None-safe via the explicit
    # None checks, and rejects 0/negative in one expression.
    if current_price is None or not (current_price > 0) \
            or not math.isfinite(current_price):
        return {
            "implied_growth_rate_pct": None,
            "status": "skipped",
            "reason": "invalid_price_input",
            "source": "[Calc: skipped in reverse_dcf — non-positive or non-finite price]",
        }
    if base_fcf_per_share is None or not (base_fcf_per_share > 0) \
            or not math.isfinite(base_fcf_per_share):
        return {
            "implied_growth_rate_pct": None,
            "status": "skipped",
            "reason": "invalid_fcf_input",
            "source": "[Calc: skipped in reverse_dcf — null, non-positive or non-finite fcf]",
        }
    # discount_rate <= terminal_growth makes the Gordon terminal value
    # undefined — _dcf_value's float('inf') sentinel would otherwise flow
    # into the `current_price < val_lo` bound check (anything < inf) and
    # return implied_growth = -20% with a misleading "Price below minimum
    # DCF" note. The orchestrated path clamps WACC upstream; the documented
    # standalone CLI has no clamp, so fail closed here.
    if (not isinstance(discount_rate, (int, float))
            or not isinstance(terminal_growth, (int, float))
            or not math.isfinite(discount_rate)
            or not math.isfinite(terminal_growth)
            or discount_rate <= terminal_growth):
        return {
            "implied_growth_rate_pct": None,
            "status": "skipped",
            "reason": "invalid_rate_inputs",
            "source": ("[Calc: skipped in reverse_dcf — discount_rate must be "
                       "finite and > terminal_growth (Gordon terminal value "
                       "undefined otherwise)]"),
        }

    # Solver-control sanity (cold-round finding): max_iterations=0 would
    # emit the bracket MIDPOINT as a confident in-range answer without a
    # single iteration; projection_years<1 degenerates the DCF. Same
    # skipped-shape contract as the input guards above.
    if (isinstance(max_iterations, bool) or not isinstance(max_iterations, int)
            or max_iterations < 1
            or isinstance(projection_years, bool)
            or not isinstance(projection_years, int) or projection_years < 1
            or isinstance(tolerance, bool)
            or not isinstance(tolerance, (int, float))
            or not math.isfinite(tolerance) or tolerance <= 0):
        return {
            "implied_growth_rate_pct": None,
            "status": "skipped",
            "reason": "invalid_solver_controls",
            "source": ("[Calc: skipped in reverse_dcf — max_iterations and "
                       "projection_years must be integers >= 1, tolerance a "
                       "finite positive number]"),
        }

    # Binary search bounds: -20% to +50% growth
    GROWTH_LO, GROWTH_HI = -0.20, 0.50

    def _solve(dr):
        """Solve implied growth at discount rate `dr`.

        Returns (rate_decimal, bracket) where bracket disambiguates an
        endpoint value from a converged root (probe 1F): pre-fix an
        out-of-bracket price returned the SEARCH ENDPOINT (e.g. 50.0) as
        the numeric implied growth with only a prose note — downstream
        consumers copied the number as if it were a point estimate.
        bracket ∈ {"in_range", "below_lower_bound", "above_upper_bound"}.
        """
        val_lo = _dcf_value(base_fcf_per_share, GROWTH_LO, dr, terminal_growth, projection_years)
        val_hi = _dcf_value(base_fcf_per_share, GROWTH_HI, dr, terminal_growth, projection_years)
        if current_price < val_lo:
            return GROWTH_LO, "below_lower_bound"
        if current_price > val_hi:
            return GROWTH_HI, "above_upper_bound"
        lo, hi = GROWTH_LO, GROWTH_HI
        for _ in range(max_iterations):
            mid = (lo + hi) / 2
            val_mid = _dcf_value(base_fcf_per_share, mid, dr, terminal_growth, projection_years)
            if abs(val_mid - current_price) < tolerance:
                break
            if val_mid < current_price:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2, "in_range"

    implied_rate, bracket = _solve(discount_rate)

    # Sensitivity: what if the discount rate is ±1%? Computed for EVERY
    # outcome INCLUDING at-bound base results (third cold round: an
    # at-bound base previously returned without sensitivity, silently
    # dropping ±1% legs that were in-range and informative).
    sensitivity = {}
    sensitivity_brackets = {}
    for wacc_delta in [-0.01, 0.0, 0.01]:
        adj_dr = discount_rate + wacc_delta
        if adj_dr <= terminal_growth:
            continue
        s_rate, s_bracket = _solve(adj_dr)
        wacc_label = f"wacc_{adj_dr*100:.1f}pct"
        sensitivity[wacc_label] = round(s_rate * 100, 1)
        if s_bracket != "in_range":
            # Probe 1F: sensitivity endpoints previously converged to the
            # bound with NO out-of-range metadata at all.
            sensitivity_brackets[wacc_label] = s_bracket

    if bracket in ("below_lower_bound", "above_upper_bound"):
        if bracket == "below_lower_bound":
            bound_pct = round(GROWTH_LO * 100, 1)
            note = (f"Price below minimum DCF (growth < {GROWTH_LO*100:.0f}%) — "
                    "the numeric field is the search bound (a CEILING on "
                    "implied growth), not a point estimate")
        else:
            bound_pct = round(GROWTH_HI * 100, 1)
            note = (f"Price above maximum DCF (growth > {GROWTH_HI*100:.0f}%) — "
                    "the numeric field is the search bound (a FLOOR on "
                    "implied growth), not a point estimate")
        out = {
            "implied_growth_rate_pct": bound_pct,
            "bracket": bracket,
            "note": note,
            "discount_rate_used": discount_rate,
            "terminal_growth_used": terminal_growth,
            # Same input echo as the in-range branch (feedback 2026-12-10
            # NET: the agent had to infer the horizon to recompute the DCF
            # value at the bound).
            "projection_years": projection_years,
            "base_fcf_per_share": round(base_fcf_per_share, 6),
            "current_price": round(current_price, 2),
            "sensitivity": sensitivity,
        }
        if sensitivity_brackets:
            out["sensitivity_brackets"] = sensitivity_brackets
        return out

    out = {
        "implied_growth_rate_pct": round(implied_rate * 100, 1),
        "bracket": bracket,
        "discount_rate_used": discount_rate,
        "terminal_growth_used": terminal_growth,
        "projection_years": projection_years,
        # 6dp echo (second cold round): the SOLVE uses full precision; a 2dp
        # echo reported 0.0 for sub-cent FCF/share while solving on the real
        # value — the disclosure must match the input actually used.
        "base_fcf_per_share": round(base_fcf_per_share, 6),
        "current_price": round(current_price, 2),
        "sensitivity": sensitivity,
    }
    if sensitivity_brackets:
        out["sensitivity_brackets"] = sensitivity_brackets
    return out


def _main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Reverse DCF: solve for implied growth rate from current stock price."
    )
    parser.add_argument("--price", type=float, required=True,
                        help="Current stock price")
    parser.add_argument("--fcf-per-share", type=float, required=True,
                        help="Trailing FCF per share")
    parser.add_argument("--discount-rate", type=float, default=0.10,
                        help="WACC / discount rate (default: 0.10)")
    parser.add_argument("--terminal-growth", type=float, default=0.025,
                        help="Terminal growth rate (default: 0.025)")
    parser.add_argument("--output", default=None,
                        help="Output file path (default: stdout)")
    args = parser.parse_args()

    result = solve_implied_growth(
        current_price=args.price,
        base_fcf_per_share=args.fcf_per_share,
        discount_rate=args.discount_rate,
        terminal_growth=args.terminal_growth,
    )

    from scripts.cli_utils import write_output
    write_output(result, args.output)
    if args.output:
        rate = result.get("implied_growth_rate_pct")
        print(
            f"reverse_dcf: implied_growth={rate}% (price={args.price}, fcf={args.fcf_per_share}) → {args.output}",
            file=sys.stderr,
        )


if __name__ == "__main__":
    _main()
