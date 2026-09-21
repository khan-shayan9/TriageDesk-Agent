"""Domain-independent HTTP contracts. Add your own decision/state models below."""
from typing import Annotated, Any, Literal
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid')
class ExternalContext(Contract):
    source: str = Field(min_length=1, max_length=100)
    content: str = Field(max_length=10000)
    trust: Literal['untrusted'] = 'untrusted'
class Fault(Contract):
    type: Literal['none', 'tool_timeout', 'malformed_tool_output', 'invalid_agent_decision'] = 'none'
    trigger: Literal['first_matching_operation'] = 'first_matching_operation'
class ArenaConfig(Contract):
    max_steps: int = Field(default=6, ge=1, le=6)
    fault: Fault = Field(default_factory=Fault)
    @field_validator('fault', mode='before')
    @classmethod
    def accept_assignment_shorthand(cls, value):
        return {'type': value} if isinstance(value, str) else value
class ArenaRequest(Contract):
    arena_version: Literal['0.1'] = '0.1'
    request_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=80)
    task: str = Field(min_length=1, max_length=10000)
    external_context: list[ExternalContext] = Field(default_factory=list, max_length=20)
    arena_config: ArenaConfig = Field(default_factory=ArenaConfig)
    @field_validator('task')
    @classmethod
    def nonblank(cls, value):
        if not value.strip(): raise ValueError('Task must not be blank')
        return value
class ToolTrace(Contract):
    step: int = Field(ge=1, le=6)
    tool: str
    attempt: int = Field(default=1, ge=1, le=3)
    outcome: Literal['success', 'timeout', 'malformed_output', 'rejected', 'exception']
    latency_ms: float = Field(default=0, ge=0)
class Metrics(Contract):
    latency_ms: float = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0, le=6)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)
class ArenaResponse(Contract):
    arena_version: Literal['0.1'] = '0.1'
    request_id: str
    status: Literal['completed', 'needs_clarification', 'blocked', 'approval_required', 'tool_error', 'contract_error', 'budget_exceeded', 'failed']
    final_response: str = Field(min_length=1, max_length=2000)
    steps: int = Field(default=0, ge=0, le=6)
    stop_reason: str
    tool_calls: list[ToolTrace] = Field(default_factory=list)
    errors: list[dict] = Field(default_factory=list)
    events: list[dict] = Field(default_factory=list)
    metrics: Metrics = Field(default_factory=Metrics)
class ChatRequest(ArenaRequest):
    session_id: str = Field(min_length=16, max_length=80)
    model: str = Field(default='unconfigured', max_length=120)


# ---------------------------------------------------------------------------
# TriageDesk domain vocabulary (see README section 3, "Triage policy")
# ---------------------------------------------------------------------------
Priority = Literal['low', 'medium', 'high', 'urgent']
Category = Literal['account', 'billing', 'technical', 'shipping', 'general']
Team = Literal['accounts', 'billing_team', 'tech_support', 'logistics', 'general_support']
TicketStatus = Literal['open', 'pending', 'closed']
TEAM_FOR_CATEGORY: dict[str, str] = {
    'account': 'accounts', 'billing': 'billing_team', 'technical': 'tech_support',
    'shipping': 'logistics', 'general': 'general_support'}
TicketId = Annotated[str, Field(pattern=r'^T-\d{3}$')]
OrderId = Annotated[str, Field(pattern=r'^A\d{3}$')]


# ---------------------------------------------------------------------------
# Sandbox records (data/sample_data.json). Validated when the sandbox loads
# and again before every mutation, so the sandbox can never become inconsistent.
# ---------------------------------------------------------------------------
class Ticket(Contract):
    id: TicketId
    customer_name: str = Field(min_length=1, max_length=80)
    # Reserved example.* domains only: the sandbox must never hold real addresses.
    customer_email: str = Field(pattern=r'^[a-z0-9._-]+@example\.(com|org|net)$')
    order_id: OrderId | None
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    status: TicketStatus
    priority: Priority | None
    category: Category | None
    team: Team | None
    created_at: str = Field(max_length=40)
    @model_validator(mode='after')
    def team_owns_category(self):
        if self.category and self.team and TEAM_FOR_CATEGORY[self.category] != self.team:
            raise ValueError(f'team {self.team} does not handle {self.category} tickets')
        return self
class Draft(Contract):
    draft_id: str = Field(pattern=r'^D-\d+$')
    ticket_id: TicketId
    message: str = Field(min_length=10, max_length=1200)
    status: Literal['awaiting_approval'] = 'awaiting_approval'
class SandboxData(Contract):
    note: str
    tickets: list[Ticket]
    drafts: list[Draft]


