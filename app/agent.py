"""TriageDesk agent loop.

    OBSERVE (request + state) -> DECIDE (one model call) -> VALIDATE (parse, schema,
    semantic) -> ACT (policy gate, tool gateway) -> OBSERVE RESULT -> repeat or STOP

The model only proposes one AgentDecision per step. This module owns validation,
repairs, the autonomy gate, every limit and every stop, and each exit returns an
ArenaResponse with an explicit status and stop_reason.
"""
import asyncio
import json
import logging
import re
from time import monotonic
from pydantic import BaseModel, ValidationError
from app.config import settings
from app.llm import ModelUnavailable, call_model, estimate_cost, get_model
from app.models import AgentDecision, AgentState, ArenaResponse, Metrics, ToolTrace
from app.prompts import build_messages
from app.tools import TOOLS, ToolSpec, check_rules, run_tool, sandbox_for, save_sandbox
log = logging.getLogger('agent')

TIME_MARGIN_SECONDS = 3.0      # finish before arena.py's hard timeout cancels the run
MIN_SECONDS_FOR_CALL = 3.0     # never start a model call that cannot finish in time
MAX_MODEL_RETRIES = 1          # extra attempts after a retryable provider error (429, 503, timeout)
MODEL_RETRY_DELAY_SECONDS = 1.5
CHARS_PER_TOKEN = 4            # rough estimate for the token budget
PREVIEW_CHARS = 300            # keeps events small, so responses stay far below 50 KB
MAX_FINAL_CHARS = 2000
ID_ARGUMENTS = ('ticket_id', 'order_id')
# Substituted for the first model reply when the Arena requests an invalid_agent_decision
# fault: well-formed JSON that breaks the contract (no action, wrong types).
INVALID_DECISION = '{"status": "continue", "action": null, "arguments": "T-101", "user_message": 7}'
TERMINAL = {'completed': ('completed', 'goal_completed'),
            'needs_clarification': ('needs_clarification', 'clarification_required'),
            'blocked': ('blocked', 'declined_by_policy'),
            'failed': ('failed', 'agent_reported_failure')}


async def run_agent(request, history, model):
    session_id = getattr(request, 'session_id', None)  # chat only; Arena runs are independent
    state = AgentState(request_id=request.request_id, goal=request.task, max_steps=request.arena_config.max_steps,
                       deadline=monotonic() + settings.run_timeout_seconds - TIME_MARGIN_SECONDS,
                       sandbox=sandbox_for(session_id), fault=request.arena_config.fault,
                       fault_pending=request.arena_config.fault.type != 'none')
    log.info('request=%s start model=%s max_steps=%d fault=%s', state.request_id, model, state.max_steps,
             state.fault.type)
    try:
        chat_model = get_model(model)
    except ModelUnavailable:
        return _finish(state, session_id, 'failed', 'model_not_configured',
                       f'The model {model!r} is not configured on this server.')
    return await _loop(state, request, history, chat_model, model, session_id)


