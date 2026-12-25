"""May a run continue after `scripts.fetch` exited 1?

Only when the company has no annual filing on file. That makes the top level
INCOMPLETE on every run (a recent listing: SPCX), so a plain "stop" would make
the ticker unanalysable. Everything else that exits 1 is a real fault.

Judge the MERGED 00_validation.json: phase 2 alone holds SKIPPED stubs where
phase 1 recorded real losses.
"""

from __future__ import annotations

# `scripts.fetch` exits 0 on PARTIAL and WARNING, so neither is the reason for
# an exit 1. `earnings` is PARTIAL in 41 of 42 stored runs.
BLOCKING = {"FAILED", "INCOMPLETE", "CIRCUIT_BREAKER"}
KNOWN_STATUSES = BLOCKING | {"PASSED", "PARTIAL", "WARNING", "SKIPPED"}
CRITICAL = ("price", "metrics", "financials", "filing")
# Two absences that are facts of the company. The segment tables are not
# always in the 10-K (TSEM, COHR), so one does not follow from the other.
_MAY_BE_ABSENT = {"filing", "segmented_revenues"}


def _named(records) -> str:
    codes = [rec.get("error_code") for _name, rec in records]
    return "; ".join(f"{name}: {rec['status']} ({code})"
                     for (name, rec), code in zip(records, codes)) + (
        ". Check that provider's key in .env, and its plan" if "unauthorized" in codes else "")


def _status(rec) -> str | None:
    status = rec.get("status") if isinstance(rec, dict) else None
    return status if isinstance(status, str) else None


def fault(doc) -> str | None:
    """Why this validation record stops the run, or None when it need not."""
    doc = doc if isinstance(doc, dict) else {}
    status, cats = doc.get("status"), doc.get("categories")
    cats = cats if isinstance(cats, dict) else {}
    # An absent or unreadable critical record also derives INCOMPLETE. Unknown
    # is not "no annual filing".
    unreadable = [name for name in dict.fromkeys((*CRITICAL, *cats))
                  if _status(cats.get(name)) is None
                  or name in CRITICAL and _status(cats[name]) not in KNOWN_STATUSES]
    blocking = [(name, rec) for name, rec in cats.items() if _status(rec) in BLOCKING and not (
        status == "INCOMPLETE" and name in _MAY_BE_ABSENT
        and rec.get("error_code") == "not_found")]
    named = []
    if unreadable:
        named.append(f"{', '.join(unreadable)}: no readable record in 00_validation.json")
    if blocking:
        named.append(_named(blocking))
    if status != "INCOMPLETE":
        # FAILED: a critical category failed. CIRCUIT_BREAKER: stale prices.
        # A map that holds no record at all has no category to name.
        if not any(isinstance(rec, dict) for rec in cats.values()):
            named = []
        return f"the validation status is {status!r}" + (f": {'; '.join(named)}" if named else "")
    if not named and cats["filing"]["status"] != "INCOMPLETE":
        return "INCOMPLETE, but not because of the annual filing"
    return "; ".join(named) or None
