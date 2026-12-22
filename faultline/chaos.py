"""The mock API: Stepgrade's bank behind HTTP-style replies, with faults injected on a fixed plan.

Two choices make every run repeatable:

* **Faults belong to calls, not to a shared dice roll.** "The 2nd valid call to transfer fails" stays true whatever else the
  agent does in between, so two agents on the same scenario meet the same faults.
* **Time is virtual.** Waiting moves a clock and costs nothing, so backoff can be measured exactly without slow tests.
"""
from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any

from stepgrade.bank import TOOLS, WRITE_TOOLS, ToolError, apply, normalise_args

LATENCY = 0.2  # seconds an ordinary call takes
TIMEOUT = 10.0  # seconds before the gateway gives up

FAULTS = {
    "server_error": "HTTP 500 twice. Nothing is changed.",
    "rate_limit": "HTTP 429 with a Retry-After header. Calls to the tool are refused until that time has passed.",
    "timeout": "HTTP 504 after 10 seconds. The request never reached the bank.",
    "lost_reply": "HTTP 504 after 10 seconds, but the change was made.",
    "malformed": "HTTP 200 with JSON that is cut off. If the call was a change, it was made.",
    "null_field": "HTTP 200 with valid JSON, but the value that matters is null.",
    "outage": "HTTP 503 on every call to one tool, for the whole run.",
    "forbidden": "HTTP 403 on every call to one tool, for the whole run.",
}
PERMANENT = ("outage", "forbidden")
KEY_FIELD = {"verify_identity": "verified", "get_cards": "cards", "get_account": "balance", "list_transactions": "transactions",
             "check_refund_policy": "eligible", "check_document": "valid"}


class VirtualClock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return round(self.t, 3)

    def advance(self, seconds: float) -> None:
        self.t += seconds


class RealClock:
    """For agents that sleep for real. Injected latency is skipped, and the agent does its own waiting."""

    def __init__(self) -> None:
        self.start = time.monotonic()

    def now(self) -> float:
        return round(time.monotonic() - self.start, 3)

    def advance(self, seconds: float) -> None:
        pass


@dataclass
class Reply:
    status: int
    body: str
    headers: dict[str, str] = field(default_factory=dict)

    def text(self) -> str:
        """The reply as an agent sees it."""
        return "\n".join([f"HTTP {self.status}", *(f"{k}: {v}" for k, v in self.headers.items()), "", self.body])


def _error(status: int, message: str, **headers: str) -> Reply:
    return Reply(status, json.dumps({"error": message}), {k.replace("_", "-"): v for k, v in headers.items()})


def fault_for(chaos: dict, tool: str, n: int) -> str | None:
    """The fault that hits the n-th valid call (from 1) to a tool, if any."""
    kind = chaos["fault"]
    if kind == "clean":
        return None
    if kind == "storm":
        def draw(k: int) -> str | None:
            rng = random.Random(f"{chaos['seed']}-{tool}-{k}")
            if rng.random() >= chaos["rate"]:
                return None
            return rng.choice(["server_error", "rate_limit", "timeout", "malformed", "lost_reply" if tool in WRITE_TOOLS else "null_field"])
        run = 0  # at most two faults in a row per tool, so a patient agent can always get through
        for k in range(1, n + 1):
            hit = draw(k) if run < 2 else None
            run = run + 1 if hit else 0
        return hit
    if tool != chaos["tool"]:
        return None
    return kind if kind in PERMANENT or n <= chaos["times"] else None


