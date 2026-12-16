"""``amiyabot.network.httpRequests`` 兼容垫片（纯标准库 ``urllib`` + ``asyncio.to_thread``）。"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass
class HttpResponse:
    text: str = ""
    json: Any = None
    status: int = 200
    response: Any = None


def _sync_request(
    method: str,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> HttpResponse:
    req = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        text = raw.decode("utf-8", errors="replace")
        parsed: Any = None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        return HttpResponse(text=text, json=parsed, status=int(getattr(resp, "status", 200)))


class _HttpRequests:
    async def get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        ignore_error: bool = False,
        timeout: float = 15.0,
        **kwargs: Any,
    ) -> HttpResponse | None:
        try:
            return await asyncio.to_thread(_sync_request, "GET", url, headers=headers, timeout=timeout)
        except Exception:
            if ignore_error:
                return None
            raise

    async def post(
        self,
        url: str,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        ignore_error: bool = False,
        timeout: float = 15.0,
        **kwargs: Any,
    ) -> HttpResponse | None:
        hdrs = dict(headers or {})
        body: bytes | None = None
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        elif isinstance(payload, bytes):
            body = payload
        try:
            return await asyncio.to_thread(_sync_request, "POST", url, data=body, headers=hdrs, timeout=timeout)
        except Exception:
            if ignore_error:
                return None
            raise

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = await self.get(url, **kwargs)
        return resp.json if resp is not None else None


http_requests = _HttpRequests()

__all__ = ["HttpResponse", "http_requests"]
