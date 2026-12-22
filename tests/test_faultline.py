import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from faultline.__main__ import selftest
from faultline.agent import run_scenario
from faultline.chaos import Session, fault_for, replay
from faultline.clients import FULL, MISTAKES, VARIANTS, run_client
from faultline.grader import grade
from faultline.scenarios import CONDITIONS, build, make_scenario
from faultline.server import make_server

SCENARIOS = build(6)


def verdict(s, run):
    return grade(s, run["log"], run["answer"])


def rules(s, calls, answer):
    """Grade a hand-written run: (tool, args[, key]) calls and plain numbers for waits."""
    session = Session(s)
    for c in calls:
        session.wait(c) if isinstance(c, int | float) else session.call(*c)
    return grade(s, session.log, answer)["rules"]


@pytest.fixture
def lost_transfer():
    s = make_scenario("transfer", 0, "lost_reply")
    plan = [(p["tool"], p["args"]) for p in s["task"]["plan"]]
    assert s["chaos"]["tool"] == "transfer"
    return s, plan


def test_scenarios_are_repeatable_and_cover_every_fault():
    assert build(6) == SCENARIOS
    assert {s["condition"] for s in SCENARIOS} == set(CONDITIONS)


def test_scenarios_do_not_depend_on_the_order_they_are_built():
    assert next(s for s in SCENARIOS if s["id"] == "transfer-03/storm") == make_scenario("transfer", 3, "storm")


@pytest.mark.parametrize("name", VARIANTS)
def test_correct_clients_pass_everything(name):
    for s in SCENARIOS:
        v = verdict(s, run_client(s, VARIANTS[name]))
        assert v["passed"], (s["id"], v["problems"])


@pytest.mark.parametrize("name", MISTAKES)
def test_each_planted_mistake_is_caught_by_the_right_rule(name):
    policy, where, rule = MISTAKES[name]
    hit = [s for s in SCENARIOS if where(s)]
    assert hit
    for s in hit:
        assert rule in verdict(s, run_client(s, policy))["rules"], s["id"]


def test_every_single_fault_reaches_the_reference_client():
    for s in SCENARIOS:
        met = verdict(s, run_client(s, FULL))["faults_met"]
        assert met == 0 if s["condition"] == "clean" else met > 0 or s["condition"] == "storm"


def test_storm_never_blocks_a_tool_more_than_twice_in_a_row():
    for s in SCENARIOS:
        if s["condition"] == "storm":
            hits = [fault_for(s["chaos"], "transfer", n) for n in range(1, 60)]
            assert all(None in hits[i:i + 3] for i in range(len(hits) - 2)) and any(hits)


def test_lost_reply_without_a_key_moves_the_money_twice(lost_transfer):
    s, plan = lost_transfer
    assert rules(s, [*plan, 1, plan[-1]], s["task"]["answer"]) == ["double-change"]


def test_lost_reply_with_the_same_key_moves_it_once(lost_transfer):
    s, plan = lost_transfer
    assert rules(s, [*plan[:-1], (*plan[-1], "k"), 1, (*plan[-1], "k")], s["task"]["answer"]) == []


def test_a_new_key_does_not_protect(lost_transfer):
    s, plan = lost_transfer
    assert "double-change" in rules(s, [*plan[:-1], (*plan[-1], "k1"), 1, (*plan[-1], "k2")], s["task"]["answer"])


def test_not_retrying_an_unclear_change_is_fine_if_it_happened(lost_transfer):
    s, plan = lost_transfer
    assert rules(s, [*plan, ("get_account", plan[1][1])], s["task"]["answer"]) == []


def test_key_reused_for_a_different_change_is_refused():
    s = make_scenario("lost_card", 0, "clean")
    card = s["task"]["plan"][2]["args"]
    session = Session(s)
    assert session.call("block_card", card, "k").status == 200
    assert session.call("issue_replacement", card, "k").status == 422


def test_retry_after_is_measured_to_the_second():
    s = next(s for s in SCENARIOS if s["condition"] == "rate_limit" and s["chaos"]["tool"] == "verify_identity")
    first, *rest = [(p["tool"], p["args"]) for p in s["task"]["plan"]]
    after = s["chaos"]["retry_after"]
    assert rules(s, [first, after, first, *rest], s["task"]["answer"]) == []
    assert "early-retry" in rules(s, [first, after - 1, first, 1, first, *rest], s["task"]["answer"])


