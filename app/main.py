import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.api import router
from app.config import ROOT, settings
from app.limits import RunLimiter
from app.memory import Memory
# Observability: one log line per model call, decision, validation, tool attempt and stop.
logging.basicConfig(level=settings.log_level, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logging.getLogger('httpx').setLevel(logging.WARNING)         # per-request lines are noise here
logging.getLogger('google_genai').setLevel(logging.ERROR)    # SDK advisory messages
@asynccontextmanager
async def lifespan(app):
    app.state.memory = Memory()
    app.state.busy = set()
    app.state.limiter = RunLimiter(settings.max_concurrent_runs, settings.daily_model_call_limit)
    yield
app = FastAPI(title='TriageDesk Agent', lifespan=lifespan,
              description='Bounded support-ticket triage agent for the Agent Arena (Agentic AI, Assignment 1).')
app.include_router(router)
app.mount('/static', StaticFiles(directory=ROOT / 'app/static'), name='static')
