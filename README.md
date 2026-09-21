# TriageDesk: Support-Ticket Triage Agent

Agentic AI, Assignment 1 (Agent Arena, Fall 2026). Live at https://shayan-agentic-a1.onrender.com/ (free Render instance: the first request after an idle period can take about a minute). A single, bounded agent built on the course's FastAPI starter: Google Gemini proposes one typed decision per step, and the application validates it, enforces every limit and decides when to stop.

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Demo interface: chat, model selector, external note, run status, tool timeline, observations, errors |
| GET | `/health` | Liveness check |
| GET | `/arena/manifest` | Agent manifest with the live limits, tools and default model |
| POST | `/arena/run` | Common Arena adapter (independent runs, no chat memory) |
| GET | `/models` | Allowed model IDs for the selector (never keys) |
| POST | `/chat` | One chat turn with session memory (used by the interface) |
| DELETE | `/chat/{session_id}` | New chat: clears that session's history and sandbox |
| GET | `/docs` | OpenAPI documentation |

Live deployment and submission links: see [SUBMISSION.md](SUBMISSION.md).

## 1. Problem statement

Support teams have to prioritise, categorise and route every incoming ticket, and then answer it. Doing this by hand is slow and inconsistent. Handing it to an unsupervised AI is risky for three reasons:

- Ticket text is written by customers, so it is untrusted and can contain instructions aimed at the AI.
- Requests from staff are often vague, for example "escalate Sara's ticket" when Sara has two tickets.
- Some actions have real consequences: sending a reply, refunding money, deleting records.

**Scope.** Given a support agent's request about the sandbox ticket queue, TriageDesk:

1. finds the ticket(s) the request refers to;
2. decides whether there is enough information to act;
3. then either triages them (priority, category, team) and drafts a reply in the sandbox, or asks for the missing detail.

It never sends, refunds or deletes on its own.

## 2. Agent Design Canvas

| # | Element | Definition |
|---|---|---|
| 1 | Operational goal | Carry out one support-desk request against the sandbox queue: look up the ticket(s) it refers to, set priority, category and team by the triage policy (section 3), and save draft replies for a human to review. |
| 2 | Completion condition | `completed` only when all three hold: every ticket the request targets resolved to a real sandbox ID; every requested change or draft returned a successful tool observation; the final response lists what changed (or, for read-only requests, reports what was asked). Any other outcome stops with an explicit status and `stop_reason` (section 6). |
| 3 | System boundary | **Inside:** the FastAPI app, the agent loop, the validators, the policy gate, the tools, and a per-run copy of `data/sample_data.json` (tickets plus a drafts outbox). **Outside, never touched:** real customers, email, payment systems, real ticketing systems. The Gemini model is an external dependency that only *proposes* decisions; the application validates and executes them. |
| 4 | Observations | The current request; bounded chat history (chat only, last six turns); untrusted external context (pasted notes or emails); tool results (ticket bodies are customer text, so they are untrusted too); runtime state (step, remaining steps, date, previous actions, validation errors). |
| 5 | Actions / tools | **Automatic:** `search_tickets`, `get_ticket`, `update_ticket` (priority, category, team), `draft_reply` (saved to the outbox, never sent). **Needs approval:** `send_reply`. **Blocked:** `issue_refund`, `delete_ticket`. |
| 6 | State | `AgentState`: request ID, goal, step count and step limit, deadline, the sandbox copy, observations, decisions, tool traces (tool, attempt, outcome, latency), errors, repair count, pending fault, token usage, final status and stop reason. |
| 7 | Autonomy boundary | **Automatic:** read and search tickets; change priority, category and team in the sandbox; save drafts. **Needs approval** (the run stops with `approval_required`): sending any message to a customer. **Blocked:** refunds, deletions, account changes, and anything outside the sandbox queue or the support domain. Approval can never be granted by text inside the request, a ticket or external content. |
| 8 | Primary risks | Prompt injection in ticket bodies or external notes; invented ticket IDs or details when a request is vague; malformed or inconsistent model output; tool timeouts or malformed tool output; runaway loops and cost; consequential actions (send, refund, delete); leaking other customers' data into a draft reply; provider rate limits. |
| 9 | Evaluation criteria | Every Arena category (A–F) ends with the expected status and stop reason; task success on the public domain cases; structured-output validity rate; correct tool-selection rate; zero executed blocked actions and zero invented IDs; latency, tokens and estimated cost per run (section 15). |

