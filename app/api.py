import json
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import FileResponse
from app.arena import execute
from app.config import ROOT, settings
from app.limits import ServiceBusy
from app.models import ArenaRequest, ArenaResponse, ChatRequest
from app.tools import TOOLS, forget_sandbox
router = APIRouter()
@router.get('/')
def index(): return FileResponse(ROOT / 'app/static/index.html')
@router.get('/health')
def health():
    return {'status': 'ok', 'agent': 'TriageDesk', 'model_configured': bool(settings.model_choices)}
@router.get('/arena/manifest')
def manifest():
    data = json.loads((ROOT / 'arena_manifest.json').read_text(encoding='utf-8'))
    # Live values, so the manifest always matches what this deployment enforces.
    data['limits'] = {'max_steps': settings.max_steps, 'max_tool_retries': settings.max_tool_retries,
                      'max_repair_attempts': settings.max_repair_attempts,
                      'run_timeout_seconds': settings.run_timeout_seconds, 'max_response_bytes': 50000}
    data['tools'] = {risk: [name for name, spec in TOOLS.items() if spec.risk == risk]
                     for risk in ('auto', 'approval_required', 'blocked')}
    data['default_model'] = settings.model_name or None
    return data
@router.get('/models')
def models():
    # Only configured, allowed model IDs; keys are never exposed.
    choices = settings.model_choices or ['unconfigured']
    return {'models': choices, 'default': choices[0]}
@router.post('/arena/run', response_model=ArenaResponse)
async def arena_run(payload: ArenaRequest, request: Request):
    return await _run(request, payload, None, settings.model_name or 'unconfigured')
@router.post('/chat', response_model=ArenaResponse)
async def chat(payload: ChatRequest, request: Request):
    if payload.model not in models()['models']:
        raise HTTPException(400, 'Model is not enabled')
    busy = request.app.state.busy
    if payload.session_id in busy: raise HTTPException(409, 'This chat is already running')
    busy.add(payload.session_id)
    memory = request.app.state.memory
    try:
        result = await _run(request, payload, memory.get(payload.session_id), payload.model)
        memory.add(payload.session_id, payload.task, result.final_response)
        return result
    finally:
        busy.discard(payload.session_id)
@router.delete('/chat/{session_id}')
def reset(session_id: str, request: Request):
    if session_id in request.app.state.busy: raise HTTPException(409, 'Chat is running')
    request.app.state.memory.clear(session_id)
    forget_sandbox(session_id)  # New chat also restores the sample tickets
    return {'status': 'cleared'}

async def _run(request: Request, payload: ArenaRequest, history, model: str) -> ArenaResponse:
    """Apply the service-wide limits, then run the agent through the common Arena wrapper."""
    limiter = request.app.state.limiter
    if not limiter.daily_budget_left():
        return _refusal(payload, 'budget_exceeded', 'daily_budget_reached',
                        'The service has used its daily model-call budget. Please try again tomorrow.')
    try:
        async with limiter.slot():
            result = await execute(payload, history, model)
    except ServiceBusy:
        return _refusal(payload, 'failed', 'server_busy', 'The service is busy with other runs. Please retry shortly.')
    limiter.record(result.metrics.model_calls)
    return result

def _refusal(payload: ArenaRequest, status: str, reason: str, message: str) -> ArenaResponse:
    return ArenaResponse(request_id=payload.request_id, status=status, final_response=message, stop_reason=reason,
                         events=[{'step': 0, 'event': 'agent_stop', 'status': status, 'stop_reason': reason}])
