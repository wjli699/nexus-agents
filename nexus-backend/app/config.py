"""Runtime configuration, read from environment variables.

Values mirror the Postgres service in docker/docker-compose.yml. Locally you
can export them or drop them in nexus-backend/.env (gitignored); in Docker
they come from the compose `environment:` block.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Postgres (same instance n8n uses) ---
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "nexus"
    postgres_password: str = ""
    postgres_db: str = "nexus"

    # --- LLM endpoint for intent classification ---
    # Local Ollama by default; see README "Local LLM vs Claude API".
    # Reasoning models need "think": false in the body (JOURNAL.md #10).
    llm_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3.5:9b"

    # --- External APIs ---
    alpha_vantage_api_key: str = ""

    # --- Telegram ---
    # Only this Telegram user may reach POST /handle. 0 = unset, which leaves
    # the endpoint open — fine for local curl/tests, NOT for a bot that's
    # reachable from Telegram, where anyone who finds the username could
    # otherwise read and change family events, tasks and pending imports.
    telegram_owner_id: int = 0
    # From @BotFather. Empty = the native gateway (app/telegram.py, M4) stays
    # off and n8n's Telegram Trigger keeps handling updates — set this only
    # once you've done the cutover (deactivate agent-slim in n8n, the token
    # has exactly one consumer: docs in ROADMAP.md M4).
    telegram_bot_token: str = ""
    # The token is also used to *send* scheduler alerts (sendMessage doesn't
    # compete with n8n's webhook). Set this false to send with the token while
    # n8n keeps receiving: the native gateway (getUpdates + deleteWebhook)
    # then stays off.
    telegram_gateway_enabled: bool = True

    # --- Scheduler (H1) ---
    scheduler_enabled: bool = True
    # Relative to the process working directory (/app in the container).
    # Missing file = no jobs.
    schedule_file: str = "config/schedule.yaml"

    # --- App hub (H2) ---
    # Registered standalone apps; missing file = no apps. Each app's tokens
    # come from the env vars the file names (token_env / notify_token_env).
    apps_file: str = "config/apps.yaml"

    # --- Heartbeats ---
    # Stock (M2): a watchlist ticker moving at least this many percent (up or
    # down) on the day triggers an alert. Deterministic — no LLM.
    heartbeat_move_threshold_pct: float = 5.0
    # Family (M3): the morning digest covers events/tasks from today through
    # today + this many days (plus any overdue tasks). 1 = today + tomorrow.
    family_digest_lookahead_days: int = 1

    @property
    def database_url(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
