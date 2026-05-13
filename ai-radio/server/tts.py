from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from pathlib import Path
from urllib.parse import urlparse

import httpx

from httpx_client import get_shared_client
from settings import Settings, get_settings


class TTSServiceError(Exception):
    pass


class BaseTTSProvider(ABC):
    @abstractmethod
    async def synthesize(self, text: str, episode_id: int, segment_index: int) -> str | None:
        raise NotImplementedError


class MockTTSProvider(BaseTTSProvider):
    async def synthesize(self, text: str, episode_id: int, segment_index: int) -> str | None:
        return None


class OpenAICompatibleTTSProvider(BaseTTSProvider):
    def __init__(self, settings: Settings):
        if not settings.tts_api_key:
            raise TTSServiceError("TTS_API_KEY is required when TTS_PROVIDER=openai_compatible.")
        self.settings = settings

    async def synthesize(self, text: str, episode_id: int, segment_index: int) -> str | None:
        client = await get_shared_client()
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        filename = f"episode-{episode_id}-segment-{segment_index}-{digest}.mp3"
        episode_dir = self.settings.tts_dir / str(episode_id)
        episode_dir.mkdir(parents=True, exist_ok=True)
        output_path = episode_dir / filename

        if output_path.exists():
            return f"{self.settings.tts_public_mount.rstrip('/')}/{episode_id}/{filename}"

        try:
            response = await client.post(
                f"{self.settings.tts_base_url}/audio/speech",
                headers={
                    "Authorization": f"Bearer {self.settings.tts_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.tts_model,
                    "voice": self.settings.tts_voice,
                    "input": text,
                    "format": "mp3",
                },
            )
        except httpx.RequestError as exc:
            raise TTSServiceError(f"TTS request failed: {exc}") from exc
        if response.status_code >= 400:
            raise TTSServiceError(f"TTS request failed with status {response.status_code}: {response.text}")

        output_path.write_bytes(response.content)
        return f"{self.settings.tts_public_mount.rstrip('/')}/{episode_id}/{filename}"


class DashScopeQwenTTSProvider(BaseTTSProvider):
    def __init__(self, settings: Settings):
        if not settings.tts_api_key:
            raise TTSServiceError("DASHSCOPE_API_KEY or TTS_API_KEY is required when TTS_PROVIDER=dashscope_qwen_tts.")
        self.settings = settings

    def _build_output_path(self, text: str, episode_id: int, segment_index: int, suffix: str) -> Path:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        episode_dir = self.settings.tts_dir / str(episode_id)
        episode_dir.mkdir(parents=True, exist_ok=True)
        return episode_dir / f"episode-{episode_id}-segment-{segment_index}-{digest}{suffix}"

    async def synthesize(self, text: str, episode_id: int, segment_index: int) -> str | None:
        client = await get_shared_client()
        cached_wav = self._build_output_path(text, episode_id, segment_index, ".wav")
        cached_mp3 = self._build_output_path(text, episode_id, segment_index, ".mp3")
        for cached in (cached_wav, cached_mp3):
            if cached.exists():
                return f"{self.settings.tts_public_mount.rstrip('/')}/{episode_id}/{cached.name}"

        try:
            response = await client.post(
                f"{self.settings.tts_base_url}/services/aigc/multimodal-generation/generation",
                headers={
                    "Authorization": f"Bearer {self.settings.tts_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.tts_model,
                    "input": {
                        "text": text,
                        "voice": self.settings.tts_voice,
                        "language_type": self.settings.tts_language_type,
                    },
                },
            )
        except httpx.RequestError as exc:
            raise TTSServiceError(f"DashScope TTS request failed: {exc}") from exc
        if response.status_code >= 400:
            raise TTSServiceError(f"DashScope TTS request failed with status {response.status_code}: {response.text}")

        payload = response.json()
        audio = payload.get("output", {}).get("audio", {})
        remote_url = audio.get("url")
        if not remote_url:
            raise TTSServiceError("DashScope TTS response did not include output.audio.url.")

        extension = Path(urlparse(remote_url).path).suffix or ".wav"
        output_path = self._build_output_path(text, episode_id, segment_index, extension)
        try:
            audio_response = await client.get(remote_url)
            audio_response.raise_for_status()
        except httpx.RequestError as exc:
            raise TTSServiceError(f"Downloading DashScope audio failed: {exc}") from exc
        output_path.write_bytes(audio_response.content)
        return f"{self.settings.tts_public_mount.rstrip('/')}/{episode_id}/{output_path.name}"


def get_tts_provider() -> BaseTTSProvider:
    settings = get_settings()
    if not settings.tts_enabled:
        return MockTTSProvider()
    if settings.tts_provider == "openai_compatible":
        return OpenAICompatibleTTSProvider(settings)
    if settings.tts_provider == "dashscope_qwen_tts":
        return DashScopeQwenTTSProvider(settings)
    return MockTTSProvider()
