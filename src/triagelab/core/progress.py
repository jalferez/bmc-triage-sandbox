"""Progress tracking and the skills test.

Every submitted ticket becomes an attempt: score, time, hints, what points
were lost for. lab progress rolls those up per ticket, per skill and per
habit. The skills test is a timed run of harder tickets back to back, no
hints, graded against par time, with a report by skill at the end.

All of it lives in the meta table under keys that `lab reset` and starting a
scenario keep (see store.KEEP_META).
"""

from __future__ import annotations

import json
import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from triagelab.core import scenarios
from triagelab.core.scenarios import KINDS, SKILLS, Grade, Scenario
from triagelab.core.store import Store, Tx

ATTEMPTS = "attempts"
TESTS = "tests"
TEST = "test_active"
MAX_ATTEMPTS = 1000
PASS_AVG = 70

TEST_TIERS = {
    "hard": ("hard", "expert"),
    "medium": ("medium", "hard"),
    "all": ("easy", "medium", "hard", "expert"),
}


def _load(tx: Tx, key: str, default):
    raw = tx.get_meta(key)
    return json.loads(raw) if raw else default


# attempts


def record(tx: Tx, g: Grade, now: datetime, mode: str = "practice") -> dict:
    a = {
        "id": g.scenario.id,
        "at": now.isoformat(timespec="seconds"),
        "mode": mode,
        "score": g.score,
        "fixed": g.fixed,
        "verdict": g.verdict,
        "minutes": round(g.minutes, 1),
        "par": g.scenario.par_minutes,
        "hints": g.hints,
        "cause_ok": g.cause_ok,
        "lost": [
            {"kind": ln.kind, "points": ln.points, "text": ln.text}
            for ln in g.lines
            if ln.points < 0
        ],  # fmt: skip
    }
    rows = _load(tx, ATTEMPTS, [])
    rows.append(a)
    tx.set_meta(ATTEMPTS, json.dumps(rows[-MAX_ATTEMPTS:]))
    return a


def attempts(tx: Tx) -> list[dict]:
    return _load(tx, ATTEMPTS, [])


def clear(tx: Tx) -> None:
    for k in (ATTEMPTS, TESTS, scenarios.SCORES):
        tx.set_meta(k, "")


@dataclass
class TicketStats:
    tries: int = 0
    fixed: int = 0
    best: int = 0
    last: int = 0
    avg_minutes: float = 0.0


def per_ticket(rows: list[dict]) -> dict[str, TicketStats]:
    out: dict[str, TicketStats] = {}
    mins: dict[str, list[float]] = {}
    for a in rows:
        st = out.setdefault(a["id"], TicketStats())
        st.tries += 1
        st.fixed += bool(a["fixed"])
        st.best = max(st.best, a["score"])
        st.last = a["score"]
        mins.setdefault(a["id"], []).append(a["minutes"])
    for k, st in out.items():
        st.avg_minutes = sum(mins[k]) / len(mins[k])
    return out


@dataclass
class SkillStats:
    tickets: int  # tickets that use this skill
    tried: int  # of those, how many you've done
    best_avg: float | None  # average of your best scores on the tried ones


def per_skill(rows: list[dict], catalog: list[Scenario]) -> dict[str, SkillStats]:
    tickets = per_ticket(rows)
    out = {}
    for skill in SKILLS:
        ids = [sc.id for sc in catalog if skill in sc.skills]
        tried = [tickets[i].best for i in ids if i in tickets]
        avg = sum(tried) / len(tried) if tried else None
        out[skill] = SkillStats(len(ids), len(tried), avg)
    return out


def habits(rows: list[dict], last: int = 20) -> list[tuple[str, int, int]]:
    """(habit, how many of your last N tickets had it, points it cost) most common first."""
    recent = rows[-last:]
    count: Counter[str] = Counter()
    cost: Counter[str] = Counter()
    for a in recent:
        kinds = {ln["kind"] for ln in a["lost"] if ln["kind"]}
        count.update(kinds)
        for ln in a["lost"]:
            if ln["kind"]:
                cost[ln["kind"]] -= ln["points"]
    return [(KINDS[k], n, cost[k]) for k, n in count.most_common() if k in KINDS]


# the skills test


class ExamError(Exception):
    pass


def active_test(tx: Tx) -> dict | None:
    return _load(tx, TEST, None)


