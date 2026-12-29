"""ScholarBridge 标准 MCP Server (`acad-mcp`)。

供支持 Model Context Protocol 的桌面客户端与 Agent（如 Claude Desktop、Cursor、Antigravity MCP）
直接以 stdio 工具协议挂载调用，底层 100% 复用 `scholar_bridge` 与独立认证底座 `campus_auth`，
实现“首次登录一次高校统一认证 -> Agent 通过 MCP 工具自由检索并下载全校已购中外数据库全文”。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    # 优先兼容最新 mcp 2.x SDK (FastMCP 已正式更名为 MCPServer)
    from mcp.server.mcpserver import MCPServer as _MCPServerCls
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerCls  # type: ignore[no-redef]

from campus_auth.broker import CampusAuthBroker
from campus_auth.registry import search_universities
from scholar_bridge.core.cache import LocalCacheDB
from scholar_bridge.core.citations import CitationStyle
from scholar_bridge.core.exporters import (
    export_papers_to_bibtex_bundle,
    export_papers_to_csv_matrix,
    export_papers_to_gbt7714_list,
    export_papers_to_ris,
    push_papers_to_zotero,
    sync_papers_to_obsidian_vault,
)
from scholar_bridge.core.models import (
    DocType,
    ScholarBridgeError,
    SearchQuery,
    SortOrder,
    UnifiedPaper,
    parse_paper_uri,
)
from scholar_bridge.providers.registry import get_provider, run_federated_search

mcp = _MCPServerCls(
    "scholar-bridge",
    instructions=(
        "中外全域高校学术文献检索、引文溯源、全文转结构化 Markdown 与文献管理软件（Zotero/NoteExpress/Obsidian）联动服务。"
        "若遇到 AUTH_REQUIRED，请提醒用户运行 `campus-auth login` 完成一次本校统一身份认证。"
    ),
)


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
async def campus_auth_status(profile: str = "campus") -> str:
    """检查当前绑定的高校学术通行证在线状态、已解锁数据库及安全白名单沙盒状态。"""
    broker = CampusAuthBroker(profile_name=profile)
    report = await broker.get_status_report()
    return _dump(report)


@mcp.tool()
def find_universities(query: str = "", limit: int = 10) -> str:
    """搜索全国 800+ 所支持一键学术单点登录的高校目录（支持中文全称、简称或拼音）。"""
    schools = search_universities(query, limit=limit)
    return _dump({"ok": True, "count": len(schools), "schools": [s.model_dump() for s in schools]})


@mcp.tool()
async def search_papers(
    query: str,
    provider: str = "all",
    year_start: int | None = None,
    year_end: int | None = None,
    doc_type: str = "",
    core_only: bool = False,
    sort: str = "rel",
    limit: int = 8,
    profile: str = "campus",
) -> str:
    """跨中外十大数据库检索学术论文（provider 可选 cnki, wanfang, cas, ncpssd, nature, gscholar, openalex, arxiv, s2, cn-open, cn-all, en-all, all）。"""
    try:
        dt_list = [DocType(doc_type)] if doc_type in {d.value for d in DocType} else []
        sort_enum = SortOrder(sort) if sort in {s.value for s in SortOrder} else SortOrder.RELEVANCE
        sq = SearchQuery(
            query=query,
            year_start=year_start,
            year_end=year_end,
            doc_types=dt_list,
            core_only=core_only,
            sort=sort_enum,
            limit=min(max(limit, 1), 30),
        )
        res = await run_federated_search(provider, sq, profile_name=profile)
        return _dump(
            {
                "ok": True,
                "providers_queried": res["providers_queried"],
                "total_found": res["total_found"],
                "returned_count": len(res["items"]),
                "items": [p.to_compact_dict() for p in res["items"]],
                "warnings": res["warnings"],
            }
        )
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


@mcp.tool()
async def get_paper_detail(uri: str, profile: str = "campus") -> str:
    """获取单篇文献的完整摘要、作者机构、基金资助、DOI、卷期页码与权威期刊分级标签。"""
    try:
        prov_id, native_id = parse_paper_uri(uri)
        paper = await get_provider(prov_id, profile_name=profile).get_detail(native_id)
        return _dump({"ok": True, "paper": paper.model_dump()})
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


@mcp.tool()
async def get_paper_citations(uri: str, direction: str = "both", limit: int = 10, profile: str = "campus") -> str:
    """获取单篇文献的双向引文网络（references 参考文献与 cited_by 引证文献）。"""
    try:
        prov_id, native_id = parse_paper_uri(uri)
        net = await get_provider(prov_id, profile_name=profile).get_citations(
            native_id, direction=direction, limit=limit
        )
        return _dump({"ok": True, **net.model_dump()})
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


@mcp.tool()
async def format_paper_citation(uri: str, style: CitationStyle = "gbt7714", profile: str = "campus") -> str:
    """生成零幻觉的国家标准 GB/T 7714-2015、BibTeX 或 APA 参考文献条目。"""
    try:
        prov_id, native_id = parse_paper_uri(uri)
        cite_str = await get_provider(prov_id, profile_name=profile).export_citation(native_id, style=style)
        return _dump({"ok": True, "uri": uri, "style": style, "citation": cite_str})
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


@mcp.tool()
async def fetch_paper_fulltext(
    uri: str,
    output_dir: str = "./literature",
    profile: str = "campus",
) -> str:
    """下载中外文献全文（自动利用校园通行证按需单点登录解锁知网、万方、Nature、IEEE、Elsevier 等已购库）并转为带章节行号大纲的 Markdown。"""
    try:
        prov_id, native_id = parse_paper_uri(uri)
        res = await get_provider(prov_id, profile_name=profile).fetch_fulltext(
            native_id=native_id,
            output_dir=Path(output_dir),
            prefer_format="md",
        )
        return _dump({"ok": True, **res.model_dump()})
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


@mcp.tool()
async def sync_to_reference_manager(
    uris: list[str],
    target: str = "zotero",
    output_path: str = "./literature",
    profile: str = "campus",
) -> str:
    """将文献批量同步至主流文献管理工具（target 可选 'zotero'、'obsidian'、'ris'、'bibtex'、'csv'、'gbt7714'）。"""
    try:
        papers: list[UnifiedPaper] = []
        for u in uris:
            pid, nid = parse_paper_uri(u)
            papers.append(await get_provider(pid, profile_name=profile).get_detail(nid))
        db = LocalCacheDB()
        t_low = target.strip().lower()
        out = Path(output_path)

        if t_low == "zotero":
            return _dump(await push_papers_to_zotero(papers, fallback_dir=out, cache_db=db))
        if t_low == "obsidian":
            return _dump(sync_papers_to_obsidian_vault(papers, vault_dir=out, cache_db=db))

        out.parent.mkdir(parents=True, exist_ok=True)
        if t_low == "ris":
            content = export_papers_to_ris(papers, cache_db=db)
            dest = out if out.suffix else out / "export_refs.ris"
        elif t_low == "bibtex":
            content = export_papers_to_bibtex_bundle(papers, cache_db=db)
            dest = out if out.suffix else out / "export_refs.bib"
        elif t_low == "csv":
            content = export_papers_to_csv_matrix(papers, cache_db=db)
            dest = out if out.suffix else out / "literature_matrix.csv"
        else:
            content = export_papers_to_gbt7714_list(papers)
            dest = out if out.suffix else out / "gbt7714_refs.txt"

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        return _dump({"ok": True, "target": t_low, "count": len(papers), "output_file": str(dest.resolve())})
    except ScholarBridgeError as err:
        return _dump(err.to_payload())


def main() -> None:
    """启动 stdio 模式的 ScholarBridge MCP Server。"""
    mcp.run()


if __name__ == "__main__":
    main()