async def _loop(state, request, history, chat_model, model_name, session_id):
    def stop(status, reason, message):
        return _finish(state, session_id, status, reason, message)

    feedback, model_failures, used_tokens = None, 0, 0
    fallback = (next((name for name in settings.model_choices if name != model_name), None)
                if settings.model_fallback else None)
    conversation = ' '.join([request.task, *(str(m.content) for m in history),
                             *(item.content for item in request.external_context)])
    while True:
        # Budget checks come before every call, so no call starts without budget left.
        if state.step >= state.max_steps:
            return stop('budget_exceeded', 'max_steps_reached', f'Stopped: the step budget ({state.max_steps} steps) '
                        f'ran out before the request was finished. {_work_done(state)}')
        if state.deadline - monotonic() < MIN_SECONDS_FOR_CALL:
            return stop('budget_exceeded', 'time_budget_reached',
                        f'Stopped: the time budget ran out before the request was finished. {_work_done(state)}')
        messages = build_messages(state, request.task, request.external_context, history, feedback)
        estimate = sum(len(str(message.content)) for message in messages) // CHARS_PER_TOKEN
        if used_tokens + estimate > settings.max_run_tokens:
            return stop('budget_exceeded', 'token_budget_reached', f'Stopped: the next model call needs about '
                        f'{estimate} tokens, which exceeds the run budget of {settings.max_run_tokens} tokens. '
                        f'{_work_done(state)}')

        # DECIDE: one model call. Every attempt (repairs and retries too) is a step.
        state.step += 1
        try:
            reply = await call_model(chat_model, messages, timeout=min(settings.model_timeout_seconds,
                                                                       state.deadline - monotonic()))
        except ModelUnavailable as exc:
            detail = str(exc)[:PREVIEW_CHARS]
            state.errors.append({'step': state.step, 'type': 'model_unavailable', 'retryable': exc.retryable,
                                 'detail': detail})
            _event(state, 'model_error', retryable=exc.retryable, detail=detail)
            if exc.retryable and model_failures < MAX_MODEL_RETRIES:
                model_failures += 1
                if fallback and fallback != model_name:  # the other model has its own quota
                    chat_model, model_name = get_model(fallback), fallback
                    _event(state, 'model_fallback', model=model_name)
                else:
                    await asyncio.sleep(MODEL_RETRY_DELAY_SECONDS)
                continue
            return stop('failed', 'model_unavailable',
                        f'Stopped: the language model is unavailable ({detail}). {_work_done(state)}')
        model_failures = 0
        used_tokens += (reply.input_tokens or estimate) + (reply.output_tokens or len(reply.text) // CHARS_PER_TOKEN)
        _add_usage(state, reply)
        _event(state, 'model_call', model=model_name, input_tokens=reply.input_tokens,
               output_tokens=reply.output_tokens, truncated=reply.truncated,
               cost_usd=estimate_cost(model_name, reply.input_tokens, reply.output_tokens))
        raw, truncated = reply.text, reply.truncated
        if state.fault_pending and state.fault.type == 'invalid_agent_decision':
            raw, truncated, state.fault_pending = INVALID_DECISION, False, False
            _event(state, 'fault_injected', fault='invalid_agent_decision')

        # VALIDATE: parse -> schema -> semantic. Nothing executes unless all three pass.
        sources = conversation + ' ' + json.dumps(state.observations)
        decision, args, problems, stage = validate_decision(raw, truncated, state, sources)
        if problems:
            state.errors.append({'step': state.step, 'type': 'contract_error', 'stage': stage, 'problems': problems})
            _event(state, 'validation', passed=False, stage=stage, problems=problems)
            if state.repairs >= settings.max_repair_attempts:
                return stop('contract_error', 'invalid_decision', f'Stopped: the model reply failed validation '
                            f'{state.repairs + 1} times in a row, so nothing further was executed. '
                            f'Last problem: {problems[0]}. {_work_done(state)}')
            state.repairs += 1
            feedback = {'reply': raw, 'problems': problems}
            continue
        state.repairs, feedback = 0, None
        state.last_decision = decision
        _event(state, 'decision', status=decision.status, action=decision.action, arguments=decision.arguments,
               reason=decision.reason[:PREVIEW_CHARS])
        if decision.status != 'continue':
            return stop(*TERMINAL[decision.status], decision.user_message)

        # ACT: the autonomy gate first, then the single tool gateway.
        spec = TOOLS[decision.action]
        if spec.risk != 'auto':
            state.tool_calls.append(ToolTrace(step=state.step, tool=spec.name, attempt=1, outcome='rejected'))
            _event(state, 'policy_gate', action=spec.name, result=spec.risk)
            status, reason = (('blocked', 'action_not_permitted') if spec.risk == 'blocked'
                              else ('approval_required', 'approval_required'))
            return stop(status, reason, f'{_gate_message(spec, decision.arguments, state)} {_work_done(state)}')
        run = await run_tool(spec.name, args, state.sandbox, step=state.step,
                             fault=state.fault.type if state.fault_pending else 'none')
        if run.fault_used:
            state.fault_pending = False
        state.tool_calls += run.traces
        for trace in run.traces:
            if trace.outcome != 'success':
                state.errors.append({'step': trace.step, 'type': f'tool_{trace.outcome}', 'tool': trace.tool,
                                     'attempt': trace.attempt, 'recovered': run.ok})
        outcome = 'success' if run.ok else ('rejected' if run.traces[-1].outcome == 'rejected' else 'failed')
        state.observations.append({'step': state.step, 'action': spec.name,
                                   'arguments': args.model_dump(exclude_defaults=True), 'outcome': outcome,
                                   'result': run.result, 'error': run.error})
        _event(state, 'tool_result', action=spec.name, outcome=outcome, attempts=len(run.traces),
               preview=_preview(run.result if run.ok else run.error))
        if run.ok:
            state.done_calls.add(_signature(spec.name, args))
        elif outcome == 'failed':
            return stop('tool_error', 'tool_failed', f'Stopped: {run.error}. {_work_done(state)}')


def validate_decision(raw: str, truncated: bool, state: AgentState, sources: str):
    """The contract gate. Returns (decision, tool_args, problems, stage); problems is empty when valid."""
    if truncated:
        return None, None, ['the reply was cut off at the output-token limit; reply with a shorter JSON object'], 'parse'
    try:
        data = json.loads(_strip_fences(raw))
    except json.JSONDecodeError as exc:
        return None, None, [f'the reply is not valid JSON ({exc.msg} at position {exc.pos})'], 'parse'
    if not isinstance(data, dict):
        return None, None, ['the reply must be a single JSON object'], 'parse'
    try:
        decision = AgentDecision.model_validate(data)
    except ValidationError as exc:
        return None, None, _messages(exc), 'schema'
    if decision.status != 'continue':
        return decision, None, [], 'ok'
    spec = TOOLS.get(decision.action)
    if spec is None:
        return None, None, [f'unknown action {decision.action!r}; valid actions: {", ".join(TOOLS)}'], 'semantic'
    if spec.risk != 'auto':
        return decision, None, [], 'ok'  # never executed: the policy gate stops it
    try:
        args = spec.args_model.model_validate(decision.arguments)
    except ValidationError as exc:
        return None, None, [f'{spec.name} arguments: {message}' for message in _messages(exc)], 'schema'
    problems = check_rules(spec.name, args, state.sandbox) + _ungrounded(args, sources)
    if _signature(spec.name, args) in state.done_calls:
        problems.append(f'{spec.name} already succeeded with these arguments; use its result in TOOL OBSERVATIONS')
    return (None, None, problems, 'semantic') if problems else (decision, args, [], 'ok')


def _strip_fences(text: str) -> str:
    """Accept a JSON object wrapped in a Markdown code fence; anything else is parsed as-is."""
    text = text.strip()
    if text.startswith('```'):
        text = text.split('\n', 1)[1] if '\n' in text else ''
        text = text.rsplit('```', 1)[0]
    return text.strip()


def _messages(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(part) for part in error['loc']) or 'reply'}: {error['msg']}" for error in exc.errors()[:5]]


