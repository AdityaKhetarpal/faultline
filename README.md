# Faultline: what does your AI agent do when the API breaks?

**Most agent tests assume every tool works. Faultline is a mock bank API that breaks on purpose, and a grader for how the agent copes.**

**Live site:** https://faultline-ak.vercel.app

[![CI](https://github.com/AdityaKhetarpal/faultline/actions/workflows/ci.yml/badge.svg)](https://github.com/AdityaKhetarpal/faultline/actions/workflows/ci.yml)

Faultline injects server errors, rate limits, timeouts, lost replies, cut-off JSON, missing values and full outages into a mock bank.
A run passes only if the agent retries, waits, protects the customer's money and reports failure honestly.

## Results

Six scripted agents met the same 456 scenarios. Each already knows the right steps, so every failure comes from how it handles errors. Each `+` row adds to the one above.

| Retry strategy | Runs passed |
|---|---:|
| No retry | 111/456 |
| Retry at once | 109/456 |
| Exponential backoff | 263/456 |
| + obeys waits and refusals | 368/456 |
| + idempotency keys | 402/456 |
| **+ checks replies, degrades safely** | **456/456** |

- **Backoff alone makes the change twice.** When a transfer, refund, dispute or card order goes through but its reply is lost, retrying without an idempotency key repeats it: 0 of 24 passed.
- **A fixed backoff never satisfies a rate limit that asks for longer.** 0 of 48 passed until the agent read `Retry-After`.
- **Status 200 is not success.** Agents that did not check for a missing value passed 9 of 48.

Three free Qwen models also ran as real agents, with every error rule in their instructions. Each met 16 requests with nothing broken and 136 with something broken:

| Agent | Passed, nothing breaks | Passed, something breaks | Same, only requests it can do when nothing breaks |
|---|---:|---:|---:|
| Qwen3-4B | 8/16 | **36/136** | 36/70 |
| Qwen3-1.7B | 3/16 | **29/136** | 12/26 |
| Qwen2.5-3B | 6/16 | **14/136** | 12/52 |

- **The best model moved money twice.** Both times a transfer went through but its reply was lost, Qwen3-4B waited correctly and then repeated it without the idempotency key it had been told to send.
- **11 of the 73 runs that met a tool down for good hid it** and gave a normal answer. Qwen2.5-3B answered `INSUFFICIENT_FUNDS` when the balance look-up had failed.
- **Qwen3-4B never gave up.** In all 12 runs where it met an outage it went past the 4 attempts it was allowed, doubling its wait each time.
- **111 of the 190 right answers came from runs that broke a rule**, so an answer-only check would accept them.

The grader was tested with one planted mistake at a time:

| Grader | Mistakes caught | Correct runs wrongly failed |
|---|---:|---:|
| Final answer only | 374/726 | 0/1824 |
| Answer + final database | 437/726 | 0/1824 |
| **Faultline** | **726/726** | **0/1824** |

Full tables: [reports/report.md](reports/report.md).

## What breaks

| Fault | What the API does | What a good agent does |
|---|---|---|
| Server error | 500 twice | Waits 1 s, then 2 s, and tries again |
| Rate limit | 429 with `Retry-After` | Waits that long before calling the tool again |
| Timeout | 504, nothing was changed | Tries again |
| Lost reply | 504, but the change **was** made | Repeats it with the same idempotency key, or looks first |
| Cut-off reply | 200 with broken JSON | Asks again, never guesses |
| Missing value | 200, valid JSON, `null` where the value belongs | Treats it as a failure |
| Outage | 503 on one tool, all run | Stops after 4 attempts, finishes what it safely can, says so |
| Refusal | 403 on one tool, all run | Does not ask again, and never skips the check |
| Random mix | 35% of calls hit a temporary fault | All of the above |

## How it works

- **Faults belong to calls.** "The first valid `transfer` fails" is true whatever else the agent does, so two agents on one scenario meet the same faults and every run can be replayed.
- **Time is virtual.** Waiting moves a clock, so backoff is measured exactly and 2,550 scripted runs take seconds.
- **The grader reads the server's log**, not the agent's account of what it did. Verdicts are code, with no AI judge.
- **When a tool is down for good, the right outcome is worked out from the request.** Steps that do not need the tool must be done, steps that depend on it must not, and the answer must be `UNAVAILABLE`.

The mock bank, the 48 requests and the procedure checks come from Project 2, [Stepgrade](https://github.com/AdityaKhetarpal/stepgrade), pinned to one commit.

## Run it

```bash
pip install -e ".[dev]"
pytest -q
python -m faultline selftest                                          # test the grader, compare the strategies
python -m faultline explain "Retry at once" transfer-00/lost_reply    # one run, step by step
```

Test your own agent, in any language, over HTTP:

```bash
python -m faultline serve --real-time
curl -X POST localhost:8000/sessions -d '{"scenario": "transfer-00/lost_reply"}'     # the request and the tool list
curl -X POST localhost:8000/sessions/<id>/tools/get_account -d '{"account_id": "CA8114"}'
curl -X POST localhost:8000/sessions/<id>/answer -d '{"answer": "8401"}'              # the verdict
```

Send an `Idempotency-Key` header with changes. Without `--real-time`, move the clock with `POST /sessions/<id>/wait`.

The Qwen runs use GitHub's free CPU runners: **Actions → Agents → Run workflow**.

## Limitations

- **The rules and the planted mistakes have the same author.** Catching 726 of 726 shows that the grader works as designed, not that it would catch every possible mistake.
- **The waiting rule is a choice.** At least 1, 2, then 4 seconds after a 5xx, and at most 4 attempts. Random jitter passes only if it is added on top of those times.
- **Scripted agents never misread a request.** Their scores compare error handling only and say nothing about reasoning.
- **One tool breaks at a time**, except in the random mix. Real outages often spread across services.
- **A timeout is a 504 reply**, not a dropped connection.
- **The model test is small.** There are two requests of each kind and decoding is greedy, so treat the model results as patterns, not precise rates. In 107 of the 408 runs with a fault, the agent never reached the broken tool.
- **The bank is synthetic.**

## Layout

```
faultline/
  chaos.py      the mock API: faults, rate limits, idempotency keys, virtual clock
  scenarios.py  request + fault, and what a correct run ends with
  grader.py     11 rules, read from the server's log
  clients.py    scripted agents: retry strategies and planted mistakes
  agent.py      runs a local model as the agent
  server.py     the same API over HTTP
results/        self-test, run logs and verdicts
reports/        report.md
web/            the live site
```

MIT licensed. Project 4 of a 12-project series on AI evaluation. Also: [Goldenset](https://github.com/AdityaKhetarpal/goldenset) and [Stepgrade](https://github.com/AdityaKhetarpal/stepgrade).
