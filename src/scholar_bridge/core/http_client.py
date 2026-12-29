"""开放接口驱动层（API-First Driver）公共异步 HTTP 客户端模块。

供本地 CDP 调试端口健康探测及后续 Phase 2/3 开放学术 API（如中科院 PubScholar/ChinaXiv、
OpenAlex、Semantic Scholar、Crossref、Unpaywall）统一复用。
"""

from __future__ import annotations

from typing import Any

import httpx

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36 ScholarBridge/0.1"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def create_async_http_client(timeout_sec: float = 20.0, headers: dict[str, str] | None = None) -> httpx.AsyncClient:
    """创建统一配置的异步 HTTP 客户端。"""
    merged_headers = dict(DEFAULT_HEADERS)
    if headers:
        merged_headers.update(headers)
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_sec),
        headers=merged_headers,
        follow_redirects=True,
    )


async def probe_json_endpoint(url: str, timeout_sec: float = 2.0) -> dict[str, Any] | None:
    """快速探测 JSON 端点（例如本地浏览器 CDP /json/version），失败时静默返回 None。"""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec)) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None
