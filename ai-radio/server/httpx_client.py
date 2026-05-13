from __future__ import annotations

import contextlib
from typing import AsyncIterator

import httpx

from settings import get_settings


@contextlib.asynccontextmanager
async def get_async_client() -> AsyncIterator[httpx.AsyncClient]:
    settings = get_settings()
    timeout = httpx.Timeout(settings.request_timeout_seconds, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        yield client


_SHARED_CLIENT: httpx.AsyncClient | None = None


async def get_shared_client() -> httpx.AsyncClient:
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
        settings = get_settings()
        timeout = httpx.Timeout(settings.request_timeout_seconds, connect=3.0)
        _SHARED_CLIENT = httpx.AsyncClient(timeout=timeout)
    return _SHARED_CLIENT


async def close_shared_client() -> None:
    global _SHARED_CLIENT
    if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
        await _SHARED_CLIENT.aclose()
    _SHARED_CLIENT = None
