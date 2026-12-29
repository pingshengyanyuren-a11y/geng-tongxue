"""主流学术文献管理工具与双链知识库联动公共引擎（Exporters & Sync Engine）。

支持全生态科研整理工具无缝对接：
1. Zotero 桌面客户端实时直推（通过官方本地 Connector `http://127.0.0.1:23119` 实时入库；未启动时自动生成双击导入包）；
2. NoteExpress / EndNote / Zotero / Mendeley 标准 `.ris` 批量导出（自动挂载本地已下载 PDF 附件 `L1` 字段与核心级别彩色标签）；
3. LaTeX / Overleaf / JabRef 增强型 `.bib` 批量导出（复用 `core.citations` 并注入摘要与本地 PDF `file` 字段）；
4. 毕业论文与期刊投稿专用 `GB/T 7714-2015` 顺序编号参考文献表导出；
5. Windows Excel 双击零乱码（UTF-8-BOM）文献综述对比矩阵 `.csv` 导出；
6. Obsidian / Logseq 双链文献笔记卡片（Literature Notes + `00_文献综述总索引_MOC.md`）自动同步。
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
import re
import uuid
from typing import Any

import httpx

from scholar_bridge.core.cache import LocalCacheDB
from scholar_bridge.core.citations import _make_bibtex_key, format_bibtex, format_gbt7714
from scholar_bridge.core.converter import sanitize_filename
from scholar_bridge.core.models import DocType, UnifiedPaper

ZOTERO_LOCAL_BASE = "http://127.0.0.1:23119"


def _resolve_cached_attachment_paths(
    uri: str,
    cache_db: LocalCacheDB | None,
) -> tuple[str | None, str | None]:
    """查询指定文献在本地已归档的 (markdown_path, raw_pdf_path)。"""
    if cache_db is None:
        return None, None
    rec = cache_db.get_cached_fulltext_paths(uri)
    if rec is None:
        return None, None
    _, md_p, raw_p = rec
    return md_p, raw_p


def export_papers_to_ris(
    papers: list[UnifiedPaper],
    cache_db: LocalCacheDB | None = None,
) -> str:
    """将文献列表导出为标准 RIS 格式（兼容 NoteExpress、EndNote、Zotero、Mendeley）。"""
    ris_type_map = {
        DocType.JOURNAL: "JOUR",
        DocType.THESIS: "THES",
        DocType.THESIS_MASTER: "THES",
        DocType.THESIS_PHD: "THES",
        DocType.CONFERENCE: "CONF",
        DocType.NEWSPAPER: "NEWS",
        DocType.STANDARD: "STAND",
        DocType.BOOK: "BOOK",
        DocType.PREPRINT: "UNPB",
        DocType.OTHER: "GEN",
    }

    blocks: list[str] = []
    for p in papers:
        ty = ris_type_map.get(p.doc_type, "JOUR")
        lines = [f"TY  - {ty}", f"ID  - {p.uri}", f"TI  - {p.title}"]

        for author in p.authors:
            lines.append(f"AU  - {author}")

        if p.venue:
            if ty == "THES":
                lines.append(f"PB  - {p.venue}")
            elif ty == "CONF":
                lines.append(f"T2  - {p.venue}")
            else:
                lines.append(f"JO  - {p.venue}")
                lines.append(f"T2  - {p.venue}")

        if p.year:
            lines.append(f"PY  - {p.year}")
        if p.publish_date:
            lines.append(f"DA  - {p.publish_date.replace('-', '/')}")
        if p.volume:
            lines.append(f"VL  - {p.volume}")
        if p.issue:
            lines.append(f"IS  - {p.issue}")

        if p.pages:
            if "-" in p.pages:
                sp, ep = p.pages.split("-", 1)
                lines.append(f"SP  - {sp.strip()}")
                lines.append(f"EP  - {ep.strip()}")
            else:
                lines.append(f"SP  - {p.pages.strip()}")

        if p.doi:
            lines.append(f"DO  - {p.doi}")
        if p.issn_or_cn:
            lines.append(f"SN  - {p.issn_or_cn}")
        if p.abstract:
            clean_abs = re.sub(r"\s+", " ", p.abstract).strip()
            lines.append(f"AB  - {clean_abs}")

        # 将关键词与核心期刊级别标签一并写入 KW，方便在 Zotero / NoteExpress 中按核心级别彩色筛选
        for kw in [*p.keywords, *p.quality_tags]:
            if kw:
                lines.append(f"KW  - {kw}")

        if p.url:
            lines.append(f"UR  - {p.url}")

        # 若本地已下载 PDF 全文，写入标准 L1 文件附件链接，导入软件时自动挂载 PDF！
        _, raw_pdf = _resolve_cached_attachment_paths(p.uri, cache_db)
        if raw_pdf and Path(raw_pdf).exists():
            pdf_uri = Path(raw_pdf).resolve().as_uri()
            lines.append(f"L1  - {pdf_uri}")

        lines.append(f"N1  - GB/T 7714: {format_gbt7714(p)}")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks) + "\n"


def export_papers_to_bibtex_bundle(
    papers: list[UnifiedPaper],
    cache_db: LocalCacheDB | None = None,
) -> str:
    """批量导出增强型 BibTeX（复用 core.citations 并自动注入摘要、关键词与本地 PDF 附件字段）。"""
    entries: list[str] = []
    for p in papers:
        base_bib = format_bibtex(p)
        extra_lines: list[str] = []
        if p.keywords or p.quality_tags:
            kw_merged = ", ".join([*p.keywords, *p.quality_tags])
            extra_lines.append(f"  keywords = {{{kw_merged.replace('{', '').replace('}', '')}}}")
        if p.abstract:
            abs_clean = re.sub(r"\s+", " ", p.abstract).replace("{", "\\{").replace("}", "\\}")
            extra_lines.append(f"  abstract = {{{abs_clean}}}")

        _, raw_pdf = _resolve_cached_attachment_paths(p.uri, cache_db)
        if raw_pdf and Path(raw_pdf).exists():
            posix_path = str(Path(raw_pdf).resolve()).replace("\\", "/")
            extra_lines.append(f"  file = {{:{posix_path}:PDF}}")

        if extra_lines and base_bib.endswith("\n}"):
            body_without_close = base_bib[:-2] + ",\n" + ",\n".join(extra_lines) + "\n}"
            entries.append(body_without_close)
        else:
            entries.append(base_bib)

    return "\n\n".join(entries) + "\n"


def export_papers_to_gbt7714_list(papers: list[UnifiedPaper]) -> str:
    """生成带 `[1]`、`[2]` 顺序编号的国标 GB/T 7714-2015 参考文献列表。"""
    lines = [f"[{idx}] {format_gbt7714(p)}" for idx, p in enumerate(papers, start=1)]
    return "\n".join(lines) + ("\n" if lines else "")


def export_papers_to_csv_matrix(
    papers: list[UnifiedPaper],
    cache_db: LocalCacheDB | None = None,
) -> str:
    """生成带 UTF-8 BOM 头（Windows Excel 直接双击打开中文零乱码）的文献综述对比矩阵 CSV。"""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "序号",
            "URI",
            "数据源",
            "标题",
            "作者",
            "机构",
            "年份",
            "期刊或来源",
            "文献类型",
            "权威级别标签",
            "被引频次",
            "DOI",
            "关键词",
            "摘要",
            "国标GB/T7714引文",
            "本地Markdown路径",
            "本地PDF路径",
        ]
    )
    for idx, p in enumerate(papers, start=1):
        md_p, pdf_p = _resolve_cached_attachment_paths(p.uri, cache_db)
        writer.writerow(
            [
                idx,
                p.uri,
                p.provider,
                p.title,
                "; ".join(p.authors),
                "; ".join(p.institutions),
                p.year or "",
                p.venue,
                p.doc_type.value,
                " / ".join(p.quality_tags),
                p.cited_count,
                p.doi,
                "; ".join(p.keywords),
                re.sub(r"\s+", " ", p.abstract).strip(),
                format_gbt7714(p),
                md_p or "",
                pdf_p or "",
            ]
        )
    return buf.getvalue()


def build_zotero_connector_item(paper: UnifiedPaper) -> dict[str, Any]:
    """将 UnifiedPaper 转换为 Zotero 官方本地 Connector `/connector/saveItems` 标准 JSON 结构。"""
    zot_type_map = {
        DocType.JOURNAL: "journalArticle",
        DocType.THESIS: "thesis",
        DocType.THESIS_MASTER: "thesis",
        DocType.THESIS_PHD: "thesis",
        DocType.CONFERENCE: "conferencePaper",
        DocType.NEWSPAPER: "newspaperArticle",
        DocType.BOOK: "book",
        DocType.PREPRINT: "preprint",
    }
    item_type = zot_type_map.get(paper.doc_type, "journalArticle")

    creators: list[dict[str, str]] = []
    for author in paper.authors:
        name = author.strip()
        if not name:
            continue
        # 英文姓名拆分为 firstName / lastName，中文姓名作为单字段 name / lastName
        if all(ord(c) < 128 for c in name) and " " in name:
            given, family = name.rsplit(" ", 1)
            creators.append({"creatorType": "author", "firstName": given.strip(), "lastName": family.strip()})
        else:
            creators.append({"creatorType": "author", "firstName": "", "lastName": name})

    tags = [{"tag": t} for t in [*paper.quality_tags, *paper.keywords[:6]] if t]

    item: dict[str, Any] = {
        "id": f"sb_{uuid.uuid4().hex[:10]}",
        "itemType": item_type,
        "title": paper.title,
        "creators": creators,
        "abstractNote": paper.abstract,
        "date": paper.publish_date or (str(paper.year) if paper.year else ""),
        "url": paper.url,
        "extra": f"URI: {paper.uri}\nCited by: {paper.cited_count}\nGB/T 7714: {format_gbt7714(paper)}",
        "tags": tags,
    }
    if item_type == "thesis":
        item["university"] = paper.venue or (paper.institutions[0] if paper.institutions else "")
        item["thesisType"] = paper.degree_level or "学位论文"
    elif item_type == "conferencePaper":
        item["proceedingsTitle"] = paper.venue
        item["pages"] = paper.pages
        item["DOI"] = paper.doi
    else:
        item["publicationTitle"] = paper.venue
        item["volume"] = paper.volume
        item["issue"] = paper.issue
        item["pages"] = paper.pages
        item["DOI"] = paper.doi
        item["ISSN"] = paper.issn_or_cn

    if paper.pdf_download_url:
        item["attachments"] = [
            {
                "title": "Full Text PDF",
                "url": paper.pdf_download_url,
                "mimeType": "application/pdf",
            }
        ]
    return item


async def probe_zotero_desktop() -> bool:
    """检测用户本机是否正在运行 Zotero 桌面客户端（监听 127.0.0.1:23119）。"""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(1.5)) as client:
            resp = await client.get(f"{ZOTERO_LOCAL_BASE}/connector/ping")
            return resp.status_code == 200 and "Zotero" in resp.text
    except Exception:
        return False


async def push_papers_to_zotero(
    papers: list[UnifiedPaper],
    fallback_dir: Path,
    cache_db: LocalCacheDB | None = None,
) -> dict[str, Any]:
    """向运行中的本地 Zotero 桌面端实时直推文献；同时导出带本地 PDF 挂载的 .ris/.bib 备份包。"""
    fallback_dir = fallback_dir.expanduser().resolve()
    fallback_dir.mkdir(parents=True, exist_ok=True)

    ris_path = fallback_dir / "zotero_import_bundle.ris"
    bib_path = fallback_dir / "zotero_import_bundle.bib"
    ris_path.write_text(export_papers_to_ris(papers, cache_db=cache_db), encoding="utf-8")
    bib_path.write_text(export_papers_to_bibtex_bundle(papers, cache_db=cache_db), encoding="utf-8")

    zotero_running = await probe_zotero_desktop()
    live_pushed = False
    zotero_status_code: int | None = None

    if zotero_running:
        zot_items = [build_zotero_connector_item(p) for p in papers]
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
                resp = await client.post(
                    f"{ZOTERO_LOCAL_BASE}/connector/saveItems",
                    json={"items": zot_items, "uri": "https://scholar-bridge.local/batch"},
                    headers={"Content-Type": "application/json", "X-Zotero-Connector-API-Version": "3"},
                )
                zotero_status_code = resp.status_code
                live_pushed = resp.status_code in (200, 201)
        except Exception:
            live_pushed = False

    return {
        "ok": True,
        "paper_count": len(papers),
        "zotero_desktop_running": zotero_running,
        "live_pushed_to_zotero": live_pushed,
        "zotero_http_status": zotero_status_code,
        "ris_bundle_path": str(ris_path),
        "bibtex_bundle_path": str(bib_path),
        "message": (
            f"已成功将 {len(papers)} 篇文献实时直推至您当前打开的 Zotero 桌面客户端！（并同步保存了 .ris / .bib 备份包）"
            if live_pushed
            else (
                f"当前未检测到运行中的 Zotero 桌面客户端（或需在 Zotero 中双击导入），已为您生成带本地 PDF 附件自动挂载的 "
                f"`{ris_path.name}`（支持 Zotero / NoteExpress / EndNote 双击一键导入）与 `{bib_path.name}`。"
            )
        ),
    }


def sync_papers_to_obsidian_vault(
    papers: list[UnifiedPaper],
    vault_dir: Path,
    cache_db: LocalCacheDB | None = None,
) -> dict[str, Any]:
    """在 Obsidian / Logseq 知识库目录中生成双链学术文献笔记卡与 `00_文献综述总索引_MOC.md`。"""
    vault_dir = vault_dir.expanduser().resolve()
    vault_dir.mkdir(parents=True, exist_ok=True)

    created_notes: list[str] = []
    moc_entries: list[str] = []

    for p in papers:
        citekey = _make_bibtex_key(p)
        note_stem = f"@{citekey}_{sanitize_filename(p.title, max_len=40)}"
        note_path = vault_dir / f"{note_stem}.md"
        md_full_path, pdf_full_path = _resolve_cached_attachment_paths(p.uri, cache_db)

        yaml_tags = [re.sub(r"\s+", "_", t) for t in ["literature-note", *p.quality_tags, *p.keywords[:5]] if t]
        tags_yaml_block = "\n".join(f'  - "{t}"' for t in dict.fromkeys(yaml_tags))
        authors_yaml_block = "\n".join(f'  - "{a}"' for a in p.authors) if p.authors else '  - "佚名"'
        gbt_cite = format_gbt7714(p)
        bib_cite = format_bibtex(p)

        attachment_lines: list[str] = []
        if md_full_path and Path(md_full_path).exists():
            attachment_lines.append(f"- **本地结构化全文 Markdown**：[点击打开全文 Markdown]({Path(md_full_path).resolve().as_uri()})")
        if pdf_full_path and Path(pdf_full_path).exists():
            attachment_lines.append(f"- **本地官方 PDF 原文**：[点击打开原始 PDF]({Path(pdf_full_path).resolve().as_uri()})")
        if p.url:
            attachment_lines.append(f"- **数据库在线链接**：{p.url}")
        attachments_md = "\n".join(attachment_lines) or "- （暂未拉取全文文件，可运行 `acad fetch " + p.uri + "` 获取）"

        note_content = f"""---
