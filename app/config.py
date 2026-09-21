from pathlib import Path
from typing import Literal
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
ROOT = Path(__file__).resolve().parent.parent
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', extra='ignore')
    host: str = '127.0.0.1'
    port: int = 8000
    log_level: Literal['DEBUG', 'INFO', 'WARNING', 'ERROR'] = 'INFO'
    # Model provider. Keys come only from the environment (.env locally, host secrets when deployed).
    model_provider: str = 'unconfigured'
    model_name: str = ''
    allowed_models: str = ''  # comma-separated extra model IDs for the UI selector
    gemini_api_key: SecretStr = SecretStr('')
    # Gemini 3 models "think" before answering; thinking tokens are billed and count
    # toward MAX_OUTPUT_TOKENS. An empty value keeps the model's own default.
    thinking_level: Literal['', 'minimal', 'low', 'medium', 'high'] = 'low'
    # After a retryable model error (429, 503, timeout) the single retry goes to the other
    # allowed model, which has its own quota. Disabled when measuring one model alone.
    model_fallback: bool = True
    # Per-run limits, enforced by the agent loop.
    max_steps: int = Field(default=6, ge=1, le=6)
    max_tool_retries: int = Field(default=2, ge=0, le=2)
    max_repair_attempts: int = Field(default=2, ge=0, le=2)
    max_output_tokens: int = Field(default=2048, ge=256, le=8192)  # includes thinking tokens
    max_run_tokens: int = Field(default=40000, ge=1000)
    run_timeout_seconds: float = Field(default=40, gt=0, le=40)
    model_timeout_seconds: float = Field(default=15, gt=0, le=30)
    tool_timeout_seconds: float = Field(default=2, gt=0, le=10)
    # Chat memory bounds: recent user/assistant messages kept per session.
    history_max_messages: int = Field(default=12, ge=2, le=40, multiple_of=2)
    history_max_chars: int = Field(default=24000, ge=1000, le=100000)
    # Service-wide spend and abuse controls.
    max_concurrent_runs: int = Field(default=4, ge=1, le=16)
    daily_model_call_limit: int = Field(default=2000, ge=1)
    @property
    def model_choices(self) -> list[str]:
        """Models the UI may select, default first. Empty until Gemini is fully configured."""
        configured = (self.model_provider.strip().lower() == 'gemini' and self.model_name.strip()
                      and self.gemini_api_key.get_secret_value().strip())
        if not configured: return []
        extra = [name.strip() for name in self.allowed_models.split(',') if name.strip()]
        return list(dict.fromkeys([self.model_name.strip(), *extra]))
settings = Settings()