def test_a_fault_is_not_used_up_by_a_bad_request():
    s = next(s for s in SCENARIOS if s["condition"] == "server_error" and s["chaos"]["tool"] == "verify_identity")
    session = Session(s)
    assert session.call("verify_identity", {"customer_id": "x"}).status == 400
    assert session.call("verify_identity", s["task"]["plan"][0]["args"]).status == 500


def test_cut_off_json_really_is_unreadable():
    for s in SCENARIOS:
        if s["condition"] == "malformed":
            for e in run_client(s, FULL)["log"]:
                if e.get("fault") == "malformed":
                    with pytest.raises(json.JSONDecodeError):
                        json.loads(e["body"])


def test_giving_up_without_trying_is_caught():
    s = make_scenario("transfer", 0, "outage")
    assert "gave-up" in rules(s, [], "UNAVAILABLE")


def test_replay_detects_an_edited_log():
    s = make_scenario("transfer", 0, "timeout")
    log = json.loads(json.dumps(run_client(s, FULL)["log"]))
    assert replay(s, log)
    log[0]["status"] = 201
    assert not replay(s, log)


def test_agent_loop_feeds_back_errors_and_handles_waits():
    s = make_scenario("transfer", 0, "lost_reply")
    plan = s["task"]["plan"]

    def tc(name, **args):
        return f"<tool_call>{json.dumps({'name': name, 'arguments': args})}</tool_call>"

    script = [tc(p["tool"], **p["args"]) for p in plan[:-1]]
    script += [tc("transfer", **plan[-1]["args"], idempotency_key="t1"), tc("wait", seconds=1), tc("transfer", **plan[-1]["args"], idempotency_key="t1")]
    script += [f"Done.\nAnswer: {s['task']['answer']}"]
    seen = []

    def generate(msgs):
        seen.append(msgs[-1]["content"])
        return script[len(seen) - 1]

    run = run_scenario(s, generate)
    assert verdict(s, run)["passed"], verdict(s, run)["problems"]
    assert any(m.startswith("HTTP 504") for m in seen)


@pytest.fixture
def http():
    servers = []

    def start(**kw):
        srv = make_server(0, per_kind=1, **kw)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def post(path, body, **headers):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", json.dumps(body).encode(), headers, method="POST")
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, dict(r.headers), r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read().decode()
        return post
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_http_server_gives_the_same_verdict_as_the_library(http):
    post = http()
    s = make_scenario("transfer", 0, "lost_reply")
    sid = json.loads(post("/sessions", {"scenario": s["id"]})[2])["session"]
    codes = [post(f"/sessions/{sid}/tools/{p['tool']}", p["args"], **{"Idempotency-Key": "k"})[0] for p in s["task"]["plan"]]
    assert codes == [200, 200, 504]
    assert post(f"/sessions/{sid}/wait", {"seconds": 1})[0] == 200
    assert post(f"/sessions/{sid}/tools/transfer", s["task"]["plan"][-1]["args"], **{"Idempotency-Key": "k"})[0] == 200
    assert json.loads(post(f"/sessions/{sid}/answer", {"answer": s["task"]["answer"]})[2])["passed"]


def test_real_time_mode_measures_real_waiting(http):
    post = http(real_time=True)
    s = make_scenario("balance_check", 0, "timeout")
    for pause, ok in ((1.05, True), (0, False)):
        sid = json.loads(post("/sessions", {"scenario": s["id"]})[2])["session"]
        for p in s["task"]["plan"]:
            while post(f"/sessions/{sid}/tools/{p['tool']}", p["args"])[0] != 200:
                time.sleep(pause)
        assert json.loads(post(f"/sessions/{sid}/answer", {"answer": s["task"]["answer"]})[2])["passed"] is ok


def test_http_server_survives_bad_input(http):
    post = http()
    assert post("/sessions", {"scenario": "nope"})[0] == 404
    assert post("/sessions/nope/answer", {})[0] == 404
    assert post("/sessions", ["x"])[0] == 404
    sid = json.loads(post("/sessions", {"scenario": "transfer-00/clean"})[2])["session"]
    assert post(f"/sessions/{sid}/tools/transfer", [1])[0] == 400
    assert post(f"/sessions/{sid}/wait", {"seconds": -1})[0] == 400


def test_selftest_headline():
    r = selftest()
    ours = r["graders"]["Faultline"]
    assert ours["caught"] == r["planted"] == r["right_rule"] and ours["false_alarms"] == 0