citekey: "{citekey}"
uri: "{p.uri}"
title: "{p.title.replace(chr(34), chr(39))}"
year: {p.year or 'null'}
venue: "{p.venue.replace(chr(34), chr(39))}"
doi: "{p.doi}"
cited_count: {p.cited_count}
status: "unread"
authors:
{authors_yaml_block}
tags:
{tags_yaml_block}
---

# {p.title}

> [!info] 文献核心元数据
> - **作者**：{", ".join(p.authors) or "未知"}
> - **机构**：{"; ".join(p.institutions) or "未知"}
> - **发表来源**：{p.venue or "未知"} ({p.year or "-"}) | **评价级别**：{" / ".join(p.quality_tags) or "普通收录"} | **被引**：{p.cited_count}
> - **国标引文 (GB/T 7714-2015)**：`{gbt_cite}`

## 全文与附件入口
{attachments_md}

## 原始摘要
{p.abstract or "（暂无摘要）"}

## 精读与科研笔记
### 1. 核心研究问题与痛点
- 

### 2. 方法论与关键创新点
- 

### 3. 实验结论、启发与可改进局限
- 

## 标准 BibTeX
```bibtex
{bib_cite}
```
"""
        note_path.write_text(note_content, encoding="utf-8")
        created_notes.append(str(note_path))
        badge_str = f" `{' / '.join(p.quality_tags)}`" if p.quality_tags else ""
        moc_entries.append(f"- [[{note_stem}|{p.title}]] ({p.venue or p.provider}, {p.year or '-'}){badge_str}")

    # 创建或增量更新 Obsidian 文献综述总索引页 (MOC)
    moc_path = vault_dir / "00_文献综述总索引_MOC.md"
    existing_moc = moc_path.read_text(encoding="utf-8") if moc_path.exists() else "# 00 文献综述总索引 (ScholarBridge MOC)\n\n"
    new_lines_added = [entry for entry in moc_entries if entry not in existing_moc]
    if new_lines_added:
        updated_moc = existing_moc.rstrip() + "\n" + "\n".join(new_lines_added) + "\n"
        moc_path.write_text(updated_moc, encoding="utf-8")
    elif not moc_path.exists():
        moc_path.write_text(existing_moc, encoding="utf-8")

    return {
        "ok": True,
        "synced_count": len(created_notes),
        "vault_dir": str(vault_dir),
        "moc_index_path": str(moc_path),
        "note_paths": created_notes,
    }