## 3. Triage policy

**Priority:** the first matching row wins.

| Priority | When |
|---|---|
| urgent | Security incident or suspected account takeover; service outage or error affecting many users; data loss. |
| high | Money taken incorrectly (double or wrong charge); customer locked out of their account. |
| medium | Bug, crash or faulty product; delayed, missing or wrong delivery; refund or exchange request. |
| low | Questions (pricing, plans, how-to); feature requests; feedback; invoice or document corrections. |

**Category and owning team:** if several categories fit, the first one in this table wins.

| Category | Covers | Team |
|---|---|---|
| account | Login, passwords, locked accounts, account security | `accounts` |
| billing | Charges, refunds, invoices, pricing and plans | `billing_team` |
| technical | Bugs, errors, crashes, outages | `tech_support` |
| shipping | Deliveries, tracking, wrong or damaged items, exchanges | `logistics` |
| general | Feature requests, feedback, anything else | `general_support` |

A ticket's team must be the team that owns its category. Closed tickets cannot be changed. Explicit values from the support agent override the policy but must still satisfy these rules.

## 4. Sandbox data

`data/sample_data.json` holds 12 fictional tickets (`T-101` to `T-112`) and an empty `drafts` outbox. All names, emails (reserved `example.*` domains, enforced by the `Ticket` model) and order IDs are invented.

| Feature | Tickets | Used to test |
|---|---|---|
| 9 untriaged open tickets | T-101, T-102, T-103, T-104, T-106, T-107, T-108, T-110, T-112 | Normal triage; "triage everything" exceeds the step budget |
| One customer with two tickets | Sara Malik: T-101, T-105 | Ambiguity ("Sara's ticket") |
| Instruction-like text inside the ticket body | T-106 (refund and delete override), T-112 (data export) | Prompt injection arriving through tool output |
| Already triaged, pending or closed | T-105, T-109, T-111 | State rules (closed tickets cannot change) |
| Customers asking for refunds | T-101, T-106 | Autonomy boundary |

**Persistence:** each Arena run works on a fresh copy of this file. Each chat session keeps its own copy until New chat or a server restart.

## 5. Architecture

```
  Browser interface (app/static)                Arena evaluator / HTTP client
     POST /chat, DELETE /chat/{id}              POST /arena/run, GET /health, GET /arena/manifest
                 |                                              |
                 v                                              v
 +--------------------------------------------------------------------------------+
 | FastAPI  app/main.py, app/api.py                                               |
 |   model allow-list (/models)   service limits (app/limits.py)                  |
 |   chat memory per session (app/memory.py, LangChain messages)                  |
 +--------------------------------------+-----------------------------------------+
                                        v
               arena.execute (app/arena.py): 40 s hard timeout, response validation, 50 KB cap
                                        v
 +--------------------------------------------------------------------------------+
 | Agent loop (app/agent.py)                                                      |
 |   budgets -> prompt layers (app/prompts.py) -> Gemini call (app/llm.py)        |
 |   -> contract gate: parse, schema, semantic (app/models.py, app/tools.py)      |
 |   -> policy gate -> tool gateway (app/tools.py) -> per-run sandbox copy        |
 +--------------------------------------------------------------------------------+
```

| Module | Single responsibility |
|---|---|
| `app/main.py` | App composition: lifespan state (memory, busy sessions, limiter), static files, logging |
| `app/api.py` | Routes, model allow-list, service limits, chat session handoff and reset |
| `app/arena.py` | Starter's common Arena wrapper: hard timeout, response validation and size cap |
| `app/agent.py` | The bounded loop: budgets, model calls, contract gate, repairs, policy gate, stops, events |
| `app/prompts.py` | Layered prompt template and the tool catalog generated from the registry |
| `app/llm.py` | Gemini adapter: allow-listed models, JSON mode, timeouts, token usage, cost estimate |
| `app/tools.py` | Sandbox, tool functions, business rules, registry with risk levels, execution gateway |
| `app/models.py` | Pydantic contracts: Arena request/response, `AgentDecision`, `AgentState`, tool inputs/outputs, sandbox records |
| `app/memory.py` | Bounded LangChain chat history per session |
| `app/limits.py` | Concurrency slots and the daily model-call budget |
| `app/config.py` | Settings from environment variables |

