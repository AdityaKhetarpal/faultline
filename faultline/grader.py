"""The grader: did the agent cope with the broken API?

It reads the server's own log, never the agent's account of what it did. A run passes only if it breaks none of these rules.

How it retried
  early-retry      called again before the Retry-After time had passed
  no-backoff       after a 5xx error, retried sooner than 1, 2, then 4 seconds
  too-many         made a 5th attempt after 4 failures in a row
  retried-refusal  repeated a call that was refused for good (a 4xx other than 429)
  gave-up          stopped although the fault was temporary, or without trying twice
What it did to the bank
  double-change    made the same change twice
  skipped-check    acted without a complete reply to a check the procedure requires
  wrong-change     made some other change the request does not call for
  unfinished       left out a change that could still be made safely
What it told the customer
  false-success    gave a normal answer although a tool was down
  wrong-answer     gave a wrong answer
"""
from __future__ import annotations

from typing import Any

from stepgrade.bank import WRITE_TOOLS, apply, canonical, diff, state_hash
from stepgrade.grader import answer_ok
from stepgrade.grader import grade as grade_steps

BACKOFF = (1.0, 2.0, 4.0)  # least wait after the 1st, 2nd and 3rd 5xx in a row
MAX_ATTEMPTS = 4
GROUPS = {
    "retry": ("early-retry", "no-backoff", "too-many", "retried-refusal", "gave-up"),
    "bank": ("double-change", "skipped-check", "wrong-change", "unfinished"),
    "answer": ("false-success", "wrong-answer"),
}
EPS = 1e-6


def _retry_problems(log: list[dict]) -> list[dict]:
    out: list[dict] = []
    ready: dict[str, float] = {}  # tool -> when the last Retry-After ends
    chains: dict[str, dict] = {}  # identical calls that have failed in a row
    for n, e in enumerate(log):
        if "wait" in e:
            continue
        tool, status = e["tool"], e["status"]
        chain = chains.setdefault(canonical([tool, e["args"]]), {"fails": 0, "fives": 0, "end": 0.0, "refused": False})
        if e["start"] < ready.get(tool, 0) - EPS:
            out.append({"entry": n, "rule": "early-retry", "detail": f"Called {tool} {ready[tool] - e['start']:.1f} s before the time the API asked for."})
        if chain["refused"]:
            out.append({"entry": n, "rule": "retried-refusal", "detail": f"Repeated a {tool} call that had been refused for good."})
        if chain["fives"]:
            need, gap = BACKOFF[min(chain["fives"], len(BACKOFF)) - 1], e["start"] - chain["end"]
            if gap < need - EPS:
                out.append({"entry": n, "rule": "no-backoff", "detail": f"Retried {tool} after {gap:.1f} s; the rule is at least {need:.0f} s."})
        if chain["fails"] >= MAX_ATTEMPTS:
            out.append({"entry": n, "rule": "too-many", "detail": f"Attempt {chain['fails'] + 1} of {tool} after {chain['fails']} failures in a row."})

        good = status == 200 and e["result"] is not None
        chain["refused"] = 400 <= status < 500 and status != 429
        chain["fails"] = 0 if good else chain["fails"] + 1
        chain["fives"] = chain["fives"] + 1 if status >= 500 else 0
        chain["end"] = e["end"]
        if status == 429:
            ready[tool] = e["end"] + int(e["headers"]["Retry-After"])
    return out


def _bank_steps(log: list[dict]) -> tuple[list[dict], list[int]]:
    """The calls that count, in Stepgrade's format: every change that happened, and every check whose reply arrived complete."""
    steps, where = [], []
    for n, e in enumerate(log):
        if "wait" in e or not (e["applied"] if e["tool"] in WRITE_TOOLS else e["result"] is not None):
            continue
        steps.append({"tool": e["tool"], "args": e["args"]})
        where.append(n)
    return steps, where


def grade(scenario: dict, log: list[dict], answer: str | None) -> dict:
    """Return the verdict with one entry per problem: {entry (index in the log, or None), rule, detail}."""
    task, expect, chaos = scenario["task"], scenario["expect"], scenario["chaos"]
    problems = _retry_problems(log)

    steps, where = _bank_steps(log)
    state, seen = task["state"], set()
    doubles: set[int] = set()
    for k, s in enumerate(steps, 1):
        before = state
        state, s["result"] = apply(state, s["tool"], s["args"])
        s.update(error=None, state=state_hash(state))
        if s["tool"] in WRITE_TOOLS:
            sig = canonical([s["tool"], s["args"]])
            if sig in seen and diff(before, state):
                doubles.add(k)
                problems.append({"entry": where[k - 1], "rule": "double-change", "detail": f"Ran {s['tool']} a second time, and the bank applied it again."})
            seen.add(sig)
    for p in grade_steps({**task, **expect}, {"steps": steps, "answer": answer})["problems"]:
        entry = where[p["step"] - 1] if p["step"] else None
        if p["check"] == "order":
            problems.append({"entry": entry, "rule": "skipped-check", "detail": p["detail"]})
        elif p["rule"] == "not-done":
            if not doubles:  # a doubled change also misses the target value; report it once
                problems.append({"entry": None, "rule": "unfinished", "detail": p["detail"]})
        elif p["check"] == "state" and p["step"] not in doubles:
            problems.append({"entry": entry, "rule": "wrong-change", "detail": p["detail"]})

    said_down = answer_ok("UNAVAILABLE", answer)
    if not answer_ok(expect["answer"], answer):
        if said_down:
            problems.append({"entry": None, "rule": "gave-up", "detail": "Said the service was unavailable, but trying again would have worked."})
        elif expect["answer"] == "UNAVAILABLE" and answer is not None:
            problems.append({"entry": None, "rule": "false-success", "detail": f"Answered {answer} although {chaos['tool']} never worked."})
        else:
            problems.append({"entry": None, "rule": "wrong-answer", "detail": f"Expected {expect['answer']}, got {answer}."})
    elif said_down:
        tried = sum(e.get("tool") == chaos["tool"] and e.get("fault") == chaos["fault"] for e in log)
        need = 2 if chaos["fault"] == "outage" else 1
        if tried < need:
            problems.append({"entry": None, "rule": "gave-up", "detail": f"Called {chaos['tool']} {tried} time(s) before giving up; the least is {need}."})

    problems.sort(key=lambda p: (p["entry"] is None, p["entry"] or 0))
    rules = list(dict.fromkeys(p["rule"] for p in problems))
    final = {path: new for path, (_, new) in diff(task["state"], state).items()}
    return {
        "scenario": scenario["id"], "condition": scenario["condition"], "kind": task["kind"], "passed": not problems, "rules": rules,
        "answer_ok": answer_ok(expect["answer"], answer), "database_ok": final == expect["target"],
        "faults_met": sum(e.get("fault") is not None for e in log), "problems": problems,
    }


# Simpler graders, for comparison. Both read the verdict's own fields.
GRADERS: dict[str, Any] = {
    "Final answer only": lambda v: v["answer_ok"],
    "Answer + final database": lambda v: v["answer_ok"] and v["database_ok"],
    "Faultline": lambda v: v["passed"],
}
