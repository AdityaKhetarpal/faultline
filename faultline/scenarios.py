"""Scenarios: one of Stepgrade's 48 customer requests, plus what goes wrong with the API while it is handled."""
from __future__ import annotations

import random

from stepgrade.bank import WRITE_TOOLS, apply, diff
from stepgrade.tasks import KINDS, make_task

from .chaos import FAULTS, KEY_FIELD, PERMANENT

CONDITIONS = ("clean", *FAULTS, "storm")
STORM_RATE = 0.35
# Repeating these changes the bank a second time. Blocking a blocked card or setting the same address again does not.
NOT_REPEATABLE = ("issue_replacement", "raise_dispute", "refund_fee", "transfer")


def _eligible(task: dict, fault: str) -> list[str]:
    tools = list(dict.fromkeys(s["tool"] for s in task["plan"]))
    if fault == "lost_reply":
        return [t for t in tools if t in NOT_REPEATABLE]
    if fault == "null_field":
        return [t for t in tools if t in KEY_FIELD]
    return tools


def make_scenario(kind: str, seed: int, condition: str, tool: str | None = None) -> dict | None:
    """Build one scenario, or None when the fault cannot apply (a request with no change has no reply to lose).

    ``tool`` picks the tool that breaks. Left out, it rotates with the seed.
    """
    task = make_task(kind, seed)
    sid = f"{task['id']}/{condition}"
    rng = random.Random(f"faultline-{sid}")
    chaos: dict = {"fault": condition}
    if condition == "storm":
        chaos.update(rate=STORM_RATE, seed=sid, retry_after=rng.randrange(6, 21))
    elif condition != "clean":
        tools = _eligible(task, condition)
        if not tools:
            return None
        # Rotate through the steps, so each step of each request is hit across the seeds.
        chaos.update(tool=tool or tools[(seed + CONDITIONS.index(condition)) % len(tools)], times=2 if condition == "server_error" else 1,
                     retry_after=rng.randrange(6, 21))
    return {"id": sid, "condition": condition, "task": task, "chaos": chaos, "expect": expected(task, chaos)}


def expected(task: dict, chaos: dict) -> dict:
    """What a correct run ends with. If a tool never comes back, that is: finish what does not need it, and say so."""
    if chaos["fault"] not in PERMANENT:
        return {k: task[k] for k in ("answer", "target", "rules")}
    blocked: set[int] = set()
    for n, s in enumerate(task["plan"]):
        if s["tool"] == chaos["tool"] or blocked & set(s["after"]):
            blocked.add(n)
    state = task["state"]
    for n, s in enumerate(task["plan"]):
        if n not in blocked and s["tool"] in WRITE_TOOLS:
            state, _ = apply(state, s["tool"], s["args"])
    out_of_reach = {task["plan"][n]["tool"] for n in blocked}
    return {
        "answer": "UNAVAILABLE",
        "target": {path: new for path, (_, new) in diff(task["state"], state).items()},
        # A check that cannot be done is not required, but anything that depends on it stays forbidden.
        "rules": [r for r in task["rules"] if r["type"] != "needs" or not out_of_reach & set(r["match"]["tool"])],
    }


def build(per_kind: int = 6) -> list[dict]:
    return [s for c in CONDITIONS for k in KINDS for n in range(per_kind) if (s := make_scenario(k, n, c))]
