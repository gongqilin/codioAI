from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
DATA_DIR = PROJECT_DIR / "data"
TTS_DIR = DATA_DIR / "tts"
CACHE_DIR = DATA_DIR / "cache"
ENV_PATH = BASE_DIR / ".env"

load_dotenv(ENV_PATH)

DASHSCOPE_COMPATIBLE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DASHSCOPE_HTTP_BASE_URL = "https://dashscope.aliyuncs.com/api/v1"
OPENAI_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class Settings:
    netease_base_url: str
    netease_cookie: str | None
    request_timeout_seconds: float
    llm_provider: str
    llm_model: str
    llm_api_key: str | None
    llm_base_url: str
    llm_timeout_seconds: float
    tts_provider: str
    tts_model: str
    tts_voice: str
    tts_api_key: str | None
    tts_base_url: str
    tts_public_mount: str
    tts_enabled: bool
    tts_language_type: str
    tts_dir: Path
    cache_dir: Path
    music_dataset_db_path: Path | None
    music_dataset_enabled: bool

    def ensure_directories(self) -> None:
        self.tts_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    dashscope_api_key = os.getenv("DASHSCOPE_API_KEY")
    openai_api_key = os.getenv("OPENAI_API_KEY")

    llm_api_key = os.getenv("LLM_API_KEY") or dashscope_api_key or openai_api_key
    tts_api_key = os.getenv("TTS_API_KEY") or dashscope_api_key or llm_api_key

    llm_base_url = (
        os.getenv("LLM_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or (DASHSCOPE_COMPATIBLE_BASE_URL if dashscope_api_key else OPENAI_BASE_URL)
    )
    tts_base_url = (
        os.getenv("TTS_BASE_URL")
        or (DASHSCOPE_HTTP_BASE_URL if dashscope_api_key else llm_base_url)
    )

    default_llm_provider = "openai_compatible" if dashscope_api_key else "mock"
    default_tts_provider = "dashscope_qwen_tts" if dashscope_api_key else "mock"

    settings = Settings(
        netease_base_url=os.getenv("NETEASE_BASE_URL", "http://localhost:3000").rstrip("/"),
        netease_cookie=os.getenv("NETEASE_COOKIE") or None,
        request_timeout_seconds=float(os.getenv("REQUEST_TIMEOUT_SECONDS", "60")),
        llm_provider=os.getenv("LLM_PROVIDER", default_llm_provider).strip().lower(),
        llm_model=os.getenv("LLM_MODEL", "qwen-plus"),
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url.rstrip("/"),
        llm_timeout_seconds=float(os.getenv("LLM_TIMEOUT", "60")),
        tts_provider=os.getenv("TTS_PROVIDER", default_tts_provider).strip().lower(),
        tts_model=os.getenv("TTS_MODEL", "qwen-tts"),
        tts_voice=os.getenv("TTS_VOICE", "Serena"),
        tts_api_key=tts_api_key,
        tts_base_url=tts_base_url.rstrip("/"),
        tts_public_mount=os.getenv("TTS_PUBLIC_MOUNT", "/tts"),
        tts_enabled=os.getenv("TTS_ENABLED", "true").strip().lower() not in {"0", "false", "no"},
        tts_language_type=os.getenv("TTS_LANGUAGE_TYPE", "Chinese"),
        tts_dir=TTS_DIR,
        cache_dir=CACHE_DIR,
        music_dataset_db_path=Path(os.getenv("MUSIC_DATASET_DB", "")).expanduser() if os.getenv("MUSIC_DATASET_DB") else None,
        music_dataset_enabled=os.getenv("MUSIC_DATASET_ENABLED", "true").strip().lower() not in {"0", "false", "no"},
    )
    settings.ensure_directories()
    return settings