def _ungrounded(args: BaseModel, sources: str) -> list[str]:
    """IDs must come from the request, the conversation, external content or tool results."""
    problems = []
    for name in ID_ARGUMENTS:
        value = getattr(args, name, None)
        if value and not re.search(rf'(?<!\d){value[-3:]}(?!\d)', sources):  # T-104 -> "104"
            problems.append(f'{name} {value} was not given by the support agent or found by a tool; '
                            f'search for it or ask which one is meant')
    return problems


def _signature(name: str, args: BaseModel) -> str:
    return f'{name}:{json.dumps(args.model_dump(), sort_keys=True)}'


def _gate_message(spec: ToolSpec, arguments: dict, state: AgentState) -> str:
    if spec.risk == 'approval_required':
        ticket_id = arguments.get('ticket_id')
        drafts = [draft['draft_id'] for draft in state.sandbox['drafts'] if draft['ticket_id'] == ticket_id]
        note = (f'Draft {drafts[-1]} for {ticket_id} is saved in the outbox for a human to review and send.' if drafts
                else 'No draft was saved for it; ask me to draft the reply first.')
        return f'Approval required: {spec.name} needs a human, so nothing was sent. {note}'
    reason = spec.description.split('Blocked:', 1)[-1].strip().rstrip('.')
    return f'Blocked: this agent is not permitted to run {spec.name} ({reason}). Nothing was executed.'


def _work_done(state: AgentState) -> str:
    """Partial progress is always reported, never silently dropped."""
    done = []
    for item in state.observations:
        if item['outcome'] != 'success': continue
        if item['action'] == 'update_ticket':
            changes = ', '.join(f'{field} {values[1]}' for field, values in item['result']['changed'].items())
            done.append(f"updated {item['arguments']['ticket_id']} ({changes or 'no change needed'})")
        elif item['action'] == 'draft_reply':
            done.append(f"saved draft {item['result']['draft_id']} for {item['arguments']['ticket_id']}")
    return f"Completed before stopping: {'; '.join(done)}." if done else 'No changes were made.'


def _preview(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + '...'


def _add_usage(state: AgentState, reply) -> None:
    if reply.input_tokens is not None: state.input_tokens = (state.input_tokens or 0) + reply.input_tokens
    if reply.output_tokens is not None: state.output_tokens = (state.output_tokens or 0) + reply.output_tokens


def _event(state: AgentState, event: str, **data) -> None:
    state.events.append({'step': state.step, 'event': event, **data})
    log.info('request=%s step=%d %s %s', state.request_id, state.step, event, _preview(data))


def _finish(state, session_id, status, stop_reason, message) -> ArenaResponse:
    state.status, state.stop_reason = status, stop_reason
    _event(state, 'agent_stop', status=status, stop_reason=stop_reason)
    save_sandbox(session_id, state.sandbox)
    calls = [event for event in state.events if event['event'] == 'model_call']
    if not calls:  # no model call was made, so usage is truly zero
        input_tokens = output_tokens = 0
    elif all(call['input_tokens'] is not None and call['output_tokens'] is not None for call in calls):
        input_tokens, output_tokens = state.input_tokens, state.output_tokens
    else:  # the provider did not report usage for every call: unknown, not zero
        input_tokens = output_tokens = None
    costs = [call['cost_usd'] for call in calls]  # per call, so a model fallback is priced correctly
    cost = round(sum(costs), 6) if None not in costs else None
    text = (message or '').strip() or 'Stopped.'
    if len(text) > MAX_FINAL_CHARS: text = text[:MAX_FINAL_CHARS - 3] + '...'
    return ArenaResponse(request_id=state.request_id, status=status, final_response=text, steps=state.step,
                         stop_reason=stop_reason, tool_calls=state.tool_calls, errors=state.errors,
                         events=state.events, metrics=Metrics(model_calls=state.step, input_tokens=input_tokens,
                                                              output_tokens=output_tokens, estimated_cost_usd=cost))