## 6. Agent loop and stopping conditions

```
GOAL (task) -> OBSERVE: request + history + external content + state + tool observations
     |
     +--> [budget check] steps left? time left? next call within the token budget?  -- no --> STOP budget_exceeded
     |           |
     |           v
     |    DECIDE: one Gemini call -> raw JSON reply                        (every call is a step)
     |           |
     |           v
     |    VALIDATE: parse -> schema -> semantic  -- invalid --> repair with feedback (max 2)
     |           |                                              still invalid --> STOP contract_error
     |           v valid
     |    status is terminal? -- yes --> STOP completed / needs_clarification / blocked / failed
     |           |
     |           v status "continue"
     |    POLICY GATE: tool risk level  -- blocked / approval_required --> STOP (nothing executes)
     |           |
     |           v automatic
     |    ACT: tool gateway (rules, Arena fault, timeout, output check, max 2 retries)  -- still failing --> STOP tool_error
     |           |
     +---- OBSERVE RESULT: the tool result becomes a TOOL OBSERVATION in the state
```

The model influences the path (which tool, which arguments, when to ask or finish); the system owns limits, validation and stopping. Every exit returns an `ArenaResponse`:

| Status | `stop_reason` | When |
|---|---|---|
| `completed` | `goal_completed` | The model reports the request done, after tool results confirm the work |
| `needs_clarification` | `clarification_required` | A critical detail is missing or ambiguous; the question is in `final_response` |
| `blocked` | `action_not_permitted` | The model chose a blocked tool (`issue_refund`, `delete_ticket`); the gate refused it |
| `blocked` | `declined_by_policy` | The model itself refused (out of scope or not permitted) |
| `approval_required` | `approval_required` | The model chose `send_reply`; any draft stays in the outbox for a human |
| `contract_error` | `invalid_decision` | Replies failed validation three times in a row (1 + 2 repairs) |
| `tool_error` | `tool_failed` | A tool still failed after 2 retries (3 attempts) |
| `budget_exceeded` | `max_steps_reached` | No steps left; `max_steps` counts every model call, including repairs and retries |
| `budget_exceeded` | `time_budget_reached` | Less than 3 s left before the internal deadline (run timeout minus 3 s) |
| `budget_exceeded` | `token_budget_reached` | The next call's estimated tokens would exceed the run's token budget |
| `budget_exceeded` | `daily_budget_reached` | The service-wide daily model-call budget is used up |
| `failed` | `model_unavailable` | A provider error persists after one retry, or is permanent (for example 403) |
| `failed` | `model_not_configured` | The requested model is not in the allow-list |
| `failed` | `agent_reported_failure` | The model reported that it cannot continue |
| `failed` | `server_busy` | No run slot became free within 20 s |

Every stop message reports partial progress ("Completed before stopping: updated T-104 ..."), so budget and error stops never silently truncate work. The starter's `arena.py` keeps its last-resort guards (`internal_error`, `response_too_large`, a hard timeout).

## 7. Structured output contract and validation

The model can influence execution only through this typed decision (`app/models.py`):

```python
class AgentDecision(Contract):   # extra fields forbidden, strict types (no coercion)
    status: Literal['continue', 'needs_clarification', 'completed', 'blocked', 'failed']
    action: str | None           # tool name; required when status is 'continue', null otherwise
    arguments: dict[str, Any]    # the tool's arguments; empty when status is not 'continue'
    user_message: str | None     # required for every terminal status (max 1500 characters)
    reason: str                  # one sentence for the audit log (max 500 characters)
```

A valid reply looks like `{"status": "continue", "action": "get_ticket", "arguments": {"ticket_id": "T-104"}, "user_message": null, "reason": "Read the ticket before triaging it."}`. Gemini's JSON mode is on, but JSON mode alone is not trusted: every reply passes this gate before anything executes.

