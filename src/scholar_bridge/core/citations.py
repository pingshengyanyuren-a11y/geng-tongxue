"""统一学术参考文献格式化模块（支持国标 GB/T 7714-2015、BibTeX 与 APA）。

所有平台插件均可直接调用本模块，将 UnifiedPaper 确定性地格式化为标准引文，
彻底杜绝大模型手工拼接参考文献时的页码遗漏、标点错误与格式幻觉。
"""

from __future__ import annotations

import re
from typing import Literal

from scholar_bridge.core.models import DocType, UnifiedPaper

CitationStyle = Literal["gbt7714", "bibtex", "apa"]


def _format_gbt7714_authors(authors: list[str]) -> str:
    """按 GB/T 7714-2015 规则格式化责任者（超过 3 人保留前 3 人并加 ', 等' 或 ', et al'）。"""
    cleaned = [a.strip() for a in authors if a.strip()]
    if not cleaned:
        return "佚名"
    if len(cleaned) <= 3:
        return ", ".join(cleaned)
    # 判断主要责任者是否为英文名
    is_english = all(ord(ch) < 128 for ch in cleaned[0])
    suffix = ", et al" if is_english else ", 等"
    return ", ".join(cleaned[:3]) + suffix


def _make_bibtex_key(paper: UnifiedPaper) -> str:
    """生成稳定可读的 BibTeX Citation Key。"""
    first_author = paper.authors[0] if paper.authors else "anon"
    ascii_author = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]", "", first_author)[:10] or "paper"
    year_str = str(paper.year or "nd")
    id_tail = re.sub(r"[^a-zA-Z0-9]", "", paper.native_id)[-8:] or "001"
    return f"{ascii_author}{year_str}_{id_tail}"


def format_gbt7714(paper: UnifiedPaper) -> str:
    """生成符合中国国家标准 GB/T 7714-2015 的顺序编码制参考文献条目。"""
    authors_str = _format_gbt7714_authors(paper.authors)
    title = paper.title.strip().rstrip(".")
    year_part = str(paper.year) if paper.year else (paper.publish_date[:4] if len(paper.publish_date) >= 4 else "")

    # 1. 学位论文 [D]
    if paper.doc_type in (DocType.THESIS, DocType.THESIS_MASTER, DocType.THESIS_PHD):
        school = paper.venue or (paper.institutions[0] if paper.institutions else "")
        parts = [f"{authors_str}. {title}[D]."]
        if school:
            parts.append(f" {school}")
            if year_part:
                parts.append(f", {year_part}.")
            else:
                parts.append(".")
        elif year_part:
            parts.append(f" {year_part}.")
        return "".join(parts).strip()

    # 2. 会议论文 [C]
    if paper.doc_type == DocType.CONFERENCE:
        conf = paper.venue or "学术会议论文集"
        tail = f", {year_part}" if year_part else ""
        if paper.pages:
            tail += f": {paper.pages}"
        return f"{authors_str}. {title}[C]//{conf}{tail}.".strip()

    # 3. 报纸文章 [N]
    if paper.doc_type == DocType.NEWSPAPER:
        date_str = paper.publish_date or year_part
        page_part = f"({paper.pages})" if paper.pages else ""
        return f"{authors_str}. {title}[N]. {paper.venue}, {date_str}{page_part}.".strip()

    # 4. 标准文献 [S]
    if paper.doc_type == DocType.STANDARD:
        return f"{authors_str}. {title}[S]. {year_part}.".strip()

    # 5. 默认：学术期刊论文 [J]
    vol_issue = ""
    if year_part:
        vol_issue = year_part
    if paper.volume:
        vol_issue += f", {paper.volume}" if vol_issue else paper.volume
    if paper.issue:
        issue_clean = paper.issue.strip("()（）期")
        vol_issue += f"({issue_clean})"
    if paper.pages:
        vol_issue += f": {paper.pages}"

    venue_part = f" {paper.venue}" if paper.venue else ""
    if vol_issue:
        venue_part += f", {vol_issue}." if venue_part else f" {vol_issue}."
    elif venue_part:
        venue_part += "."

    cite_text = f"{authors_str}. {title}[J].{venue_part}"
    if paper.doi:
        cite_text += f" DOI:{paper.doi}."
    return cite_text.strip()


def format_bibtex(paper: UnifiedPaper) -> str:
    """生成标准 BibTeX 参考文献条目。"""
    key = _make_bibtex_key(paper)
    authors_bib = " and ".join(a.strip() for a in paper.authors if a.strip()) or "Anonymous"

    if paper.doc_type == DocType.THESIS_PHD:
        entry_type = "phdthesis"
    elif paper.doc_type in (DocType.THESIS, DocType.THESIS_MASTER):
        entry_type = "mastersthesis"
    elif paper.doc_type == DocType.CONFERENCE:
        entry_type = "inproceedings"
    else:
        entry_type = "article"

    fields: list[tuple[str, str]] = [
        ("title", paper.title.strip()),
        ("author", authors_bib),
    ]
    if entry_type in ("phdthesis", "mastersthesis"):
        if paper.venue or paper.institutions:
            fields.append(("school", paper.venue or paper.institutions[0]))
    elif entry_type == "inproceedings":
        if paper.venue:
            fields.append(("booktitle", paper.venue))
    else:
        if paper.venue:
            fields.append(("journal", paper.venue))

    if paper.year:
        fields.append(("year", str(paper.year)))
    if paper.volume:
        fields.append(("volume", paper.volume))
    if paper.issue:
        fields.append(("number", paper.issue.strip("()（）期")))
    if paper.pages:
        fields.append(("pages", paper.pages))
    if paper.doi:
        fields.append(("doi", paper.doi))
    if paper.issn_or_cn:
        fields.append(("issn", paper.issn_or_cn))
    if paper.url:
        fields.append(("url", paper.url))

    lines = [f"@{entry_type}{{{key},"]
    for idx, (k, v) in enumerate(fields):
        escaped = v.replace("{", "\\{").replace("}", "\\}")
        comma = "," if idx < len(fields) - 1 else ""
        lines.append(f"  {k} = {{{escaped}}}{comma}")
    lines.append("}")
    return "\n".join(lines)


def format_apa(paper: UnifiedPaper) -> str:
    """生成简洁的 APA 第 7 版风格引文。"""
    authors_str = ", ".join(a.strip() for a in paper.authors[:6] if a.strip()) or "Anonymous"
    if len(paper.authors) > 6:
        authors_str += ", ... " + paper.authors[-1].strip()
    year_str = str(paper.year) if paper.year else "n.d."
    venue_str = f" {paper.venue}" if paper.venue else ""
    vol_str = f", {paper.volume}" if paper.volume else ""
    issue_str = f"({paper.issue.strip('()（）期')})" if paper.issue else ""
    page_str = f", {paper.pages}" if paper.pages else ""
    doi_str = f" https://doi.org/{paper.doi}" if paper.doi else ""
    return f"{authors_str} ({year_str}). {paper.title.strip()}.{venue_str}{vol_str}{issue_str}{page_str}.{doi_str}".strip()


def format_citation(paper: UnifiedPaper, style: CitationStyle = "gbt7714") -> str:
    """根据指定样式生成标准参考文献字符串。"""
    if style == "bibtex":
        return format_bibtex(paper)
    if style == "apa":
        return format_apa(paper)
    return format_gbt7714(paper)
