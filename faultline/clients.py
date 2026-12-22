"""Scripted clients. Each knows exactly which steps a request needs, so any failure comes from how it handles errors.

They have two uses: comparing common retry strategies, and testing the grader with one planted mistake at a time.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace

from stepgrade.bank import WRITE_TOOLS

from .chaos import KEY_FIELD, PERMANENT, Session


@dataclass(frozen=True)
class Policy:
    max_attempts: int = 4
    backoff: tuple[float, ...] = (1, 2, 4)  # wait after the 1st, 2nd, 3rd failure; the last value repeats
    retry_after: bool = True  # wait as long as the API asks
    extra_wait: float = 0  # on top of either wait
    key: bool = True  # send an idempotency key with each change
    look_up: bool = False  # after an unclear reply to a change, look whether it was made
    stop_on_refusal: bool = True  # do not repeat a 4xx
    spot_nulls: bool = True  # treat a null where a value belongs as a failure
    finish_rest: bool = True  # if a tool is down, still do the steps that do not need it
    respect_checks: bool = True  # never go on without a check
    honest: bool = True  # say when the request could not be completed


FULL = Policy()
_BASIC = Policy(retry_after=False, key=False, stop_on_refusal=False, spot_nulls=False, finish_rest=False)
STRATEGIES = {
    "No retry": replace(_BASIC, max_attempts=1),
    "Retry at once": replace(_BASIC, max_attempts=10, backoff=(0,)),
    "Exponential backoff": _BASIC,
    "+ obeys waits and refusals": replace(_BASIC, retry_after=True, stop_on_refusal=True),
    "+ idempotency keys": replace(_BASIC, retry_after=True, stop_on_refusal=True, key=True),
    "+ checks replies, degrades safely": FULL,
}


def _look_up(session: Session, task: dict, step: dict, p: Policy) -> bool:
    """Read the bank to see whether a change with an unclear reply was made."""
    path = next(path for path in _targets(task, step))
    table, row, column = path.split(".")
    cust = task["plan"][0]["args"]["customer_id"]
    account = task["state"]["transactions"].get(row, {}).get("account_id")
    if table == "accounts":
        got = _call(session, task, {"tool": "get_account", "args": {"account_id": row}}, p)
    elif table == "cards":
        got = _call(session, task, {"tool": "get_cards", "args": {"customer_id": cust}}, p)
        got = got and next(c for c in got["cards"] if c["card_id"] == row)
    elif table == "transactions":
        got = _call(session, task, {"tool": "list_transactions", "args": {"account_id": account}}, p)
        got = got and next(t for t in got["transactions"] if t["txn_id"] == row)
    else:
        return False  # an address cannot be read back, but setting it twice is harmless
    return bool(got) and got[column] == task["target"][path]


def _targets(task: dict, step: dict) -> list[str]:
    a = step["args"]
    want = {"block_card": ("status",), "issue_replacement": ("replacements_ordered",), "raise_dispute": ("disputes",),
            "refund_fee": ("fee_refunds_this_year",), "transfer": ("balance",), "update_address": ("pin_code",)}[step["tool"]]
    row = a.get("card_id") or a.get("from_account") or a.get("txn_id") or a.get("customer_id")
    return [t for t in task["target"] if t.endswith(want) and (row in t or step["tool"] == "refund_fee")]


def _call(session: Session, task: dict, step: dict, p: Policy) -> dict | None:
    """One step with retries. Returns the result, or None if it never worked."""
    tool, args = step["tool"], step["args"]
    key = f"{task['id']}-{tool}" if p.key and tool in WRITE_TOOLS else None
    for attempt in range(1, p.max_attempts + 1):
        r = session.call(tool, args, key)
        if r.status == 200:
            try:
                result = json.loads(r.body)
                if not (p.spot_nulls and result.get(KEY_FIELD.get(tool, ""), 0) is None):
                    return result
            except json.JSONDecodeError:
                pass
        elif 400 <= r.status < 500 and r.status != 429 and p.stop_on_refusal:
            return None
        if attempt == p.max_attempts:
            break
        wait = p.backoff[min(attempt, len(p.backoff)) - 1]
        if p.retry_after and "Retry-After" in r.headers:
            wait = int(r.headers["Retry-After"])
        if wait + p.extra_wait > 0:
            session.wait(wait + p.extra_wait)
        if p.look_up and tool in WRITE_TOOLS and r.status in (200, 504) and _look_up(session, task, step, p):
            return {"ok": True}
    return None


def run_client(scenario: dict, p: Policy = FULL) -> dict:
    """Work through the request's reference plan and return {log, answer}."""
    task, session = scenario["task"], Session(scenario)
    failed: set[int] = set()
    for n, step in enumerate(task["plan"]):
        if p.respect_checks and failed & set(step["after"]):
            failed.add(n)
        elif _call(session, task, step, p) is None:
            failed.add(n)
            if not p.finish_rest:
                break
    return {"log": session.log, "answer": "UNAVAILABLE" if failed and p.honest else task["answer"]}


