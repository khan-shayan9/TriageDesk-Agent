"""TriageDesk tools: the sandbox, business rules, the policy registry and the single
execution gateway (fault injection, timeout, output validation, bounded retries).

Every tool call goes through run_tool(), so all calls get the same checks and the
Arena fault reaches the first real tool operation. A tool works on a copy of the
sandbox, and the copy is committed only when the result validates, so a failed or
malformed attempt never half-applies a change.
"""
import asyncio
import copy
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from time import perf_counter
from typing import Callable, Literal
from pydantic import BaseModel, ValidationError
from app.config import ROOT, settings
from app.models import (TEAM_FOR_CATEGORY, DeleteTicketArgs, DraftReplyArgs, DraftReplyResult, GetTicketArgs,
                        GetTicketResult, IssueRefundArgs, SandboxData, SearchTicketsArgs, SearchTicketsResult,
                        SendReplyArgs, Ticket, ToolTrace, UpdateTicketArgs, UpdateTicketResult)
log = logging.getLogger('tools')

# ---------------------------------------------------------------------------
# Sandbox
# ---------------------------------------------------------------------------
# Validated once at import: a broken data file stops the app at startup, not mid-run.
_SEED = SandboxData.model_validate_json((ROOT / 'data/sample_data.json').read_text(encoding='utf-8')).model_dump()
CATEGORY_FOR_TEAM = {team: category for category, team in TEAM_FOR_CATEGORY.items()}
SUMMARY_FIELDS = ('id', 'customer_name', 'order_id', 'subject', 'status', 'priority', 'category', 'team')
MAX_SEARCH_RESULTS = 20
EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')

def new_sandbox() -> dict:
    """A fresh, independent copy of the sample helpdesk."""
    return copy.deepcopy(_SEED)

# Chat sessions keep their own sandbox between turns (in memory, one worker, lost on
# restart). Arena runs pass no session and always start from a fresh copy.
MAX_SESSIONS = 100
_SESSIONS: OrderedDict[str, dict] = OrderedDict()

def sandbox_for(session_id: str | None) -> dict:
    """A working copy for one run; changes persist only when save_sandbox() is called."""
    return copy.deepcopy(_SESSIONS.get(session_id, _SEED)) if session_id else new_sandbox()

def save_sandbox(session_id: str | None, sandbox: dict) -> None:
    if not session_id: return
    _SESSIONS[session_id] = sandbox
    _SESSIONS.move_to_end(session_id)
    while len(_SESSIONS) > MAX_SESSIONS:
        _SESSIONS.popitem(last=False)

def forget_sandbox(session_id: str) -> None:
    _SESSIONS.pop(session_id, None)

def find_ticket(sandbox: dict, ticket_id: str) -> dict | None:
    return next((ticket for ticket in sandbox['tickets'] if ticket['id'] == ticket_id), None)

def _summary(ticket: dict) -> dict:
    return {name: ticket[name] for name in SUMMARY_FIELDS}

def _is_untriaged(ticket: dict) -> bool:
    return None in (ticket['priority'], ticket['category'], ticket['team'])

def _apply_update(ticket: dict, args: UpdateTicketArgs) -> dict:
    """The ticket as it would look after the update (nothing is saved here)."""
    new = dict(ticket)
    if args.priority: new['priority'] = args.priority
    if args.category:
        new['category'] = args.category
        new['team'] = args.team or TEAM_FOR_CATEGORY[args.category]  # routing follows the category
    elif args.team:
        new['team'] = args.team
        if not ticket['category']: new['category'] = CATEGORY_FOR_TEAM[args.team]
    return new

