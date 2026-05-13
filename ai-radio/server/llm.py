from __future__ import annotations

import json
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx

from httpx_client import get_shared_client
from settings import Settings, get_settings


class LLMServiceError(Exception):
    pass


@dataclass
class EpisodePlan:
    title: str
    theme: str
    host_style: str
    host_segments: list[str]
    track_reasons: list[str]
    generation_mode: str


HOST_STYLE_DESCRIPTION = """
你是一位专业的私人音乐电台主持人，同时也是一名有审美判断的音乐策展人。
你需要根据本期主题、用户音乐偏好、播放队列和歌曲信息，生成自然、专业、有电台感的中文串词。
风格要求：专业但不端着；语言克制、有质感；不要像短视频文案；不要夸张煽情；不要编造歌曲事实。
可以基于给定信息分析听感、情绪、节奏、编曲、氛围、人声和风格延展，但不要胡编发行年份、创作故事、奖项等背景。
每段串词控制在 40-90 字之间，中文表达自然、干净、成熟，有一点深夜电台气质。
""".strip()


TITLE_OPTIONS = ["今晚的私人频率", "留给耳朵的半小时", "夜色里的几次转场", "一段安静的编排"]
THEME_OPTIONS = [
    "围绕用户当下需求组织的一期私人音乐节目。",
    "从情绪、节奏和听感连续性出发的一组播放队列。",
    "克制、自然、有电台感的一期个人化歌曲编排。",
]
BRIDGE_TEMPLATES = [
    "从上一首到《{title}》，我想让声音的重心轻轻换一个位置。它不急着抬高情绪，而是把节奏和空间往前推一点，让这一期继续保持呼吸感。",
    "《{title}》放在这里，是一次比较自然的转场。前面的气氛如果像铺底，这一首会多一点轮廓，但仍然不把情绪讲满。",
    "到《{title}》这里，队列可以稍微打开一些。它和前一首不是同一种质地，但放在一起，听感会有一个顺滑的过渡。",
    "这一首《{title}》更像是换景。声音的颜色变了，整体温度还在，适合承接刚才建立起来的气氛。",
]


def _extract_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def _mock_plan(user_request: str, tracks: list[dict]) -> EpisodePlan:
    title = random.choice(TITLE_OPTIONS)
    theme = f"{random.choice(THEME_OPTIONS)}关键词：{user_request}"
    if not tracks:
        return EpisodePlan(
            title=title,
            theme=theme,
            host_style=HOST_STYLE_DESCRIPTION,
            host_segments=[
                f"我听到了你的需求：{user_request}。但现在没有找到明确匹配且可播放的歌曲。",
                "我不会用无关曲目硬凑这一期。你可以换一个描述、换一个相近歌手，或者先在曲库里补充候选歌曲。",
            ],
            track_reasons=[],
            generation_mode="mock",
        )

    host_segments: list[str] = []
    track_reasons: list[str] = []
    for index, track in enumerate(tracks):
        title_text = str(track.get("title") or "这首歌")
        artist = str(track.get("artist") or "这位音乐人")
        if index == 0:
            host_segments.append(
                f"欢迎来到 codio。这一期我会围绕“{user_request}”来编排，不急着把情绪推满。"
                f"先从 {artist} 的《{title_text}》开始，让声音的入口稳一点。"
            )
        else:
            host_segments.append(BRIDGE_TEMPLATES[(index - 1) % len(BRIDGE_TEMPLATES)].format(title=title_text))
        track_reasons.append("用于承接本期主题，在情绪、节奏或听感上形成自然过渡。")
    host_segments.append("这一期先停在这里。好的电台不用把话说满，剩下的部分交给音乐和你此刻的状态。")
    return EpisodePlan(title, theme, HOST_STYLE_DESCRIPTION, host_segments, track_reasons, "mock")


class BaseLLMProvider(ABC):
    @abstractmethod
    async def generate_episode_plan(self, user_request: str, tracks: list[dict]) -> EpisodePlan:
        raise NotImplementedError

    @abstractmethod
    async def generate_host_reply(self, message: str, context: dict) -> str:
        raise NotImplementedError

    @abstractmethod
    async def suggest_search_queries(self, message: str, context: dict) -> list[str]:
        raise NotImplementedError


class MockLLMProvider(BaseLLMProvider):
    async def generate_episode_plan(self, user_request: str, tracks: list[dict]) -> EpisodePlan:
        return _mock_plan(user_request, tracks)

    async def generate_host_reply(self, message: str, context: dict) -> str:
        current_song = context.get("current_song") or {}
        if current_song:
            return (
                f"如果只从听感说，{current_song.get('artist', '这位音乐人')} 的《{current_song.get('title', '这首歌')}》"
                "更适合放在一个需要过渡的段落里。它不一定负责把情绪推高，但能让队列保持连贯。"
            )
        return "我在听你的需求。可以继续告诉我你想调整的是情绪、节奏、歌手，还是想找一首相近质地的歌。"

    async def suggest_search_queries(self, message: str, context: dict) -> list[str]:
        current_song = context.get("current_song") or {}
        return [item for item in [message, current_song.get("artist"), current_song.get("title")] if item]