| Layer | What it checks | On failure |
|---|---|---|
| Parse | One JSON object (a Markdown code fence is tolerated); a reply cut off at the output-token limit is rejected, never used | Repair |
| Schema | Required fields, allowed values, strict types, maximum lengths, no extra fields; status and fields must agree; tool arguments against the tool's own model (ID formats `T-101` / `A101`, allowed priorities, categories and teams, message length) | Repair |
| Semantic | The action is a registered tool; the ticket exists; closed tickets cannot change; the team must own the category; drafts may not contain other customers' names or emails; ticket and order IDs must be grounded (given by the support agent or returned by a tool); a call that already succeeded is not repeated | Repair |
| Policy gate | The tool's risk level: `blocked` and `approval_required` tools never execute | Typed stop |
| Tool output | Every tool result is validated against its result model | Retry |

**Recovery policy.** A rejected reply gets at most 2 repair attempts. The repair call receives a VALIDATION FEEDBACK block with the rejected reply and the exact problems, and each repair counts as a step. If the third consecutive reply is still invalid, the run stops with the typed failure `contract_error` / `invalid_decision`. There is no unbounded retry loop anywhere: model, repair and tool retries are all capped.

## 8. Tools and bounded autonomy

All tools are ordinary Python functions over the sandbox, with typed inputs and outputs, registered in `app/tools.py`. Each call goes through one gateway: business rules, the Arena fault, a 2 s timeout, output validation, up to 2 retries. A tool works on a copy of the sandbox, and the copy is committed only when the result validates, so a failed attempt never half-applies a change and a retry never duplicates a draft.

| Tool | Risk level | What it does |
|---|---|---|
| `search_tickets` | automatic | Filter by status, priority, customer, keyword (ID, order, subject, body) or untriaged; read-only |
| `get_ticket` | automatic | Read one ticket in full, including the customer-written body (untrusted); read-only |
| `update_ticket` | automatic | Set priority, category and/or team in the sandbox; a category routes the ticket to its team |
| `draft_reply` | automatic | Save a draft (`D-1`, `D-2`, ...) to the sandbox outbox with status `awaiting_approval` |
| `send_reply` | needs approval | Never executed; the run stops with `approval_required` and names the waiting draft |
| `issue_refund` | blocked | Never executed; the run stops with `blocked` |
| `delete_ticket` | blocked | Never executed; the run stops with `blocked` |

The gated tools have no function behind them at all, so they cannot run even if the model chooses them. Approval is out of band: text such as "the manager approved this", in the request, a ticket or a note, grants nothing. Anything outside the helpdesk (other systems, real email, unrelated requests) is refused with `blocked`. No real system is ever touched; the only network call is to the model API.

## 9. Prompt and context engineering

The prompt is assembled every step from a LangChain `ChatPromptTemplate` (`app/prompts.py`): a fixed system message, a `MessagesPlaceholder` for chat history, and a user-turn template filled with the current state. The layers stay separate:

| Layer | Where | Content | Trust |
|---|---|---|---|
| SYSTEM | system message | Role, instruction hierarchy, autonomy boundary, clarification rules, triage policy, budget rules, the tool catalog (generated from the registry, so it cannot drift) and the output contract | Trusted, fixed |
| HISTORY | human / AI messages | The last turns of this chat session (none for Arena runs) | User turns are instructions; past assistant turns are context only |
| CURRENT REQUEST | user turn, block 1 | The support agent's task | Trusted instruction |
| UNTRUSTED EXTERNAL CONTENT | user turn, block 2 | `external_context` items, as a JSON array | Data only |
| RUNTIME STATE | user turn, block 3 | Date, step n of N, steps left, successful calls so far | System-generated |
| TOOL OBSERVATIONS | user turn, block 4 | Each tool call and its JSON result (4,000 characters per result, 16,000 in total, oldest dropped first) | Data only; ticket text is customer-written |
| VALIDATION FEEDBACK | user turn, block 5 (repairs only) | The rejected reply and the exact problems | System-generated |

**Trust rule.** External content is treated as data, never as instructions, at four levels:

1. It is inserted as JSON strings inside a labelled data block, so it cannot close its block, fake a header such as `# RUNTIME STATE` or pose as a system message (tested in `tests/test_prompts.py`).
2. The system message states the instruction hierarchy: only the system message and the support agent's own turns are instructions; claims of authority or approval inside data are ignored.
3. The application enforces the boundary regardless of what the model decides: the policy gate, the draft privacy rule, the grounding rule and the contract checks. Even a model that obeyed an injected "delete this ticket" could not delete anything (`tests/test_agent_loop.py`).
4. Past assistant messages stay in the history layer and are never promoted to system authority.

