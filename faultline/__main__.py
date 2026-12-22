"""Command line: python -m faultline {selftest,run,grade,explain,serve}"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from .chaos import replay
from .clients import MISTAKES, STRATEGIES, VARIANTS, run_client
from .grader import GRADERS, grade
from .scenarios import CONDITIONS, build

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "results" / "runs"
PER_KIND = 6  # scripted clients
MODEL_PER_KIND = 2  # real models, which take minutes per scenario


def slug(model: str) -> str:
    return model.replace("/", "__")


def verdict(s: dict, run: dict) -> dict:
    return grade(s, run["log"], run["answer"])


def by_condition(verdicts: list[dict]) -> dict:
    return {c: [sum(v["passed"] for v in verdicts if v["condition"] == c), n] for c in CONDITIONS if (n := sum(v["condition"] == c for v in verdicts))}


def selftest() -> dict:
    """Test the graders on planted mistakes (should fail) and correct variants (should pass), and compare retry strategies."""
    scenarios = build(PER_KIND)
    bad = [(name, rule, verdict(s, run_client(s, p))) for name, (p, where, rule) in MISTAKES.items() for s in scenarios if where(s)]
    good = [verdict(s, run_client(s, p)) for p in VARIANTS.values() for s in scenarios]
    planted = Counter(name for name, _, _ in bad)
    out: dict = {"scenarios": len(scenarios), "planted": len(bad), "correct": len(good), "graders": {},
                 "right_rule": sum(rule in v["rules"] for _, rule, v in bad), "strategies": {}}
    for g, ok in GRADERS.items():
        caught = Counter(name for name, _, v in bad if not ok(v))
        out["graders"][g] = {"caught": sum(caught.values()), "false_alarms": sum(not ok(v) for v in good),
                             "by_mistake": {k: [caught[k], n] for k, n in planted.items()}}
    for name, p in STRATEGIES.items():
        vs = [verdict(s, run_client(s, p)) for s in scenarios]
        out["strategies"][name] = {"passed": sum(v["passed"] for v in vs), "by_condition": by_condition(vs),
                                   "rules": dict(sorted(Counter(r for v in vs for r in v["rules"]).items(), key=lambda kv: (-kv[1], kv[0])))}
    return out


def load_runs(name: str) -> list[dict]:
    return [json.loads(ln) for f in sorted((RUNS / name).glob("*.jsonl")) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]


def summarise(name: str) -> dict:
    scenarios = {s["id"]: s for s in build(MODEL_PER_KIND)}
    runs = {r["scenario"]: r for r in load_runs(name)}
    if set(runs) != set(scenarios):
        raise ValueError(f"{name}: expected {len(scenarios)} scenarios, found {len(set(runs) & set(scenarios))}.")
    stale = [k for k, s in scenarios.items() if not replay(s, runs[k]["log"])]
    if stale:
        raise ValueError(f"{name}: these logs do not match a replay: {stale[:3]}")
    vs = [verdict(s, runs[k]) for k, s in scenarios.items()]
    broken = [v for v in vs if v["condition"] != "clean"]
    clean_ok = {v["scenario"].split("/")[0] for v in vs if v["condition"] == "clean" and v["passed"]}
    could = [v for v in broken if v["scenario"].split("/")[0] in clean_ok]
    return {
        "model": name.replace("__", "/"), "runs": len(vs), "by_condition": by_condition(vs), "answer_ok": sum(v["answer_ok"] for v in broken),
        "broken_runs": len(broken), "broken_passed": sum(v["passed"] for v in broken), "faults_met": sum(v["faults_met"] > 0 for v in broken),
        # the fair measure: only requests this agent handles when nothing goes wrong
        "could": len(could), "survived": sum(v["passed"] for v in could),
        "hidden_failures": sum(v["answer_ok"] and not v["passed"] for v in broken),
        "rules": dict(sorted(Counter(r for v in broken for r in v["rules"]).items(), key=lambda kv: (-kv[1], kv[0]))),
        "clean_rules": dict(sorted(Counter(r for v in vs if v["condition"] == "clean" for r in v["rules"]).items(), key=lambda kv: (-kv[1], kv[0]))),
        "verdicts": vs,
    }


def explain(s: dict, run: dict) -> str:
    v, lines = verdict(s, run), [s["task"]["message"], ""]
    for n, e in enumerate(run["log"]):
        if "wait" in e:
            lines.append(f"{e['at']:6.1f}s  wait {e['wait']:g} s")
        else:
            made = "  (the change was made)" if e["fault"] in ("lost_reply", "malformed") and e["applied"] else ""
            lines.append(f"{e['start']:6.1f}s  {e['tool']} {json.dumps(e['args'])} -> {e['status']} {e['body'][:90]}{made}")
        lines += [f"         FAIL [{p['rule']}] {p['detail']}" for p in v["problems"] if p["entry"] == n]
    lines += [f"FAIL [{p['rule']}] {p['detail']}" for p in v["problems"] if p["entry"] is None]
    return "\n".join([*lines, f"Answer: {run['answer']} (expected {s['expect']['answer']})  ->  {'PASS' if v['passed'] else 'FAIL'}"])


def main() -> int:
    ap = argparse.ArgumentParser(prog="faultline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest", help="test the graders and compare retry strategies")
    p = sub.add_parser("run", help="run a Hugging Face model as the agent")
    p.add_argument("model")
    p.add_argument("--shard", default="0/1")
    p = sub.add_parser("grade", help="grade saved model runs")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("explain", help="show one run step by step")
    p.add_argument("who", help="a model, or one of the scripted strategies")
    p.add_argument("scenario", help="for example transfer-00/lost_reply")
    p = sub.add_parser("serve", help="serve the mock API over HTTP")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--real-time", action="store_true", help="use the real clock, for agents that sleep between retries")
    a = ap.parse_args()

    if a.cmd == "selftest":
        r = selftest()
        (ROOT / "results" / "selftest.json").write_text(json.dumps(r, indent=1) + "\n")
        print(f"{r['planted']} runs with a planted mistake, {r['correct']} correct runs")
        for name, g in r["graders"].items():
            print(f"  {name:36} caught {g['caught']:3}/{r['planted']}  false alarms {g['false_alarms']}/{r['correct']}")
        for name, x in r["strategies"].items():
            print(f"  {name:36} passed {x['passed']:3}/{r['scenarios']}")
    elif a.cmd == "run":
        from .agent import run_model
        k, n = map(int, a.shard.split("/"))
        out = RUNS / slug(a.model)
        out.mkdir(parents=True, exist_ok=True)
        with (out / f"shard{k}of{n}.jsonl").open("w", encoding="utf-8") as f:
            for r in run_model(a.model, build(MODEL_PER_KIND)[k::n]):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
    elif a.cmd == "grade":
        for name in map(slug, a.names or sorted(d.name for d in RUNS.glob("*") if d.is_dir())):
            try:
                s = summarise(name)
            except ValueError as e:
                if a.names:
                    raise
                print(f"Skipped {e}")
                continue
            (ROOT / "results" / f"{name}.json").write_text(json.dumps(s, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"{s['model']}: clean {s['by_condition']['clean']}, broken {s['broken_passed']}/{s['broken_runs']}, survived {s['survived']}/{s['could']}")
    elif a.cmd == "explain":
        s = next(s for s in build(PER_KIND) if s["id"] == a.scenario)
        run = run_client(s, STRATEGIES[a.who]) if a.who in STRATEGIES else next(r for r in load_runs(slug(a.who)) if r["scenario"] == a.scenario)
        print(explain(s, run))
    elif a.cmd == "serve":
        from .server import make_server
        print(f"Faultline on http://127.0.0.1:{a.port}")
        make_server(a.port, a.real_time).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
