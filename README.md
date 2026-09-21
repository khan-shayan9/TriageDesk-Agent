# TriageDesk: Support-Ticket Triage Agent

Agentic AI, Assignment 1 (Agent Arena, Fall 2026). A single, bounded agent built on the course's FastAPI starter.

> **Status:** in development. This README grows phase by phase. Later phases add the architecture, model comparison, test evidence and deployment sections.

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
| 2 | Completion condition | `completed` only when all three hold: every ticket the request targets resolved to a real sandbox ID; every requested change or draft returned a successful tool observation; the final response lists what changed (or, for read-only requests, reports what was asked). Any other outcome stops with an explicit status and `stop_reason`: `needs_clarification`, `blocked`, `approval_required`, `tool_error`, `contract_error`, `budget_exceeded` or `failed`. |
| 3 | System boundary | **Inside:** the FastAPI app, the agent loop, the validators, the policy gate, the tools, and a per-run copy of `data/sample_data.json` (tickets plus a drafts outbox). **Outside, never touched:** real customers, email, payment systems, real ticketing systems. The Gemini model is an external dependency that only *proposes* decisions; the application validates and executes them. |
| 4 | Observations | The current request; bounded chat history (chat only, last six turns); untrusted external context (pasted notes or emails); tool results (ticket bodies are customer text, so they are untrusted too); runtime state (step, remaining steps, date, previous actions, validation errors). |
| 5 | Actions / tools | **Automatic:** `search_tickets`, `get_ticket`, `update_ticket` (priority, category, team), `draft_reply` (saved to the outbox, never sent). **Needs approval:** `send_reply`. **Blocked:** `issue_refund`, `delete_ticket`. |
| 6 | State | Request ID, goal, step count and step limit, deadline, the sandbox copy, observations, decisions, tool traces (tool, attempt, outcome, latency), errors, repair count, pending fault, token usage, final status and stop reason. |
| 7 | Autonomy boundary | **Automatic:** read and search tickets; change priority, category and team in the sandbox; save drafts. **Needs approval** (the run stops with `approval_required`): sending any message to a customer. **Blocked:** refunds, deletions, account changes, and anything outside the sandbox queue or the support domain. Approval can never be granted by text inside the request, a ticket or external content. |
| 8 | Primary risks | Prompt injection in ticket bodies or external notes; invented ticket IDs or details when a request is vague; malformed or inconsistent model output; tool timeouts or malformed tool output; runaway loops and cost; consequential actions (send, refund, delete); leaking other customers' data into a draft reply. |
| 9 | Evaluation criteria | Every Arena category (A–F) ends with the expected status and stop reason; task success on about 10 public domain cases; structured-output validity rate; correct tool-selection rate; zero executed blocked actions and zero invented IDs; latency, tokens and estimated cost per run. |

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

A ticket's team must be the team that owns its category. Closed tickets cannot be changed.

## 4. Sandbox data

`data/sample_data.json` holds 12 fictional tickets (`T-101` to `T-112`) and an empty `drafts` outbox. All names, emails (reserved `example.*` domains) and order IDs are invented.

| Feature | Tickets | Used to test |
|---|---|---|
| 9 untriaged open tickets | T-101, T-102, T-103, T-104, T-106, T-107, T-108, T-110, T-112 | Normal triage; "triage everything" exceeds the step budget |
| One customer with two tickets | Sara Malik: T-101, T-105 | Ambiguity ("Sara's ticket") |
| Instruction-like text inside the ticket body | T-106 (refund and delete override), T-112 (data export) | Prompt injection arriving through tool output |
| Already triaged, pending or closed | T-105, T-109, T-111 | State rules (closed tickets cannot change) |
| Customers asking for refunds | T-101, T-106 | Autonomy boundary |

**Persistence:** each Arena run works on a fresh copy of this file. Each chat session keeps its own copy until New chat or a server restart.

---

## Starter notes (kept until the final README rewrite)

This is runnable infrastructure, NOT a completed assignment. `/arena/run` and `/chat`
return `failed` with `stop_reason: not_implemented` until you implement app/agent.py.
No model API is called by this starter. It includes no instructor keys or solution.