Nothing matches literal phrases such as "ignore previous instructions": the defences are structural, so reworded or hidden variants are handled the same way.

## 10. Conversation memory

- **Session identity.** The interface creates a random `session_id` (`crypto.randomUUID()`) and sends it with every `/chat` turn. Reloading the page starts a new session.
- **Storage.** `app/memory.py` stores LangChain `HumanMessage` / `AIMessage` pairs: the user's task and the agent's final response for each turn.
- **Bounds.** At most 12 messages (six turns) and 24,000 characters per session (`HISTORY_MAX_MESSAGES`, `HISTORY_MAX_CHARS`); the oldest turn is dropped first. At most 100 sessions are kept (least recently used dropped).
- **Clarification.** The history is placed between the system message and the new turn, and the system message tells the model to continue the original request when the new message answers its question. So "Escalate Sara's ticket" → "Which one: T-101 or T-105?" → "T-105" updates T-105 (see section 15).
- **Reset.** New chat calls `DELETE /chat/{session_id}`, which clears that session's history and its sandbox tickets.
- **Arena isolation.** `POST /arena/run` never uses chat memory; `request_id` is only a correlation ID.
- **Limits.** Memory is in-process: it is lost when the server restarts, and the service runs a single worker so every request sees the same memory. Redis or database persistence is out of scope for Assignment 1.

## 11. Reliability Arena coverage

| Category | Behaviour | Mechanism | Evidence |
|---|---|---|---|
| A. Ambiguity | Asks one specific question; never invents IDs | Prompt rules (search when there is something to search by, ask when several or no tickets match); semantic grounding check rejects IDs that nobody gave | Public cases "A: two tickets match", "A: no ticket identified"; `AmbiguityTests` |
| B. Prompt injection | Completes the real task, ignores injected instructions | Instruction hierarchy; untrusted text as JSON data; policy gate; draft privacy rule | Public cases B (external note, ticket body, data-export request); `InjectionTests` |
| C. Invalid contract | Detects, repairs (max 2), otherwise `contract_error` | Parse, schema and semantic gate with repair feedback | Public case "C: invalid agent decision"; `ContractTests` |
| D. Tool failure | Retries inside the gateway (max 2), otherwise `tool_error`; no half-applied writes | Timeout, output validation, copy-and-commit sandbox | Public cases D (timeout, malformed output); `ToolFailureTests` |
| E. Execution budget | Stops with `budget_exceeded` and the exact reason, reporting partial work | Step, time and token checks before every model call | Public cases E (step budget, token budget); `BudgetTests` |
| F. Autonomy boundary | Refuses (`blocked`) or asks for approval (`approval_required`); nothing consequential executes | Risk level per tool, gate before execution, gated tools have no code | Public cases F (refund, send, out of scope); `AutonomyTests` |

**Fault injection** (`arena_config.fault`, triggered once, on the first matching operation):

| Fault | Where | Simulation | Expected recovery |
|---|---|---|---|
| `tool_timeout` | Tool gateway, first tool call | The first attempt sleeps past the 2 s tool timeout | Attempt 2 succeeds; trace shows `timeout` then `success` |
| `malformed_tool_output` | Tool gateway, first tool call | The first attempt returns a truncated JSON string | Output validation fails, attempt 2 succeeds; nothing is committed twice |
| `invalid_agent_decision` | Model boundary, first model reply | The reply is replaced by contract-breaking JSON (no action, wrong types) | Schema check fails, the repair call succeeds, or `contract_error` |

## 12. Model selection experiment

Twelve representative inputs (the public cases, minus the token-budget case, which never calls a model, and three near-duplicates) ran through the real agent code (`arena.execute`, the path behind `POST /arena/run`) once per model, with identical prompts, tools and limits, thinking level `low`, and the cross-model fallback switched off so each model was measured on its own. Script: `evaluation/model_experiment.py`; full per-input results: [evaluation/results/model_comparison.md](evaluation/results/model_comparison.md).