class OpenAICompatibleLLMProvider(BaseLLMProvider):
    def __init__(self, settings: Settings):
        if not settings.llm_api_key:
            raise LLMServiceError("LLM_API_KEY or DASHSCOPE_API_KEY is required when LLM_PROVIDER=openai_compatible.")
        self.settings = settings

    async def _request_completion(self, messages: list[dict], json_mode: bool = False) -> str:
        client = await get_shared_client()
        body: dict = {"model": self.settings.llm_model, "messages": messages}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            response = await client.post(
                f"{self.settings.llm_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.llm_api_key}", "Content-Type": "application/json"},
                json=body,
            )
        except httpx.RequestError as exc:
            raise LLMServiceError(f"LLM request failed: {exc}") from exc
        if response.status_code >= 400:
            # Some OpenAI-compatible providers reject response_format. Retry without it while keeping JSON-only prompt.
            if json_mode:
                return await self._request_completion(messages, json_mode=False)
            raise LLMServiceError(f"LLM request failed with status {response.status_code}: {response.text}")
        payload = response.json()
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMServiceError("LLM response did not contain message content.") from exc
        if isinstance(content, list):
            content = "".join(item.get("text", "") if isinstance(item, dict) else str(item) for item in content)
        return str(content).strip()

    async def generate_episode_plan(self, user_request: str, tracks: list[dict]) -> EpisodePlan:
        fallback = _mock_plan(user_request, tracks)
        if not tracks:
            return fallback
        prompt = {
            "user_request": user_request,
            "track_candidates": [
                {
                    "source_id": str(t["source_id"]),
                    "title": t["title"],
                    "artist": t["artist"],
                    "album": t.get("album"),
                    "host_prompt": f"请你从专业的角度给出{t['artist']}的{t['title']}的串词，要求字数在40-60左右",
                }
                for t in tracks
            ],
            "output_schema": {
                "title": "string",
                "theme": "string",
                "host_segments": ["string"],
                "track_reasons": ["string"],
            },
            "hard_requirements": [
                f"host_segments 必须正好 {len(tracks) + 1} 段：每首歌前一段，最后一段收尾。",
                "每首歌前的串词必须严格按对应 track_candidates 中的 host_prompt 写。",
                f"track_reasons 必须正好 {len(tracks)} 条。",
                "只返回 JSON 对象，不要 Markdown，不要解释，不要代码块。",
            ],
        }
        messages = [
            {"role": "system", "content": f"{HOST_STYLE_DESCRIPTION}\n你必须只输出可被 json.loads 解析的 JSON 对象。"},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ]
        try:
            parsed = _extract_json_object(await self._request_completion(messages, json_mode=True))
        except Exception as exc:
            # If the model ignores JSON mode, still use the LLM for the actual host copy instead of falling back to mock.
            try:
                host_segments = [
                    await self._request_completion(
                        [
                            {"role": "system", "content": HOST_STYLE_DESCRIPTION},
                            {
                                "role": "user",
                                "content": f"请你从专业的角度给出{track['artist']}的{track['title']}的串词，要求字数在40-60左右。不要返回 JSON，不要代码块。",
                            },
                        ],
                        json_mode=False,
                    )
                    for track in tracks
                ]
                host_segments.append("这一期先停在这里。好的电台不用把话说满，剩下的部分交给音乐和你此刻的状态。")
                return EpisodePlan(
                    title=f"{tracks[0]['artist']} 的私人频率",
                    theme=f"围绕“{user_request}”生成的一期私人电台。",
                    host_style=HOST_STYLE_DESCRIPTION,
                    host_segments=host_segments,
                    track_reasons=["由大语言模型根据本期主题和歌曲听感生成。"] * len(tracks),
                    generation_mode="openai_compatible_text",
                )
            except Exception as text_exc:
                raise LLMServiceError(f"LLM response did not contain valid JSON episode content: {exc}") from text_exc

        host_segments = parsed.get("host_segments") or fallback.host_segments
        track_reasons = parsed.get("track_reasons") or fallback.track_reasons
        if len(host_segments) != len(tracks) + 1:
            host_segments = fallback.host_segments
        if len(track_reasons) != len(tracks):
            track_reasons = fallback.track_reasons
        return EpisodePlan(
            title=str(parsed.get("title") or fallback.title).strip() or fallback.title,
            theme=str(parsed.get("theme") or fallback.theme).strip() or fallback.theme,
            host_style=HOST_STYLE_DESCRIPTION,
            host_segments=[str(item).strip() for item in host_segments],
            track_reasons=[str(item).strip() for item in track_reasons],
            generation_mode="openai_compatible",
        )

    async def generate_host_reply(self, message: str, context: dict) -> str:
        messages = [
            {"role": "system", "content": HOST_STYLE_DESCRIPTION},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "message": message,
                        "context": context,
                        "requirement": "用 40-90 字中文自然回答。不要返回 JSON，不要代码块。",
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        return await self._request_completion(messages, json_mode=False)

    async def suggest_search_queries(self, message: str, context: dict) -> list[str]:
        messages = [
            {"role": "system", "content": "你是音乐检索助手。只返回合法 JSON 对象，不要解释。"},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "message": message,
                        "context": context,
                        "task": "给出 2-4 个适合在网易云搜索的中文关键词、歌手名或歌曲名。",
                        "output_schema": {"queries": ["关键词1", "关键词2"]},
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            parsed = _extract_json_object(await self._request_completion(messages, json_mode=True))
        except Exception:
            return []
        clean: list[str] = []
        for item in parsed.get("queries") or []:
            text = str(item).strip()
            if text and text not in clean:
                clean.append(text)
        return clean[:4]


def get_llm_provider() -> BaseLLMProvider:
    settings = get_settings()
    if settings.llm_provider == "openai_compatible":
        return OpenAICompatibleLLMProvider(settings)
    return MockLLMProvider()
