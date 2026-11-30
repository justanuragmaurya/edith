"""Configuration loader for EDITH (.env + config.yaml)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


ROOT_DIR = Path(__file__).resolve().parent.parent


class LLMConfig(BaseModel):
    base_url: str = "https://api.groq.com/openai/v1"
    api_key_env: str = "GROQ_API_KEY"
    model: str = "qwen/qwen3.8-27b"
    fallback_model: str = "openai/gpt-oss-120b"
    temperature: float = 0.4
    max_completion_tokens: int = 1024
    extra: dict[str, Any] = Field(default_factory=dict)

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")


class STTConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8890/v1"
    api_key: str = "local"
    model: str = "whisper-large-v3-turbo"
    language: str = "en"


class TTSConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8880/v1"
    api_key: str = "local"
    model: str = "chatterbox-turbo"
    voice: str = "alloy"


class TTSServerConfig(BaseModel):
    engine: str = "turbo"
    device: str = "auto"
    voices: dict[str, str] = Field(default_factory=lambda: {"alloy": "tts_server/voices/me_10s.wav"})


class WriterConfig(BaseModel):
    base_url: str = "https://api.groq.com/openai/v1"
    api_key_env: str = "GROQ_API_KEY"
    model: str = "openai/gpt-oss-120b"
    max_completion_tokens: int = 8000

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")


class CanvasConfig(BaseModel):
    writer: WriterConfig = Field(default_factory=WriterConfig)
    dir: str = "data/canvas"
    html_preview_interval_ms: int = 250
    html_script_hosts: list[str] = Field(
        default_factory=lambda: ["https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com"]
    )
    html_network: bool = False


class PersonaConfig(BaseModel):
    name: str = "EDITH"
    call_me: str = ""
    mode: str = "edith"
    humour: str = "more"
    paralinguistic_tags: str = "rare"
    agent_characters: bool = True


class WakewordConfig(BaseModel):
    enabled: bool = True
    model: str = "hey_edith"
    fallback_model: str = "hey_jarvis"
    threshold: float = 0.5
    follow_up_seconds: int = 8


class AudioConfig(BaseModel):
    in_sample_rate: int = 16000
    out_sample_rate: int = 24000
    mute_while_speaking: bool = True


class CoreConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    db_path: str = "data/orchestrator.db"
    agents_md: str = "AGENTS.md"
    workspaces_root: str = "~/agent-workspaces"
    max_parallel_agents: int = 4
    default_task_budget_usd: float = 2.00
    default_task_timeout_min: int = 45
    approval_timeout_sec: int = 300


class AppConfig(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    stt: STTConfig = Field(default_factory=STTConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    tts_server: TTSServerConfig = Field(default_factory=TTSServerConfig)
    canvas: CanvasConfig = Field(default_factory=CanvasConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    wakeword: WakewordConfig = Field(default_factory=WakewordConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    core: CoreConfig = Field(default_factory=CoreConfig)

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs).expanduser()
        return p if p.is_absolute() else (ROOT_DIR / p)


def load_config(config_path: str | Path | None = None, env_path: str | Path | None = None) -> AppConfig:
    """Load .env and config.yaml into an AppConfig."""
    load_dotenv(env_path or (ROOT_DIR / ".env"), override=False)
    path = Path(config_path) if config_path else (ROOT_DIR / "config.yaml")
    if not path.exists():
        return AppConfig()
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return AppConfig.model_validate(raw)
