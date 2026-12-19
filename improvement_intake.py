"""Connect reproducible local checks to the existing bounded Codex intake.

No jobs, permissions or storage are created here. A missing verifier is not a
repair. Only fixed, source-defined regression recipes can enter the queue.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json

SCHEDULED = "scheduled local check"


@dataclass(frozen=True)
class Recipe:
    name: str
    evidence_id: str
    failure: str
    success: str
    prompt: str
    paths: tuple
    probe: object


def nifty_review_regression(review=None):
    """Malformed scored quotes must not crash or inflate daily learning."""
    if review is None:
        from nifty_daily_learning import make_review as review
    from datetime import datetime
    from zoneinfo import ZoneInfo
    at = datetime(2026, 12, 14, 16, tzinfo=ZoneInfo("Asia/Kolkata"))
    date = "2026-12-14"
    rows = [(date, "scored", None, .5, 1), (date, "scored", .8, .2, 1)]
    try:
        result = review(rows, [(date, 2)], at)
        day, = result["sessions"]
        return (day["scored"] == 1 and day["missing"] == 1
                and day["directional"] == 1 and day["correct"] == 1)
    except (TypeError, ValueError, KeyError):
        return False


def btc_flat_regression():
    from btc_candle_intelligence import flat_candle_diagnostic
    return flat_candle_diagnostic() is None


RECIPES = (
    Recipe(
        "BTC flat-candle pattern detection",
        "btc:flat-candle-zero-range:v1",  # retain the existing deduplication key
        "The fixed synthetic BTC flat-candle fixture failed.",
        "The synthetic flat-candle probe completed.",
        "Reproduce the verified synthetic BTC candle failure. Correct only this "
        "edge case and add a focused regression. Independently run the unchanged "
        "flat-candle diagnostic. No live data, providers, credentials or deployment.",
        ("btc_candle_intelligence.py", "development/test_btc_candle_intelligence.py"),
        btc_flat_regression,
    ),
    Recipe(
        "NIFTY daily learning missing-quote handling",
        "nifty:daily-learning-invalid-scored-quote:v1",
        "The fixed NIFTY daily-learning fixture did not exclude an incomplete scored quote.",
        "The synthetic NIFTY review excludes incomplete quotes and retains valid scores.",
        "Reproduce the fixed local observation with "
        "improvement_intake.nifty_review_regression(). Correct only NIFTY daily "
        "learning's treatment of invalid scored quote rows; add focused tests. "
        "Do not change the independent verifier, trading rules, tests to force "
        "a pass, data sources, credentials, budgets or permissions. Return "
        "before/after test evidence. Never deploy or place orders.",
        ("nifty_daily_learning.py", "development/test_nifty_daily_learning.py"),
        nifty_review_regression,
    ),
)


def collect(check, recipes=RECIPES):
    """Use one source-defined check per recipe, not arbitrary AI instructions."""
    failures = []
    for recipe in recipes:
        try:
            result = recipe.probe()
        except Exception:
            check(recipe.name, None, "Regression verifier unavailable; repair not authorized.")
            continue
        if result is False:
            check(recipe.name, False, recipe.failure)
            failures.append(recipe)
        elif result is True:
            check(recipe.name, True, recipe.success)
        else:
            check(recipe.name, None, "Verifier returned no conclusive result.")
    return failures


def prior_scheduled_checks(conn, now=None):
    """Use the current quality ledger; accept a separate recent scheduler receipt."""
    now = now or datetime.now(timezone.utc)
    row = conn.execute(
        "SELECT created,checks FROM quality_runs WHERE trigger=? ORDER BY id DESC LIMIT 1",
        (SCHEDULED,),
    ).fetchone()
    if not row:
        return {}
    try:
        at = datetime.fromisoformat(row[0])
        age = (now - at).total_seconds()
        if not 45 <= age <= 3600:
            return {}
        checks = json.loads(row[1])
        if not isinstance(checks, list):
            return {}
        return {c["name"]: c for c in checks if isinstance(c, dict) and isinstance(c.get("name"), str)}
    except (ValueError, TypeError, KeyError):
        return {}


def enqueue_confirmed(failures, previous, codex, *, enabled, paused):
    """Reuse the existing durable queue; one new investigation per cycle.

    The caller must first persist the current observation. A missed or repeated
    enqueue is safe because CodexMissions.observe_improvement is idempotent.
    """
    if not enabled or paused():
        return None
    for recipe in failures:
        old = previous.get(recipe.name, {})
        if old.get("state") != "fail" or old.get("evidence") != recipe.failure:
            continue
        # Skip already recorded investigations so a persistent failure in one
        # module cannot starve another. The existing unique key still protects
        # against duplicate records if a concurrent submit wins the race.
        with closing(codex.db()) as conn:
            known = conn.execute("SELECT 1 FROM observed_improvements WHERE evidence_id=?",
                                 (recipe.evidence_id,)).fetchone()
        if known:
            continue
        if paused():
            return None
        return codex.observe_improvement(recipe.evidence_id, recipe.prompt, recipe.paths)
    return None
