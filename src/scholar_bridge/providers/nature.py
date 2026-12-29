"""Nature Portfolio（《自然》主刊及全系列子刊）专属检索与高校机构权限联动插件。

核心设计：
1. 检索与引文层（API-First）：通过 OpenAlex 官方出版商过滤（Springer Nature 旗下 Nature 系列期刊，
   精准匹配 `10.1038/` Nature 专属 DOI 前缀），毫秒级零风控检索 *Nature* 正刊、*Nature Water*、
   *Nature Climate Change*、*Nature Geoscience*、*Nature Machine Intelligence*、*Nature Communications* 等；
2. 全文获取层（OA 直下 + 高校机构 Wayfinder 自动唤起）：
   - 若文章为 Nature Open Access，直接高速下载官方 PDF 转 Markdown；
   - 若文章为 Nature 订阅付费文章，自动通过 `wayf.springernature.com` 唤起用户配置的高校机构
     CARSI/Shibboleth 统一身份认证解锁机构官方 PDF！
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scholar_bridge.core.auth import get_provider_auth_status
from scholar_bridge.core.http_client import create_async_http_client
from scholar_bridge.core.models import (
    AuthStatus,
    CitationNetwork,
    ErrorCode,
    FulltextResult,
    ScholarBridgeError,
    SearchQuery,
    SearchResultPage,
    SortOrder,
    UnifiedPaper,
)
from scholar_bridge.providers.base import BaseProvider
from scholar_bridge.providers.doi_resolver import InstitutionalDOIProvider
from scholar_bridge.providers.openalex import OPENALEX_API_BASE, POLITE_MAILTO, OpenAlexProvider, parse_openalex_work


class NatureProvider(BaseProvider):
    """Nature 全系列期刊精准检索与全国高校机构权限自动唤起插件。"""

    provider_id = "nature"
    display_name = "Nature Portfolio (《自然》主刊及全系列子刊 + 高校机构权限自动唤起)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        """检查当前浏览器中是否已激活 Nature 高校机构访问权限（Access provided by ...）。"""
        return await get_provider_auth_status(profile_name=self.profile_name, provider=self.provider_id)

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """精准检索 Nature 全系列期刊论文（限定 Nature 专属 `10.1038` 出版系或刊名含 Nature）。"""
        filters: list[str] = [" indexed_in:crossref"]
        if query.year_start and query.year_end:
            if query.year_start == query.year_end:
                filters.append(f"publication_year:{query.year_start}")
            else:
                filters.append(f"publication_year:{query.year_start}-{query.year_end}")
        elif query.year_start:
            filters.append(f"from_publication_date:{query.year_start}-01-01")
        elif query.year_end:
            filters.append(f"to_publication_date:{query.year_end}-12-31")

        sort_map = {
            SortOrder.RELEVANCE: "relevance_score:desc",
            SortOrder.CITED: "cited_by_count:desc",
            SortOrder.DATE: "publication_date:desc",
            SortOrder.DOWNLOADS: "cited_by_count:desc",
        }

        # 使用 OpenAlex Springer Nature 官方出版集团 lineage (P4310319965) 精准高召回检索 Nature 全系期刊
        filters.append("primary_location.source.host_organization_lineage:P4310319965")
        params: dict[str, Any] = {
            "search": query.query.strip(),
            "page": query.page,
            "per-page": 50,
            "sort": sort_map.get(query.sort, "relevance_score:desc"),
            "mailto": POLITE_MAILTO,
        }
        clean_filters = [f.strip() for f in filters if f.strip()]
        if clean_filters:
            params["filter"] = ",".join(clean_filters)

        async with create_async_http_client(timeout_sec=20.0) as client:
            resp = await client.get(f"{OPENALEX_API_BASE}/works", params=params)
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    f"Nature 检索通道返回异常状态码：{resp.status_code}。",
                )
            payload = resp.json()

        works = payload.get("results") or []
        nature_papers: list[UnifiedPaper] = []
        for w in works:
            p = parse_openalex_work(w)
            is_nature_doi = p.doi.lower().startswith("10.1038/")
            is_nature_venue = p.venue.lower() == "nature" or p.venue.lower().startswith("nature ")
            if not (is_nature_doi or is_nature_venue):
                continue
            if query.author and not any(query.author.lower() in a.lower() for a in p.authors):
                continue
            if query.venue and query.venue.lower() not in p.venue.lower():
                continue

            tags = list(p.quality_tags)
            if "SCI-1区Top" not in tags:
                tags.append("SCI-1区Top")
            if p.venue.lower() == "nature" and "Nature正刊" not in tags:
                tags.insert(0, "Nature正刊")
            elif "Nature子刊" not in tags and p.venue.lower() != "nature":
                tags.insert(0, "Nature子刊")

            nature_p = p.model_copy(
                update={
                    "uri": f"nature:{p.doi or p.native_id}",
                    "provider": "nature",
                    "native_id": p.doi or p.native_id,
                    "quality_tags": tags,
                }
            )
            nature_papers.append(nature_p)

        limited = nature_papers[: query.limit]
        self.cache_db.upsert_papers(limited)

        return SearchResultPage(
            provider=self.provider_id,
            query=query.query,
            page=query.page,
            total_found=len(nature_papers),
            returned_count=len(limited),
            items=limited,
        )

    async def get_detail(self, native_id: str, refresh: bool = False) -> UnifiedPaper:
        """获取单篇 Nature 论文详情（支持传入 10.1038/... DOI 或文章号如 s41586-024-07145-1）。"""
        clean_id = native_id.strip()
        if not clean_id.startswith("10.") and not clean_id.upper().startswith("W"):
            clean_id = f"10.1038/{clean_id}"

        uri = f"nature:{clean_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        oa_prov = OpenAlexProvider(
            profile_name=self.profile_name,
            cache_db=self.cache_db,
            rate_limiter=self.rate_limiter,
        )
        p = await oa_prov.get_detail(clean_id, refresh=refresh)
        nature_p = p.model_copy(
            update={
                "uri": uri,
                "provider": "nature",
                "native_id": clean_id,
            }
        )
        self.cache_db.upsert_paper(nature_p)
        return nature_p

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """获取 Nature 论文的双向引文网络。"""
        paper = await self.get_detail(native_id, refresh=False)
        oa_prov = OpenAlexProvider(
            profile_name=self.profile_name,
            cache_db=self.cache_db,
            rate_limiter=self.rate_limiter,
        )
        lookup = paper.doi if paper.doi else paper.native_id
        net = await oa_prov.get_citations(lookup, direction=direction, limit=limit)
        return net.model_copy(update={"source_uri": paper.uri})

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """获取 Nature 全文：OA 文章秒下，订阅文章自动通过 wayf.springernature.com 唤起高校机构权限下载。"""
        paper = await self.get_detail(native_id, refresh=False)
        target_doi = paper.doi or (paper.native_id if paper.native_id.startswith("10.") else f"10.1038/{paper.native_id}")
        doi_prov = InstitutionalDOIProvider(
            profile_name=self.profile_name,
            cache_db=self.cache_db,
            rate_limiter=self.rate_limiter,
        )
        res = await doi_prov.fetch_fulltext(
            native_id=target_doi,
            output_dir=output_dir,
            prefer_format=prefer_format,
            force_refresh=force_refresh,
        )
        return res.model_copy(update={"uri": paper.uri})