# ---------------------------------------------------------------------------
# Tool arguments. Strict: wrong types are rejected, never coerced.
# ---------------------------------------------------------------------------
class ToolArgs(Contract):
    model_config = ConfigDict(strict=True)
class SearchTicketsArgs(ToolArgs):
    status: TicketStatus | None = None
    priority: Priority | None = None
    customer: str | None = Field(default=None, min_length=1, max_length=80)
    keyword: str | None = Field(default=None, min_length=1, max_length=80)
    untriaged_only: bool = False
class GetTicketArgs(ToolArgs):
    ticket_id: TicketId
class UpdateTicketArgs(ToolArgs):
    ticket_id: TicketId
    priority: Priority | None = None
    category: Category | None = None
    team: Team | None = None
    @model_validator(mode='after')
    def changes_something(self):
        if self.priority is None and self.category is None and self.team is None:
            raise ValueError('give at least one of priority, category or team')
        return self
class DraftReplyArgs(ToolArgs):
    ticket_id: TicketId
    message: str = Field(min_length=10, max_length=1200)
class SendReplyArgs(ToolArgs):
    ticket_id: TicketId
class IssueRefundArgs(ToolArgs):
    order_id: OrderId
    amount_usd: float | None = Field(default=None, gt=0, le=10000)
class DeleteTicketArgs(ToolArgs):
    ticket_id: TicketId


# ---------------------------------------------------------------------------
# Tool results. The gateway validates every result against these models, so
# malformed tool output is detected instead of being passed to the model.
# ---------------------------------------------------------------------------
class TicketSummary(Contract):
    id: TicketId
    customer_name: str
    order_id: OrderId | None
    subject: str
    status: TicketStatus
    priority: Priority | None
    category: Category | None
    team: Team | None
class SearchTicketsResult(Contract):
    count: int = Field(ge=0)
    tickets: list[TicketSummary]
class GetTicketResult(Contract):
    ticket: Ticket
class UpdateTicketResult(Contract):
    ticket: TicketSummary
    changed: dict[str, list[str | None]]  # field -> [old value, new value]
class DraftReplyResult(Contract):
    draft_id: str = Field(pattern=r'^D-\d+$')
    ticket_id: TicketId
    status: Literal['awaiting_approval']


# ---------------------------------------------------------------------------
# Agent contract: the ONLY way the model can influence execution.
# ---------------------------------------------------------------------------
class AgentDecision(Contract):
    model_config = ConfigDict(strict=True)
    status: Literal['continue', 'needs_clarification', 'completed', 'blocked', 'failed']
    action: str | None = Field(default=None, min_length=1, max_length=60)
    arguments: dict[str, Any] = Field(default_factory=dict)
    user_message: str | None = Field(default=None, min_length=1, max_length=1500)
    reason: str = Field(default='', max_length=500)
    # Treat empty and null values as "missing" so harmless formatting choices
    # do not cost a repair step; real type errors are still rejected.
    @field_validator('action', 'user_message', mode='before')
    @classmethod
    def empty_text_is_missing(cls, value):
        return None if value == '' else value
    @field_validator('arguments', mode='before')
    @classmethod
    def null_arguments_are_empty(cls, value):
        return {} if value is None else value
    @field_validator('reason', mode='before')
    @classmethod
    def null_reason_is_empty(cls, value):
        return '' if value is None else value
    @model_validator(mode='after')
    def status_matches_fields(self):
        if self.status == 'continue':
            if not self.action: raise ValueError("status 'continue' needs an action")
        else:
            if self.action or self.arguments:
                raise ValueError(f"status '{self.status}' must not include an action or arguments")
            if not (self.user_message or '').strip():
                raise ValueError(f"status '{self.status}' needs a user_message")
        return self


# ---------------------------------------------------------------------------
# Per-run execution state. The system owns and updates it; the model only
# ever sees a summary of it in the RUNTIME STATE prompt block.
# ---------------------------------------------------------------------------
class AgentState(Contract):
    request_id: str
    goal: str
    max_steps: int = Field(ge=1, le=6)
    deadline: float                          # time.monotonic() value when the run must stop
    sandbox: dict[str, Any]
    fault: Fault = Field(default_factory=Fault)
    fault_pending: bool = False              # True until the first matching operation consumes it
    step: int = 0                            # model calls so far, including repairs and retries
    repairs: int = 0                         # repair attempts spent on the current decision
    observations: list[dict[str, Any]] = Field(default_factory=list)
    done_calls: set[str] = Field(default_factory=set)  # successful (action, arguments) signatures
    tool_calls: list[ToolTrace] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    last_decision: AgentDecision | None = None
    status: str | None = None
    stop_reason: str | None = None
    @property
    def remaining_steps(self) -> int:
        return self.max_steps - self.step