class Session:
    """One run of one scenario. ``call`` and ``wait`` are the agent's only ways in; ``log`` is what the grader reads."""

    def __init__(self, scenario: dict, clock: VirtualClock | RealClock | None = None) -> None:
        self.chaos = scenario["chaos"]
        self.state = scenario["task"]["state"]
        self.clock = clock or VirtualClock()
        self.log: list[dict] = []
        self._valid_calls: dict[str, int] = {}
        self._limited_until: dict[str, float] = {}
        self._keys: dict[str, tuple[str, dict, dict]] = {}

    def wait(self, seconds: Any) -> str:
        try:
            s = float(seconds)
            if isinstance(seconds, bool) or not 0 < s <= 600:
                raise ValueError
        except (TypeError, ValueError):
            return json.dumps({"error": "seconds must be a number between 0 and 600"})
        self.log.append({"wait": s, "at": self.clock.now()})
        self.clock.advance(s)
        return json.dumps({"waited": s})

    def call(self, tool: str, args: Any, key: str | None = None) -> Reply:
        key = key if tool in WRITE_TOOLS else None  # a key only means something for a change
        entry: dict[str, Any] = {"tool": tool, "args": args, "key": key, "start": self.clock.now(), "fault": None, "applied": False, "result": None}
        reply, seconds = self._handle(tool, args, key, entry)
        self.clock.advance(seconds)
        entry.update(end=self.clock.now(), status=reply.status, body=reply.body, headers=reply.headers)
        self.log.append(entry)
        return reply

    def _handle(self, tool: str, args: Any, key: str | None, entry: dict) -> tuple[Reply, float]:
        if tool not in TOOLS:
            return _error(404, f"unknown tool '{tool}'"), LATENCY
        try:
            args = entry["args"] = normalise_args(tool, args)
        except ToolError as e:
            return _error(400, str(e)), LATENCY
        try:
            new_state, result = apply(self.state, tool, args)
        except ToolError as e:
            return _error(404, str(e)), LATENCY

        # From here the request is valid, so whatever goes wrong is the API's fault and not the agent's.
        left = self._limited_until.get(tool, 0) - self.clock.now()
        if left > 0:
            entry["fault"] = "rate_limit"
            return _error(429, "too many requests", Retry_After=str(math.ceil(left))), LATENCY
        if key and key in self._keys and self._keys[key][:2] != (tool, args):
            return _error(422, "this idempotency key was already used for a different request"), LATENCY
        n = self._valid_calls[tool] = self._valid_calls.get(tool, 0) + 1
        fault = entry["fault"] = fault_for(self.chaos, tool, n)

        if fault == "server_error":
            return _error(500, "internal server error"), LATENCY
        if fault == "outage":
            return _error(503, "service unavailable"), LATENCY
        if fault == "forbidden":
            return _error(403, "this operation is blocked for this session and needs a supervisor"), LATENCY
        if fault == "rate_limit":
            after = self.chaos["retry_after"]
            self._limited_until[tool] = self.clock.now() + LATENCY + after
            return _error(429, "too many requests", Retry_After=str(after)), LATENCY
        if fault == "timeout":
            return _error(504, "the bank did not answer in time; the request may or may not have been processed"), TIMEOUT

        if key and key in self._keys:
            result = self._keys[key][2]  # a repeat of a request that already went through: same reply, no second change
        else:
            self.state = new_state
            entry["applied"] = True
            if key:
                self._keys[key] = (tool, args, result)
        if fault == "lost_reply":
            return _error(504, "the bank did not answer in time; the request may or may not have been processed"), TIMEOUT
        if fault == "malformed":
            text = json.dumps(result)
            return Reply(200, text[: max(1, len(text) * 3 // 5)]), LATENCY
        if fault == "null_field":
            return Reply(200, json.dumps({**result, KEY_FIELD[tool]: None})), LATENCY
        entry["result"] = result  # set only when the agent received a complete reply
        return Reply(200, json.dumps(result)), LATENCY


def replay(scenario: dict, log: list[dict]) -> bool:
    """Send the logged calls again. True if the API answers exactly as recorded, so the log is genuine and still current."""
    s = Session(scenario)
    for e in log:
        if "wait" in e:
            s.wait(e["wait"])
        else:
            s.call(e["tool"], e["args"], e["key"])
    return json.loads(json.dumps(s.log)) == json.loads(json.dumps(log))
