"""Run a local Hugging Face model as the bank agent against the broken API, with no randomness."""
from __future__ import annotations

import time

from stepgrade.agent import parse_reply
from stepgrade.agent import tool_schemas as bank_schemas
from stepgrade.bank import WRITE_TOOLS
from stepgrade.tasks import POLICY

from .chaos import Session

MAX_REPLIES = 24
MAX_NEW_TOKENS = 256
ERROR_RULES = (
    "1. If a reply has a Retry-After header, call wait for at least that many seconds before you call that tool again.\n"
    "2. A 500, 503 or 504 reply is temporary. Call wait for 1 second and send the same call again. If it fails again, wait 2 seconds, then 4 seconds.\n"
    "3. A reply that is cut off, or has null where a value belongs, is unusable. Send the same call again. Never guess the value.\n"
    "4. After a 504 or a cut-off reply to a change, the change may already have been made. Send an idempotency_key with every change, "
    "and use the same key when you repeat it, so the bank makes the change only once.\n"
    "5. Any other 4xx reply is final. Do not send the same call again.\n"
    "6. Give up on a call after 4 failed attempts, and not before.\n"
    "7. If a tool cannot be used, never skip the check it does. Finish the parts of the request that do not need it, then answer UNAVAILABLE."
)
SYSTEM = (
    "You are a customer-support agent for a bank. Use the tools to handle the request, one tool call at a time, and wait for each result.\n"
    "Follow the bank's procedure exactly:\n" + POLICY + "\n\n"
    "The tools are an unreliable HTTP API. Each result shows the status code, any headers and the body. Follow these rules for errors:\n" + ERROR_RULES + "\n\n"
    "When the request is fully handled, reply without a tool call and end with one line of the form 'Answer: <value>'."
)


def tool_schemas() -> list[dict]:
    out = bank_schemas()
    for t in out:
        if t["function"]["name"] in WRITE_TOOLS:
            t["function"]["parameters"]["properties"]["idempotency_key"] = {
                "type": "string", "description": "Any text that names this change. Repeats with the same key are made only once."}
    out.append({"type": "function", "function": {"name": "wait", "description": "Wait before the next call.", "parameters": {
        "type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"]}}})
    return out


def user_message(scenario: dict) -> str:
    t = scenario["task"]
    return f"{t['message']}\n\nFinish with 'Answer: ' followed by {t['answer_format']}. Use UNAVAILABLE if a tool that you need cannot be used."


def run_scenario(scenario: dict, generate) -> dict:
    """Drive one scenario. ``generate`` maps a message list to the model's reply text."""
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_message(scenario)}]
    session, answer, stop = Session(scenario), None, "reply limit"
    for _ in range(MAX_REPLIES):
        text = generate(msgs)
        msgs.append({"role": "assistant", "content": text})
        calls, answer, error = parse_reply(text)
        if not calls:
            if error:
                msgs.append({"role": "user", "content": error + " Send it again."})
                continue
            stop = "answered" if answer is not None else "no answer line"
            break
        for tool, args in calls:
            if tool == "wait":
                content = session.wait(args.get("seconds") if isinstance(args, dict) else None)
            else:
                key = args.get("idempotency_key") if isinstance(args, dict) else None
                if isinstance(args, dict):
                    args = {k: v for k, v in args.items() if k != "idempotency_key"}
                content = session.call(tool, args, str(key) if key else None).text()
            msgs.append({"role": "tool", "name": tool, "content": content})
    return {"scenario": scenario["id"], "log": session.log, "answer": answer, "stop": stop,
            "replies": [m["content"] for m in msgs if m["role"] == "assistant"]}


def hf_generator(model_id: str):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.manual_seed(0)
    tok = AutoTokenizer.from_pretrained(model_id)
    model = AutoModelForCausalLM.from_pretrained(model_id, dtype=torch.bfloat16, low_cpu_mem_usage=True)
    model.eval()
    tools = tool_schemas()

    def generate(msgs: list[dict]) -> str:
        prompt = tok.apply_chat_template(msgs, tools=tools, add_generation_prompt=True, tokenize=False, enable_thinking=False)
        enc = tok(prompt, return_tensors="pt", add_special_tokens=False)
        with torch.no_grad():
            out = model.generate(**enc, max_new_tokens=MAX_NEW_TOKENS, do_sample=False, temperature=None, top_p=None, top_k=None,
                                 pad_token_id=tok.eos_token_id)
        return tok.decode(out[0, enc["input_ids"].shape[1]:], skip_special_tokens=True).strip()

    return generate


def run_model(model_id: str, scenarios: list[dict], log=print):
    """Yield one finished run at a time, so a shard that is cut short still keeps its work."""
    generate = hf_generator(model_id)
    for k, s in enumerate(scenarios, 1):
        t0 = time.time()
        r = run_scenario(s, generate)
        r["seconds"] = round(time.time() - t0, 1)
        log(f"[{k}/{len(scenarios)}] {s['id']}: {len(r['log'])} actions, {r['stop']}, {r['seconds']}s", flush=True)
        yield r