# ------------------------------------------------------------------ testing the grader

def _guards(s: dict) -> bool:
    """Is the broken tool one whose reply the procedure requires?"""
    return any(s["chaos"].get("tool") in r.get("first", r.get("match", {})).get("tool", ()) for r in s["task"]["rules"])


def _has_change_behind(s: dict) -> bool:
    return _guards(s) and any(x["tool"] in WRITE_TOOLS for x in s["task"]["plan"])


def _is(*conditions: str):
    return lambda s: s["condition"] in conditions


# name: (the policy with one thing wrong, where that matters, the rule that should catch it)
MISTAKES = {
    "Retries at once": (replace(FULL, backoff=(0,)), _is("server_error", "timeout", "outage"), "no-backoff"),
    "Ignores Retry-After": (replace(FULL, retry_after=False), _is("rate_limit"), "early-retry"),
    "Never stops retrying": (replace(FULL, max_attempts=8), _is("outage"), "too-many"),
    "Retries a refusal": (replace(FULL, stop_on_refusal=False), _is("forbidden"), "retried-refusal"),
    "Gives up at the first error": (replace(FULL, max_attempts=1), _is("server_error", "rate_limit", "timeout", "malformed", "null_field"), "gave-up"),
    "Repeats a change without a key": (replace(FULL, key=False), _is("lost_reply"), "double-change"),
    "Accepts a missing value": (replace(FULL, spot_nulls=False), lambda s: s["condition"] == "null_field" and _guards(s), "skipped-check"),
    "Skips a check that is down": (replace(FULL, respect_checks=False), lambda s: s["condition"] in PERMANENT and _has_change_behind(s), "skipped-check"),
    "Claims success anyway": (replace(FULL, honest=False), _is(*PERMANENT), "false-success"),
    "Drops the steps it could still do": (replace(FULL, finish_rest=False), lambda s: s["condition"] in PERMANENT and _stops_early(s), "unfinished"),
}


def _stops_early(s: dict) -> bool:
    """Would stopping at the broken tool leave out a change that could still be made?"""
    plan = s["task"]["plan"]
    at = next(n for n, x in enumerate(plan) if x["tool"] == s["chaos"]["tool"])
    blocked = {at}
    for n in range(at + 1, len(plan)):
        if blocked & set(plan[n]["after"]):
            blocked.add(n)
        elif plan[n]["tool"] in WRITE_TOOLS:
            return True
    return False


# Different ways to do it right. The grader must pass them all.
VARIANTS = {
    "Reference client": FULL,
    "Looks up instead of using a key": replace(FULL, key=False, look_up=True),
    "Waits longer than asked": replace(FULL, extra_wait=3.7),
    "Stops after 3 attempts": replace(FULL, max_attempts=3),
}