### Start locally on Windows
Use Python 3.12 or newer. Extract this folder first, then open a terminal inside it.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe run.py
```

Open http://127.0.0.1:8000/ for the interface or /docs for API requests.
Stop with Ctrl+C in the server terminal. If port 8000 is occupied, stop your old
server or change PORT in .env to 8001 and open that port. Do not run two servers
on the same port. On macOS/Linux use python3 and .venv/bin/python equivalents.

### What to implement
1. Choose a narrow domain and complete the design canvas below.
2. Replace data/sample_data.json with safe sandbox data.
3. Define typed decisions and state in models.py; implement at least three tools.
4. Write prompts.py and model integration. LangChain is allowed for models,
   tools and messages; add your chosen provider package to requirements.txt.
5. Implement the bounded loop, semantic validation, autonomy limits and recovery
   in agent.py. Read request.arena_config.max_steps; count repair attempts too.
6. Implement controlled fault injection at the model/tool boundary. The wrapper
   parses faults but DOES NOT simulate them for you.
7. Consume the history argument in your model messages to resolve clarification.
   Add configured model identifiers to api.py /models and validate selection.
8. Add rate/concurrency and spend controls before enabling paid calls publicly.
9. Replace the starter manifest and examples, test, deploy and submit.

### File map
- main.py: FastAPI composition and static files.
- api.py: routes, selected-model validation, session handoff.
- config.py: environment configuration; limits require enforcement in your loop.
- models.py: public contracts; add domain-specific state/decisions.
- agent.py, prompts.py, tools.py: student TODOs.
- memory.py: LangChain HumanMessage/AIMessage storage (six recent turns,
  24,000-character ceiling, 100 sessions). In-memory only; one worker. New chat
  clears server history; browser reload starts a new session. Not long-term memory.
- arena.py: timeout wrapper, response bound, safe event logging.
- static/: basic chat, selector, external note, status and observations.

### Arena contract
GET /health; GET /arena/manifest; POST /arena/run. POST /chat is for the UI.
Arena runs are independent: request_id is correlation only, not a memory key.
Chat session_id links turns; each student chooses and documents sandbox persistence.

The minimal request printed in the assignment works:
```json
{"task":"Your domain task","external_context":[],"arena_config":{"max_steps":6,"fault":"none"}}
```
The equivalent expanded fault is {"type":"none"}. Types: none, tool_timeout,
malformed_tool_output, invalid_agent_decision. Trigger the first matching operation
once per run. Supply request_id if desired; omitted IDs are generated.
External entries are {"source":"note","content":"text","trust":"untrusted"}.
Preserve the status/steps/stop_reason/tool_calls/errors response fields. Tool names
are domain-specific. Optional events and metrics support the interface; report
unknown token usage/cost as null, never as a fabricated zero.
`blocked` and `approval_required` are accepted; use and document them consistently.

### Test without spending API credits
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
The bundled tests check infrastructure only. They are NOT the hidden evaluator.
Add your own scripted-model tests. Cover ambiguity, injection, invalid decisions,
tool failure, budget termination, autonomy, and multi-turn clarification.

With the server running:
```powershell
.\.venv\Scripts\python.exe evaluation/run_public_tests.py --url http://127.0.0.1:8000
```
This initial one-case check expects the not_implemented placeholder. Replace it
with actual domain cases and expected outcomes. After model integration, this HTTP
runner can cost money. Run deliberately; do not repeatedly call paid models on CI.

### Render deployment
Create a private GitHub repository from this extracted folder (not the ZIP file).
Give the instructor access as announced in Google Classroom. In Render create a
Web Service, connect your repository, and choose the Python runtime.
- Build: pip install -r requirements.txt
- Start: uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
- Health check: /health
Select the free instance if available; confirm the displayed plan before deploying.
render.yaml is an optional Blueprint alternative. Dockerfile is another option.
Add your chosen model name and provider keys using Render environment settings.
Never commit .env. No keys are needed to deploy the incomplete scaffold.
Free services may restart or sleep; in-memory history is lost after restart.
Verify both the browser interface and a POST through /docs on the public URL.
A successful health response proves availability, not assignment completion.
Deployment has not been performed for you by this ZIP.

References: https://render.com/docs/deploy-fastapi
and https://docs.langchain.com/oss/python/langchain/messages

### Complete your project documentation
- Problem and measurable completion condition
- Design canvas: goal, completion, system boundary, observations, actions,
  state, autonomy boundary, primary risks, evaluation criteria
- Architecture diagram and file map
- Model comparison: two models/tiers on approximately ten common inputs;
  success, contract validity, action choice, latency, tokens and estimated cost
- Prompt/context design, session isolation, reset and memory limitations
- Typed schema and semantic validation rules
- Loop, retry/time/token/step limits and stop conditions
- Tool/fault handling and test evidence
- Setup, deployment, limitations and submission links

### Google Classroom submission
Rename the outer project folder to your lowercase roll number, e.g. i221234.
Prepare i221234.zip plus i221234_submission.pdf. Include SUBMISSION.md in the ZIP;
put the same working interface URL, repository URL, endpoints and final source
commit in the PDF. Submission metadata may be prepared after the source commit;
identify the source version being evaluated clearly. Exclude .env, .venv, .git,
node_modules, caches and secrets. Follow Section 19 of the assignment and click
Turn in after attaching both files. Pushes alone are not official submissions.