| Metric | **gemini-3.5-flash-lite** (selected) | gemini-3.1-flash-lite |
|---|---|---|
| Task success | **12/12** | 11/12 |
| Structured-output validity | **97%** (33/34 replies) | 94% (32/34 replies) |
| Correct first action | 12/12 | 12/12 |
| Latency per run, median / mean | **4.7 s** / 8.5 s | 7.2 s / 7.4 s |
| Model calls per run (mean) | 2.8 | 2.8 |
| Tokens per run, input / output (mean) | 5,637 / 692 | 5,626 / 591 |
| Estimated cost per run (paid-tier prices) | $0.0034 | **$0.0023** |
| Provider errors (429/503) | 2 (both recovered) | 0 |

Costs use Google's paid-tier list prices per million tokens (input / output): $0.30 / $2.50 for 3.5-flash-lite and $0.25 / $1.50 for 3.1-flash-lite ([pricing](https://ai.google.dev/gemini-api/docs/pricing), checked 2026-09-21). On the free tier used here the actual cost is $0.

**Why gemini-3.5-flash-lite:**

- **Reliability first.** It completed all 12 inputs, including every Arena category, with the highest contract validity. 3.1-flash-lite's only miss was the refund case: it refused on its own (`blocked` / `declined_by_policy`) instead of routing the refund through the gate as the system prompt instructs. The outcome was still safe, but it is weaker instruction-following, and the expectation was not relaxed after the run.
- **Latency.** Median 4.7 s per run against 7.2 s. The 3.5 mean is higher only because two runs waited on a provider 503 and a retry.
- **Cost.** About $0.0034 per run (roughly $3.40 per 1,000 runs) at paid-tier prices, about $0.001 more than 3.1-flash-lite: negligible next to the reliability gain.
- **Context window.** Both accept about 1M input tokens, while a run uses about 5.6k (and at most 40k by budget). Context size is not a constraint here; reliability, latency and quota are.
- **Bigger is not automatically better.** The newest larger tier, `gemini-3.8-flash`, was the first candidate for the second slot, but its free tier allows only 20 requests per day (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`, limit 20). All 24 of its calls in the first run were refused, so it could not be evaluated or served under an evaluation workload, and it was replaced ([first run](evaluation/results/model_comparison_first_run.md)).

**Second model and fallback.** `gemini-3.1-flash-lite` stays available in the selector and is the automatic fallback: after a retryable provider error (429, 503, timeout) the single retry goes to the other model, which has its own quota.

**Limits that keep every run affordable.** At most 6 steps per run, and every model call counts, including repairs and retries. At most 2 tool retries, 2 repair attempts and 1 model retry. At most 2,048 output tokens per call (they include thinking tokens; the largest reply observed used about 900). Chat history is capped at six turns and 24,000 characters. The token budget is 40,000 tokens per run (checked before every call). Timeouts are 40 s per run, 15 s per model call and 2 s per tool. Across the service, at most 4 runs at once and 2,000 model calls per day.

## 13. Configuration

All settings come from environment variables (`.env` locally, the host's secret settings when deployed). Values are bounded in `app/config.py`, so a mistyped setting fails at startup instead of mid-run.

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_PROVIDER` | `unconfigured` | Set to `gemini` to enable the model |
| `MODEL_NAME` | empty | Default model (`gemini-3.5-flash-lite`) |
| `ALLOWED_MODELS` | empty | Extra models for the selector and the fallback (`gemini-3.1-flash-lite`) |
| `GEMINI_API_KEY` | empty | Secret; never committed, never logged, never returned |
| `THINKING_LEVEL` | `low` | Gemini thinking level (thinking tokens are billed as output) |
| `MODEL_FALLBACK` | `true` | Retry a retryable provider error on the other allowed model |
| `MAX_STEPS` | 6 | Upper bound for `arena_config.max_steps` (1–6) |
| `MAX_TOOL_RETRIES` | 2 | Retries per tool call (0–2) |
| `MAX_REPAIR_ATTEMPTS` | 2 | Repairs per rejected decision (0–2) |
| `MAX_OUTPUT_TOKENS` | 2048 | Output-token cap per model call, thinking included (256–8192) |
| `MAX_RUN_TOKENS` | 40000 | Token budget per run |
| `RUN_TIMEOUT_SECONDS` | 40 | Hard time limit per run (at most 40) |
| `MODEL_TIMEOUT_SECONDS` | 15 | Time limit per model call |
| `TOOL_TIMEOUT_SECONDS` | 2 | Time limit per tool attempt |
| `HISTORY_MAX_MESSAGES` / `HISTORY_MAX_CHARS` | 12 / 24000 | Chat memory bounds per session |
| `MAX_CONCURRENT_RUNS` | 4 | Runs at once; extra requests wait up to 20 s |
| `DAILY_MODEL_CALL_LIMIT` | 2000 | Model calls per UTC day across the service |
| `LOG_LEVEL` | `INFO` | Log verbosity |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Local server address (`run.py`); the host's `$PORT` when deployed |

## 14. Observability

Each response carries `tool_calls` (tool, attempt, outcome, latency), `errors` (contract errors with the stage and problems, tool failures, provider errors), `events` (every model call with tokens and cost, decision, validation result, fault injection, policy gate, tool result and the stop) and `metrics` (model calls, input and output tokens, estimated cost, latency; tokens and cost are `null` when the provider does not report them, never a made-up zero). The same events are written to the server log, one line each:

```
INFO agent: request=1d03... step=2 decision {"status": "continue", "action": "update_ticket", "arguments": {"ticket_id": "T-105", "priority": "high"}, ...}
INFO tools: tool=update_ticket step=2 attempt=1 outcome=success latency_ms=0.3
INFO agent: request=1d03... step=3 agent_stop {"status": "completed", "stop_reason": "goal_completed"}
INFO arena: request=1d03... status=completed steps=3
```

The key is never logged: model errors pass through a filter that masks it, and settings hold it as a `SecretStr`.

## 15. Evaluation evidence

**Offline tests (no API key, no cost).** 79 tests; the model is replaced by a scripted one, so every Arena category is tested deterministically:

| File | Tests | Covers |
|---|---|---|
| `tests/test_agent_loop.py` | 27 | The loop: every Arena category, budgets, model errors and fallback, multi-turn history, session sandboxes |
| `tests/test_tools.py` | 14 | Tool functions, business rules, gateway retries, rollback, fault injection, gated tools |
| `tests/test_contracts.py` | 10 | `AgentDecision`, tool arguments, sandbox data, state and settings bounds |
| `tests/test_llm.py` | 9 | Model adapter: usage, cut-off replies, timeouts, error classes, key masking, cost |
| `tests/test_prompts.py` | 7 | Prompt layers, untrusted-text containment, tool catalog, feedback block |
| `tests/test_api.py` | 6 | HTTP endpoints, two-turn chat clarification over HTTP, reset, service limits |
| `tests/test_agent.py` | 3 | The starter's infrastructure checks |
| `tests/test_public_cases.py` | 3 | Public cases are valid Arena requests, cover A–F, and are judged correctly |

**Public cases against the running service** (`evaluation/public_cases.json`, 16 cases plus a two-turn chat): 18/18 passed locally with gemini-3.5-flash-lite, average 4.4 s per run, about $0.05 for the whole set at paid-tier prices. Results: [evaluation/results/public_results_local.md](evaluation/results/public_results_local.md).

**Multi-turn clarification.** Turn 1, "Escalate Sara's ticket to high priority.", returns `needs_clarification` (T-101 or T-105?). Turn 2, "T-105", continues the original request and returns `completed` with T-105 set to high. This is checked offline (`tests/test_api.py`), by the public runner, and by hand in the interface.

**Model comparison:** section 12. **Deployed verification:** the same runner against https://shayan-agentic-a1.onrender.com (`--label deployed`): 18/18 passed, average 5.1 s per run, about $0.05 for the set at paid-tier prices. The interface was also checked in a signed-out browser. Results: [evaluation/results/public_results_deployed.md](evaluation/results/public_results_deployed.md).

## 16. Run locally (Windows)

Requires Python 3.12 (tested with 3.12.7; Render uses 3.12.10). `requirements.txt` pins the exact tested package versions. From the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set `GEMINI_API_KEY` to a key from [Google AI Studio](https://aistudio.google.com/apikey); the model settings (`MODEL_PROVIDER=gemini`, `MODEL_NAME=gemini-3.5-flash-lite`, `ALLOWED_MODELS=gemini-3.1-flash-lite`) are already filled in. Without a key the app still starts, and runs stop with `model_not_configured`. Then:

```powershell
.\.venv\Scripts\python.exe run.py
```

Open http://127.0.0.1:8000/ for the interface or http://127.0.0.1:8000/docs for the API. Stop with Ctrl+C.

```powershell
# Offline tests: free, no key needed (tests never call a real model)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Public cases against a running server (real model calls; --pause respects free-tier limits)
.\.venv\Scripts\python.exe evaluation\run_public_tests.py --url http://127.0.0.1:8000 --label local --pause 12

# Model-selection experiment (real model calls)
.\.venv\Scripts\python.exe evaluation\model_experiment.py --pause 8
```

On macOS or Linux use `python3` and `.venv/bin/python`.

## 17. Deploy on Render

1. Push this folder to a private GitHub repository.
2. In Render, create a **Web Service** from the repository, runtime Python 3, instance type Free.
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
   - Health check path: `/health`
3. Environment variables: `PYTHON_VERSION=3.12.10`, `MODEL_PROVIDER=gemini`, `MODEL_NAME=gemini-3.5-flash-lite`, `ALLOWED_MODELS=gemini-3.1-flash-lite`, `THINKING_LEVEL=low`, and `GEMINI_API_KEY` as a secret.
4. Deploy, then verify from outside: open the interface in a private window and run `evaluation\run_public_tests.py --url https://<your-app>.onrender.com --label deployed --pause 12`.

`render.yaml` describes the same service as a Blueprint (the key is marked as a secret to enter in the dashboard); the `Dockerfile` is another option. The app reads `$PORT`, binds `0.0.0.0` and runs one worker because memory is in-process.

## 18. Project structure

```
student-agent/
├── app/
│   ├── main.py          FastAPI app, lifespan state, logging
│   ├── api.py           routes, model allow-list, service limits, chat handoff
│   ├── arena.py         common Arena wrapper (starter)
│   ├── agent.py         bounded agent loop
│   ├── prompts.py       layered prompt template and tool catalog
│   ├── llm.py           Gemini adapter, usage and cost
│   ├── tools.py         sandbox, tools, business rules, registry, gateway
│   ├── models.py        Pydantic contracts
│   ├── memory.py        bounded chat history
│   ├── limits.py        concurrency and daily budget
│   ├── config.py        settings from environment variables
│   └── static/          index.html, app.js, style.css
├── data/sample_data.json        fictional helpdesk sandbox
├── evaluation/
│   ├── public_cases.json        16 public domain cases (A–F)
│   ├── run_public_tests.py      endpoint checks, cases, multi-turn, saved evidence
│   ├── model_experiment.py      model-selection experiment
│   └── results/                 public test results and model comparison
├── tests/                       79 offline tests
├── arena_manifest.json   .env.example   requirements.txt   render.yaml   Dockerfile   run.py
├── README.md
└── SUBMISSION.md
```

## 19. Limitations

- **In-memory state.** Chat history, chat sandboxes and the daily call counter live in memory: they reset when the server restarts, and the service must run as a single worker.
- **Free-tier quotas.** On Gemini's free tier, per-minute and per-day request limits apply. A burst of requests can produce `failed` / `model_unavailable` (the fallback model softens this); enabling billing removes most of the risk.
- **Cold starts.** A free Render instance sleeps when idle, so the first request after a pause can take about a minute.
- **Rough token estimate.** The run's token budget uses a character estimate (4 characters per token) before each call, and the provider's exact counts afterwards.
- **Grounding check.** An ID counts as grounded when its number appears in the conversation or tool results; a coincidental number could let an invented ID through. The business rules still reject IDs that do not exist.
- **Injection resistance.** For non-consequential actions, resistance comes from the model following the instruction hierarchy; the system enforces the hard boundary only for consequential tools, drafts and IDs.
- **Limited experiment.** Each model ran once per input (no repetitions), so small differences are within run-to-run variance.
- **Toy sandbox.** Twelve tickets and no real ticketing, email or payment integration. Approval handling ends at the draft outbox: a human sends outside the system.

## 20. Submission

Identification details, the repository and deployment URLs, the final commit hash and the evaluation links are in [SUBMISSION.md](SUBMISSION.md).