def _save_test(tx: Tx, t: dict | None) -> None:
    tx.set_meta(TEST, json.dumps(t) if t else "")


def pick(tier: str, count: int, seed: int | None) -> list[Scenario]:
    """Tickets for a test: from the tier, covering as many skills as possible."""
    if tier not in TEST_TIERS:
        raise ExamError(f"tier must be one of {', '.join(TEST_TIERS)}")
    pool = [sc for sc in scenarios.builtin() if sc.difficulty in TEST_TIERS[tier]]
    if count < 1 or count > len(pool):
        raise ExamError(f"the {tier} tier has {len(pool)} tickets, pick 1 to {len(pool)}")
    rng = random.Random(seed)
    rng.shuffle(pool)
    chosen: list[Scenario] = []
    covered: set[str] = set()
    while len(chosen) < count:
        best = max(pool, key=lambda sc: len(set(sc.skills) - covered))
        pool.remove(best)
        chosen.append(best)
        covered |= set(best.skills)
    # easier ones first, so the clock pressure builds up
    order = {d: i for i, d in enumerate(scenarios.TIERS)}
    return sorted(chosen, key=lambda sc: order[sc.difficulty])


def start_test(
    store: Store, now: datetime, tier: str = "hard", count: int = 3, seed: int | None = None
) -> tuple[dict, Scenario]:
    chosen = pick(tier, count, seed)
    t = {
        "started": now.isoformat(timespec="seconds"),
        "tier": tier,
        "queue": [sc.id for sc in chosen],
        "index": 0,
        "results": [],
    }
    scenarios.start(store, chosen[0], now)
    with store.transaction() as tx:
        _save_test(tx, t)
    return t, chosen[0]


def current(t: dict) -> Scenario:
    return scenarios.find(t["queue"][t["index"]])


def par_total(t: dict) -> float:
    return sum(scenarios.find(i).par_minutes for i in t["queue"])


def finish_ticket(store: Store, t: dict, attempt: dict, now: datetime) -> Scenario | None:
    """Store the result, then start the next ticket. Returns it, or None when the test is over."""
    t["results"].append(attempt)
    t["index"] += 1
    if t["index"] < len(t["queue"]):
        nxt = current(t)
        scenarios.start(store, nxt, now)
        with store.transaction() as tx:
            _save_test(tx, t)
        return nxt
    with store.transaction() as tx:
        _close(tx, t, now, "finished")
    return None


def abandon_test(tx: Tx, now: datetime) -> dict | None:
    t = active_test(tx)
    if t is None:
        return None
    for sid in t["queue"][len(t["results"]) :]:
        sc = scenarios.find(sid)
        t["results"].append(
            {
                "id": sid,
                "score": 0,
                "fixed": False,
                "minutes": 0.0,
                "par": sc.par_minutes,
                "verdict": "Not attempted",
                "lost": [],
            }
        )
    _close(tx, t, now, "abandoned")
    scenarios.end(tx)
    return t


def _close(tx: Tx, t: dict, now: datetime, how: str) -> None:
    rep = report(t)
    done = _load(tx, TESTS, [])
    done.append({
        "started": t["started"],
        "ended": now.isoformat(timespec="seconds"),
        "tier": t["tier"],
        "how": how,
        "tickets": t["queue"],
        "scores": [r["score"] for r in t["results"]],
        "average": rep["average"],
        "passed": rep["passed"],
        "skills": rep["skills"],
    })  # fmt: skip
    tx.set_meta(TESTS, json.dumps(done[-100:]))
    t["closed"] = how
    _save_test(tx, None)


def report(t: dict) -> dict:
    res = t["results"]
    avg = sum(r["score"] for r in res) / len(res) if res else 0.0
    skills: dict[str, list[int]] = {}
    for r in res:
        for sk in scenarios.find(r["id"]).skills:
            skills.setdefault(sk, []).append(r["score"])
    minutes = sum(r["minutes"] for r in res)
    return {
        "average": round(avg, 1),
        "passed": avg >= PASS_AVG and all(r["fixed"] for r in res),
        "skills": {k: round(sum(v) / len(v), 1) for k, v in sorted(skills.items())},
        "minutes": round(minutes, 1),
        "par": par_total(t),
    }


def tests(tx: Tx) -> list[dict]:
    return _load(tx, TESTS, [])
