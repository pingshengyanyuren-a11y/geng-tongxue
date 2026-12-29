"""学术全文（HTML 在线阅读页 / PDF）转 Agent 友好结构化 Markdown 公共流水线。

核心特性：
1. 自动在 Markdown 顶部注入标准 YAML Front-Matter（包含标题、作者、期刊、年份、URI、标准引文）；
2. 针对学术 HTML 阅读页（如知网 KXReader、PubScholar、PMC 等）深度保留：
   - H1 ~ H4 章节标题结构
   - 行内与块级 LaTeX 数学公式（识别 MathJax / KaTeX / data-latex / tex 标签）
   - HTML 学术三线表 -> 标准 Markdown 表格
   - 图表题注（Figure / Table Captions）
3. 针对 PDF 文件采用 PyMuPDF4LLM 提取排版感知 Markdown，并清理页眉页脚噪点；
4. 自动构建带精确行号的 `SectionOutlineItem` 章节大纲，让 Agent 可直接用 `read_file` 按行精读。
"""

from __future__ import annotations

import re
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

from scholar_bridge.core.citations import format_gbt7714
from scholar_bridge.core.models import SectionOutlineItem, UnifiedPaper


def sanitize_filename(title: str, max_len: int = 72) -> str:
    """将文献标题清理为跨平台安全的文件名。"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title.strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return (cleaned[:max_len] or "untitled_paper").rstrip("._")


def build_front_matter(paper: UnifiedPaper, extraction_mode: str) -> str:
    """生成文献 Markdown 顶部的元数据头部区块，方便 Agent 与 Obsidian/Zotero 直接读取。"""
    authors_str = ", ".join(paper.authors) if paper.authors else "未知"
    tags_str = ", ".join(paper.quality_tags) if paper.quality_tags else "无"
    kw_str = ", ".join(paper.keywords) if paper.keywords else ""
    gbt_cite = format_gbt7714(paper)
    lines = [
        "---",
        f'uri: "{paper.uri}"',
        f'title: "{paper.title.replace(chr(34), chr(39))}"',
        f'authors: "{authors_str.replace(chr(34), chr(39))}"',
        f'venue: "{paper.venue.replace(chr(34), chr(39))}"',
        f"year: {paper.year or 'null'}",
        f'doc_type: "{paper.doc_type.value}"',
        f'quality_tags: "{tags_str}"',
        f'extraction_mode: "{extraction_mode}"',
        f'citation_gbt7714: "{gbt_cite.replace(chr(34), chr(39))}"',
    ]
    if paper.doi:
        lines.append(f'doi: "{paper.doi}"')
    if kw_str:
        lines.append(f'keywords: "{kw_str.replace(chr(34), chr(39))}"')
    lines.append("---")
    lines.append("")
    lines.append(f"# {paper.title}")
    lines.append("")
    meta_summary = f"> **作者**：{authors_str}  \n> **来源**：{paper.venue or '未知'} ({paper.year or '年份未知'})"
    if paper.quality_tags:
        meta_summary += f" | **级别**：{' / '.join(paper.quality_tags)}"
    meta_summary += f"  \n> **国标引文**：{gbt_cite}"
    lines.append(meta_summary)
    lines.append("")
    if paper.abstract:
        lines.append("## 摘要")
        lines.append("")
        lines.append(paper.abstract.strip())
        lines.append("")
    return "\n".join(lines)


def _html_table_to_markdown(table_tag: Tag) -> str:
    """将学术 HTML 表格转换为标准 Markdown 表格。"""
    rows: list[list[str]] = []
    for tr in table_tag.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        row = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)).replace("|", "\\|") for c in cells]
        if any(row):
            rows.append(row)
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    normalized = [r + [""] * (col_count - len(r)) for r in rows]
    header = "| " + " | ".join(normalized[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in normalized[1:]]
    return "\n".join([header, sep, *body])


def _extract_inline_node(node: Tag | NavigableString) -> str:
    """递归提取段落内的行内文本、上下标与数学公式。"""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name.lower()
    if name in ("script", "style", "noscript"):
        # 特例：MathJax <script type="math/tex"> 保存了原始 LaTeX 公式源码！
        script_type = (node.get("type") or "").lower()
        if "math/tex" in script_type:
            tex = node.get_text(strip=True)
            if "mode=display" in script_type:
                return f"\n\n$$\n{tex}\n$$\n\n"
            return f"${tex}$"
        return ""

    # 优先检查常见学术阅读器的原始 LaTeX 属性
    for attr in ("data-latex", "data-tex", "data-formula", "tex"):
        val = node.get(attr)
        if isinstance(val, str) and val.strip():
            tex = val.strip().strip("$")
            is_block = "block" in " ".join(node.get("class", [])).lower() or name in ("div", "p")
            return f"\n\n$$\n{tex}\n$$\n\n" if is_block else f"${tex}$"

    # KaTeX annotation 节点提取原始 TeX，避免把渲染出的拆散字符重复拼接
    if "katex" in " ".join(node.get("class", [])).lower():
        ann = node.find("annotation")
        if ann and ann.get_text(strip=True):
            tex = ann.get_text(strip=True)
            is_display = "katex-display" in " ".join(node.get("class", [])).lower()
            return f"\n\n$$\n{tex}\n$$\n\n" if is_display else f"${tex}$"

    if name == "br":
        return "\n"
    if name == "sup":
        sup_txt = node.get_text(strip=True)
        return f"^{sup_txt}" if sup_txt else ""
    if name == "sub":
        sub_txt = node.get_text(strip=True)
        return f"_{sub_txt}" if sub_txt else ""
    if name in ("strong", "b"):
        inner = "".join(_extract_inline_node(c) for c in node.children).strip()
        return f"**{inner}**" if inner else ""
    if name in ("em", "i"):
        inner = "".join(_extract_inline_node(c) for c in node.children).strip()
        return f"*{inner}*" if inner else ""
    if name == "img":
        alt = (node.get("alt") or node.get("title") or "插图").strip()
        return f"[图表: {alt}]"

    return "".join(_extract_inline_node(c) for c in node.children)


def convert_academic_html_to_markdown(
    html_content: str,
    paper: UnifiedPaper,
    body_selector: str | None = None,
) -> str:
    """将学术在线阅读页 HTML 清洗并转换为高纯度结构化 Markdown。"""
    soup = BeautifulSoup(html_content, "lxml")

    # 移除导航、工具栏、目录侧边栏、广告与推荐干扰节点
    for junk in soup.select(
        "nav, header, footer, aside, .toolbar, .side-bar, .catalog, .nav-bar, .copyright, .recommend"
    ):
        junk.decompose()

    root: Tag = soup
    if body_selector:
        selected = soup.select_one(body_selector)
        if selected is not None:
            root = selected
    else:
        # 常见学术阅读页正文容器自适应嗅探（含知网 KXReader 常见容器类名）
        for candidate in (
            ".content-main",
            "#content",
            ".main-content",
            ".article-content",
            ".chapter-wrap",
            ".read-content",
            "article",
            "main",
        ):
            found = soup.select_one(candidate)
            if found and len(found.get_text(strip=True)) > 200:
                root = found
                break

    blocks: list[str] = []
    seen_texts: set[str] = set()

    for elem in root.find_all(["h1", "h2", "h3", "h4", "h5", "p", "table", "figcaption", "blockquote", "li"]):
        # 跳过嵌套在 table 或 li 内部的子段落，避免重复提取
        if elem.name == "p" and elem.find_parent(["table", "li", "blockquote"]):
            continue
        if elem.name in ("h1", "h2", "h3", "h4", "h5"):
            level = min(int(elem.name[1]) + 1, 4)  # 文档顶层 # 留给论文总标题，正文节从 ## 起
            heading_txt = re.sub(r"\s+", " ", _extract_inline_node(elem)).strip()
            if heading_txt and heading_txt != paper.title.strip():
                blocks.append(f"{'#' * level} {heading_txt}")
        elif elem.name == "table":
            md_table = _html_table_to_markdown(elem)
            if md_table:
                blocks.append(md_table)
        elif elem.name == "figcaption":
            cap = re.sub(r"\s+", " ", elem.get_text(" ", strip=True))
            if cap:
                blocks.append(f"> **[图表题注]** {cap}")
        elif elem.name == "li":
            if elem.find_parent("table"):
                continue
            li_txt = re.sub(r"[ \t]+", " ", _extract_inline_node(elem)).strip()
            if li_txt:
                blocks.append(f"- {li_txt}")
        else:
            para = re.sub(r"[ \t]+", " ", _extract_inline_node(elem)).strip()
            if not para:
                continue
            # 识别知网等 HTML 阅读页中用特定 class 表示的章节标题段落
            cls_str = " ".join(elem.get("class", [])).lower()
            if any(k in cls_str for k in ("title", "heading", "chapter", "sec-title")) and len(para) < 80:
                blocks.append(f"## {para}")
                continue
            # 去重完全一致的紧邻重复段落
            if para in seen_texts and len(para) > 40:
                continue
            seen_texts.add(para)
            blocks.append(para)

    front = build_front_matter(paper, extraction_mode="html_reader")
    body_md = "\n\n".join(blocks).strip()
    if not body_md:
        # 极端兜底：直接提取纯文本按空行分段
        raw_lines = [ln.strip() for ln in root.get_text("\n").splitlines() if ln.strip()]
        body_md = "\n\n".join(raw_lines)

    full_md = f"{front}\n## 正文\n\n{body_md}\n"
    return re.sub(r"\n{3,}", "\n\n", full_md)


def convert_pdf_to_markdown(pdf_path: Path, paper: UnifiedPaper) -> str:
    """使用 PyMuPDF4LLM 将下载的学术 PDF 转换为排版感知的结构化 Markdown。"""
    import contextlib
    import sys

    # 将 pymupdf_layout 导入及转换时的内部提示信息全部重定向至 stderr，确保 --json 模式下 stdout 绝对纯净
    with contextlib.redirect_stdout(sys.stderr):
        import pymupdf4llm

        md_body: str = pymupdf4llm.to_markdown(str(pdf_path))
    # 清理常见的知网 PDF 水印与连续多空行噪点
    cleaned_lines: list[str] = []
    for line in md_body.splitlines():
        stripped = line.strip()
        if stripped.startswith("(C)1994-20") and "China Academic Journal Electronic Publishing House" in stripped:
            continue
        cleaned_lines.append(line)

    front = build_front_matter(paper, extraction_mode="pdf_converted")
    combined = f"{front}\n" + "\n".join(cleaned_lines).strip() + "\n"
    return re.sub(r"\n{3,}", "\n\n", combined)


def extract_markdown_outline(markdown_text: str) -> list[SectionOutlineItem]:
    """扫描全文 Markdown 提取章节标题及精确行号（1-based），方便 Agent 分段按需读取。"""
    outline: list[SectionOutlineItem] = []
    in_code_block = False
    in_front_matter = False

    for idx, line in enumerate(markdown_text.splitlines(), start=1):
        stripped = line.strip()
        if idx == 1 and stripped == "---":
            in_front_matter = True
            continue
        if in_front_matter:
            if stripped == "---":
                in_front_matter = False
            continue
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            continue
        m = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if m:
            level = len(m.group(1))
            heading = m.group(2).strip()
            outline.append(SectionOutlineItem(level=level, heading=heading, line_number=idx))
    return outline
