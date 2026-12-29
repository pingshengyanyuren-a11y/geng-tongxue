"""数据源平台插件注册中心与跨中外全域联邦检索调度器（Provider Registry & Federated Search）。

已全面激活中外十大插件与四组聚合检索别名：
【国内矩阵】
- `cnki`    : 中国知网（校园门户会话驱动，适配新版知网 DOM）
- `wanfang` : 万方数据知识服务平台（校园门户会话驱动）
- `cas`     : 中科院 ChinaXiv 科技论文预印本平台（免登录开放直连 + 免费 PDF）
- `ncpssd`  : 国家哲学社会科学文献中心（免登录多词布尔 JSON 直连 + 免费社科 PDF）

【国际矩阵】
- `nature`  : Nature Portfolio（《自然》主刊及全系列子刊检索 + 高校机构 Wayfinder 自动唤起）
- `gscholar`: Google Scholar（谷歌学术 - 浏览器礼貌会话驱动 + 右侧免费 PDF 直提 + 验证码安全挂起）
- `openalex`: OpenAlex 全球 2.5 亿+ 学术图谱（免登录秒查 SCI / 顶会 / 双向引文 / 免费 OA PDF）
- `arxiv`   : arXiv 国际开放预印本库（AI / CS / 物理 / 数学官方 Atom API 直连）
- `s2`      : Semantic Scholar 国际学术图谱（含高影响力引用计数）
- `doi`     : 全球 DOI 解析 + 校园图书馆订阅外文付费墙全文下载器（Nature/IEEE/Elsevier/Springer/Wiley）

【多源联邦去重聚合别名】
- `cn-open` : `cas,ncpssd`（国内免校园网双库秒查）
- `cn-all`  : `cnki,wanfang,cas,ncpssd`（国内四库全量去重）
- `en-all`  : `openalex,arxiv,s2`（国际免代理三引擎高速去重）
- `all`     : `cnki,cas,ncpssd,openalex,arxiv`（中外双语全域一键检索去重）
"""

from __future__ import annotations

from typing import Any

from scholar_bridge.core.cache import deduplicate_papers
from scholar_bridge.core.models import ErrorCode, ScholarBridgeError, SearchQuery, UnifiedPaper
from scholar_bridge.providers.arxiv import ArxivProvider
from scholar_bridge.providers.base import BaseProvider
from scholar_bridge.providers.cas import CASChinaXivProvider
from scholar_bridge.providers.cnki import CNKIProvider
from scholar_bridge.providers.doi_resolver import InstitutionalDOIProvider
from scholar_bridge.providers.google_scholar import GoogleScholarProvider
from scholar_bridge.providers.nature import NatureProvider
from scholar_bridge.providers.ncpssd import NCPSSDProvider
from scholar_bridge.providers.openalex import OpenAlexProvider
from scholar_bridge.providers.semantic_scholar import SemanticScholarProvider
from scholar_bridge.providers.wanfang import WanfangProvider

PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "cnki": CNKIProvider,
    "wanfang": WanfangProvider,
    "cas": CASChinaXivProvider,
    "ncpssd": NCPSSDProvider,
    "nature": NatureProvider,
    "gscholar": GoogleScholarProvider,
    "openalex": OpenAlexProvider,
    "arxiv": ArxivProvider,
    "s2": SemanticScholarProvider,
    "doi": InstitutionalDOIProvider,
}

PROVIDER_GROUP_ALIASES: dict[str, list[str]] = {
    "cn-open": ["cas", "ncpssd"],
    "cn-all": ["cnki", "wanfang", "cas", "ncpssd"],
    "en-all": ["openalex", "arxiv", "s2"],
    "all": ["cnki", "cas", "ncpssd", "openalex", "arxiv"],
}


def resolve_provider_ids(provider_expr: str) -> list[str]:
    """将单个、逗号分隔或聚合别名的数据源表达式解析为去重保序的平台 ID 列表。"""
    raw = provider_expr.strip().lower()
    if not raw:
        return ["cnki"]

    expanded: list[str] = []
    for token in raw.split(","):
        key = token.strip()
        if not key:
            continue
        if key in PROVIDER_GROUP_ALIASES:
            for sub in PROVIDER_GROUP_ALIASES[key]:
                if sub not in expanded:
                    expanded.append(sub)
        else:
            if key not in expanded:
                expanded.append(key)
    return expanded or ["cnki"]


def get_provider(provider_id: str, profile_name: str = "campus") -> BaseProvider:
    """根据平台标识实例化对应的学术数据库插件。"""
    key = provider_id.strip().lower()
    cls = PROVIDER_CLASSES.get(key)
    if cls is not None:
        return cls(profile_name=profile_name)

    supported = ", ".join([*PROVIDER_CLASSES.keys(), *PROVIDER_GROUP_ALIASES.keys()])
    raise ScholarBridgeError(
        ErrorCode.PROVIDER_ERROR,
        f"未知的数据源标识 '{provider_id}'。",
        action_hint=f"当前支持的数据源与聚合别名：{supported}。",
    )


async def run_federated_search(
    provider_expr: str,
    query: SearchQuery,
    profile_name: str = "campus",
) -> dict[str, Any]:
    """跨单个或多个中外学术平台执行检索，并在多源模式下自动按标题+作者+年份归一化去重。"""
    provider_ids = resolve_provider_ids(provider_expr)

    if len(provider_ids) == 1:
        prov = get_provider(provider_ids[0], profile_name=profile_name)
        page_res = await prov.search(query)
        return {
            "providers_queried": provider_ids,
            "total_found": page_res.total_found,
            "items": page_res.items,
            "warnings": [],
        }

    all_items: list[UnifiedPaper] = []
    total_sum = 0
    warnings: list[dict[str, str]] = []

    for pid in provider_ids:
        prov = get_provider(pid, profile_name=profile_name)
        try:
            page_res = await prov.search(query)
            total_sum += page_res.total_found
            all_items.extend(page_res.items)
        except ScholarBridgeError as err:
            warnings.append({"provider": pid, "error_code": err.code.value, "message": err.message})

    if not all_items and warnings:
        first_w = warnings[0]
        raise ScholarBridgeError(
            ErrorCode(first_w["error_code"]),
            f"多源检索的所有目标平台均未能返回结果（首个错误 [{first_w['provider']}]：{first_w['message']}）。",
            details={"warnings": warnings},
        )

    deduped = deduplicate_papers(all_items)
    limited = deduped[: query.limit]
    return {
        "providers_queried": provider_ids,
        "total_found": total_sum,
        "items": limited,
        "warnings": warnings,
    }


def list_registered_providers() -> list[dict[str, str]]:
    """列出所有已激活的中外数据源与多源聚合别名状态。"""
    items: list[dict[str, str]] = []
    for pid, cls in PROVIDER_CLASSES.items():
        if pid in ("doi", "nature"):
            mode_tag = "OA 直连 + 高校机构权限自动唤起"
        elif cls.requires_browser_auth:
            mode_tag = "浏览器会话驱动"
        else:
            mode_tag = "免登录开放直连"
        items.append({"id": pid, "name": cls.display_name, "status": f"active ({mode_tag})"})
    for alias, targets in PROVIDER_GROUP_ALIASES.items():
        items.append({"id": alias, "name": f"多源联邦去重检索 ({' + '.join(targets)})", "status": "active (聚合别名)"})
    return items