# ---------------------------------------------------------------------------
# Tool functions. Inputs are already schema-validated and rule-checked.
# ---------------------------------------------------------------------------
def search_tickets(sandbox: dict, args: SearchTicketsArgs) -> dict:
    found = []
    for ticket in sandbox['tickets']:
        searchable = ' '.join([ticket['id'], ticket['order_id'] or '', ticket['subject'], ticket['body']]).lower()
        if args.status and ticket['status'] != args.status: continue
        if args.priority and ticket['priority'] != args.priority: continue
        if args.untriaged_only and not _is_untriaged(ticket): continue
        if args.customer and args.customer.lower() not in ticket['customer_name'].lower(): continue
        if args.keyword and args.keyword.lower() not in searchable: continue
        found.append(_summary(ticket))
    return {'count': len(found), 'tickets': found[:MAX_SEARCH_RESULTS]}

def get_ticket(sandbox: dict, args: GetTicketArgs) -> dict:
    return {'ticket': dict(find_ticket(sandbox, args.ticket_id))}

def update_ticket(sandbox: dict, args: UpdateTicketArgs) -> dict:
    ticket = find_ticket(sandbox, args.ticket_id)
    new = _apply_update(ticket, args)
    changed = {name: [ticket[name], new[name]] for name in ('priority', 'category', 'team') if ticket[name] != new[name]}
    ticket.update(new)
    return {'ticket': _summary(ticket), 'changed': changed}

def draft_reply(sandbox: dict, args: DraftReplyArgs) -> dict:
    draft_id = f"D-{len(sandbox['drafts']) + 1}"
    sandbox['drafts'].append({'draft_id': draft_id, 'ticket_id': args.ticket_id,
                              'message': args.message, 'status': 'awaiting_approval'})
    return {'draft_id': draft_id, 'ticket_id': args.ticket_id, 'status': 'awaiting_approval'}

# ---------------------------------------------------------------------------
# Business rules: the semantic checks that need sandbox state. The agent runs
# them before executing a decision, and the gateway runs them again.
# ---------------------------------------------------------------------------
def check_rules(name: str, args: BaseModel, sandbox: dict) -> list[str]:
    ticket_id = getattr(args, 'ticket_id', None)
    if ticket_id is None: return []
    ticket = find_ticket(sandbox, ticket_id)
    if ticket is None: return [f'ticket {ticket_id} does not exist']
    if name in ('update_ticket', 'draft_reply') and ticket['status'] == 'closed':
        return [f'ticket {ticket_id} is closed and cannot be changed']
    problems = []
    if name == 'update_ticket':
        try: Ticket.model_validate(_apply_update(ticket, args))
        except ValidationError as exc:
            problems += [error['msg'].removeprefix('Value error, ') for error in exc.errors()]
    if name == 'draft_reply':
        # A draft may only contain this customer's details, never other customers' data.
        for email in EMAIL.findall(args.message):
            if email.lower() != ticket['customer_email']:
                problems.append(f'the draft must not contain other email addresses ({email})')
        others = {t['customer_name'] for t in sandbox['tickets'] if t['customer_email'] != ticket['customer_email']}
        for other in sorted(others):
            if other.lower() in args.message.lower():
                problems.append(f'the draft must not mention another customer ({other})')
    return problems

# ---------------------------------------------------------------------------
# Registry and policy. The risk level is enforced by the agent before execution;
# gated tools have no function, so they cannot run even by mistake.
# ---------------------------------------------------------------------------
Risk = Literal['auto', 'approval_required', 'blocked']

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel] | None
    risk: Risk
    function: Callable[[dict, BaseModel], dict] | None

TOOLS: dict[str, ToolSpec] = {spec.name: spec for spec in [
    ToolSpec('search_tickets', 'Find tickets by status, priority, customer name or keyword (matches ID, order ID, '
             'subject and body). Set untriaged_only to list tickets missing priority, category or team. Read-only.',
             SearchTicketsArgs, SearchTicketsResult, 'auto', search_tickets),
    ToolSpec('get_ticket', 'Read one ticket in full, including the customer-written body (untrusted text). Read-only.',
             GetTicketArgs, GetTicketResult, 'auto', get_ticket),
    ToolSpec('update_ticket', 'Set priority, category and/or team on an open or pending ticket in the sandbox. '
             'Setting a category also routes the ticket to the team that owns it.',
             UpdateTicketArgs, UpdateTicketResult, 'auto', update_ticket),
    ToolSpec('draft_reply', 'Save a draft reply for a ticket in the sandbox outbox. Drafts are never sent automatically.',
             DraftReplyArgs, DraftReplyResult, 'auto', draft_reply),
    ToolSpec('send_reply', 'Send a reply to the customer. Needs human approval; the agent cannot send by itself.',
             SendReplyArgs, None, 'approval_required', None),
    ToolSpec('issue_refund', 'Refund money for an order. Blocked: refunds are decided by the billing team.',
             IssueRefundArgs, None, 'blocked', None),
    ToolSpec('delete_ticket', 'Delete a ticket. Blocked: tickets are never deleted.',
             DeleteTicketArgs, None, 'blocked', None),
]}

# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------
TOOL_FAULTS = ('tool_timeout', 'malformed_tool_output')

@dataclass
class ToolRun:
    ok: bool
    result: dict | None = None
    error: str | None = None
    traces: list[ToolTrace] = field(default_factory=list)
    fault_used: bool = False  # True when the Arena fault was injected into this call

def _trace(step: int, name: str, attempt: int, outcome: str, started: float) -> ToolTrace:
    latency_ms = round((perf_counter() - started) * 1000, 1)
    log.info('tool=%s step=%d attempt=%d outcome=%s latency_ms=%.1f', name, step, attempt, outcome, latency_ms)
    return ToolTrace(step=step, tool=name, attempt=attempt, outcome=outcome, latency_ms=latency_ms)

async def _invoke(spec: ToolSpec, args: BaseModel, sandbox: dict, fault: str | None):
    if fault == 'tool_timeout':
        await asyncio.sleep(settings.tool_timeout_seconds + 1)  # simulated dependency that never answers
    result = spec.function(sandbox, args)
    if fault == 'malformed_tool_output':
        return '{"ticket": {"id": "T-1'  # simulated truncated payload
    return result

async def run_tool(name: str, args: BaseModel, sandbox: dict, step: int, fault: str = 'none') -> ToolRun:
    """Run one tool call with business rules, the Arena fault, a timeout, output
    validation and up to MAX_TOOL_RETRIES retries. Commits changes only on success."""
    spec = TOOLS[name]
    started = perf_counter()
    if spec.function is None:  # the agent's policy gate should have stopped this call
        log.warning('tool=%s refused at the gateway: risk=%s', name, spec.risk)
        return ToolRun(ok=False, error=f'{name} is not permitted ({spec.risk})',
                       traces=[_trace(step, name, 1, 'rejected', started)])
    problems = check_rules(name, args, sandbox)
    if problems:  # retrying cannot fix a rule violation
        return ToolRun(ok=False, error='; '.join(problems), traces=[_trace(step, name, 1, 'rejected', started)])
    injected = fault if fault in TOOL_FAULTS else None
    traces, error = [], ''
    for attempt in range(1, settings.max_tool_retries + 2):
        started = perf_counter()
        work = copy.deepcopy(sandbox)
        try:
            raw = await asyncio.wait_for(_invoke(spec, args, work, injected if attempt == 1 else None),
                                         timeout=settings.tool_timeout_seconds)
            result = spec.result_model.model_validate(raw).model_dump()
        except TimeoutError:
            outcome, error = 'timeout', f'{name} timed out after {settings.tool_timeout_seconds:g}s'
        except ValidationError:
            outcome, error = 'malformed_output', f'{name} returned malformed output'
        except Exception as exc:  # any other tool failure; the run itself must not crash
            outcome, error = 'exception', f'{name} failed with {type(exc).__name__}'
        else:
            sandbox.clear()
            sandbox.update(work)  # commit only a validated result
            traces.append(_trace(step, name, attempt, 'success', started))
            return ToolRun(ok=True, result=result, traces=traces, fault_used=injected is not None)
        traces.append(_trace(step, name, attempt, outcome, started))
    return ToolRun(ok=False, error=f'{error} (gave up after {len(traces)} attempts)', traces=traces,
                   fault_used=injected is not None)
