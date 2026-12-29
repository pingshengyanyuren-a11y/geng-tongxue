"""全局统一的学术文献数据模型与 Agent 结构化交互协议。

所有数据库插件（知网、万方、中科院、外文库等）均必须将原始数据转换为本模块
定义的标准 Pydantic 模型，保证上层 CLI 与 AI Agent 获得完全一致的字段协议。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorCode(str, Enum):
    """面向 AI Agent 的标准机器可读错误码。"""

    AUTH_REQUIRED = "AUTH_REQUIRED"
    HUMAN_VERIFICATION_REQUIRED = "HUMAN_VERIFICATION_REQUIRED"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    NOT_FOUND = "NOT_FOUND"
    FULLTEXT_UNAVAILABLE = "FULLTEXT_UNAVAILABLE"
    BROWSER_UNAVAILABLE = "BROWSER_UNAVAILABLE"
    INVALID_URI = "INVALID_URI"
    PROVIDER_ERROR = "PROVIDER_ERROR"


class ScholarBridgeError(Exception):
    """统一的业务与安全护栏异常，包含给 Agent 的明确下一步操作建议。"""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        action_hint: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.action_hint = action_hint
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        """转换为紧凑的 JSON 错误响应结构。"""
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": self.code.value,
            "message": self.message,
        }
        if self.action_hint:
            payload["action_hint"] = self.action_hint
        if self.details:
            payload["details"] = self.details
        return payload


class DocType(str, Enum):
    """统一的文献类型枚举。"""

    JOURNAL = "journal"              # 学术期刊论文
    THESIS = "thesis"                # 学位论文（统称）
    THESIS_MASTER = "thesis_master"  # 硕士学位论文
    THESIS_PHD = "thesis_phd"        # 博士学位论文
    CONFERENCE = "conference"        # 会议论文
    NEWSPAPER = "newspaper"          # 报纸文章
    STANDARD = "standard"            # 国家/行业标准
    PREPRINT = "preprint"            # 预印本
    BOOK = "book"                    # 图书/专著
    OTHER = "other"


class SortOrder(str, Enum):
    """统一的检索排序方式。"""

    RELEVANCE = "rel"      # 相关度
    CITED = "cited"        # 被引频次降序
    DATE = "date"          # 发表时间最新
    DOWNLOADS = "download" # 下载频次降序


class SearchQuery(BaseModel):
    """跨平台统一的文献检索请求模型。"""

    query: str
    field: Literal["theme", "title", "author", "venue", "keyword", "abstract"] = "theme"
    author: str | None = None
    venue: str | None = None
    year_start: int | None = None
    year_end: int | None = None
    doc_types: list[DocType] = Field(default_factory=list)
    core_only: bool = False
    sort: SortOrder = SortOrder.RELEVANCE
    limit: int = Field(default=10, ge=1, le=50)
    page: int = Field(default=1, ge=1)


class UnifiedPaper(BaseModel):
    """跨平台统一文献元数据模型。"""

    uri: str = Field(description="全局唯一文献标识，例如 cnki:CJFDLAST2025:JSJX202501003")
    provider: str = Field(description="数据源平台标识，例如 cnki, wanfang, cas")
    native_id: str = Field(description="源平台内部标识符")
    title: str
    authors: list[str] = Field(default_factory=list)
    institutions: list[str] = Field(default_factory=list)
    venue: str = ""
    year: int | None = None
    publish_date: str = ""
    doc_type: DocType = DocType.JOURNAL
    degree_level: str = ""  # 博士 / 硕士（仅学位论文适用）
    tutor: str = ""         # 指导教师（仅学位论文适用）
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    issn_or_cn: str = ""
    abstract: str = ""
    keywords: list[str] = Field(default_factory=list)
    funds: list[str] = Field(default_factory=list)
    cited_count: int = 0
    download_count: int = 0
    quality_tags: list[str] = Field(default_factory=list)
    url: str = ""
    html_reader_url: str = ""
    pdf_download_url: str = ""
    caj_download_url: str = ""
    has_html_fulltext: bool = False
    has_pdf_fulltext: bool = False
    has_caj_only: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)

    def to_compact_dict(self) -> dict[str, Any]:
        """输出面向 Agent 列表筛选阶段的紧凑字典，大幅节省上下文 Token。"""
        snippet = self.abstract.strip()
        if len(snippet) > 180:
            snippet = snippet[:177] + "..."
        item: dict[str, Any] = {
            "uri": self.uri,
            "title": self.title,
            "authors": self.authors[:5],
            "venue": self.venue,
            "year": self.year,
            "doc_type": self.doc_type.value,
            "cited_count": self.cited_count,
            "download_count": self.download_count,
            "quality_tags": self.quality_tags,
            "fulltext_availability": {
                "html_reader": self.has_html_fulltext,
                "pdf": self.has_pdf_fulltext,
                "caj_only": self.has_caj_only,
            },
        }
        if self.publish_date:
            item["publish_date"] = self.publish_date
        if snippet:
            item["abstract_preview"] = snippet
        if self.keywords:
            item["keywords"] = self.keywords[:6]
        if self.doi:
            item["doi"] = self.doi
        return item


class SearchResultPage(BaseModel):
    """分页检索结果封装。"""

    provider: str
    query: str
    page: int
    total_found: int = 0
    returned_count: int = 0
    items: list[UnifiedPaper] = Field(default_factory=list)


class CitationNetwork(BaseModel):
    """单篇文献的双向引文网络（参考文献 + 引证文献）。"""

    source_uri: str
    source_title: str = ""
    references: list[UnifiedPaper] = Field(default_factory=list)
    cited_by: list[UnifiedPaper] = Field(default_factory=list)


class SectionOutlineItem(BaseModel):
    """全文 Markdown 的章节大纲行号索引，方便 Agent 按行号分段精读。"""

    level: int
    heading: str
    line_number: int


class FulltextResult(BaseModel):
    """全文提取与转换结果模型。"""

    uri: str
    title: str
    extraction_mode: Literal["html_reader", "pdf_converted", "caj_raw", "cached"]
    markdown_path: str | None = None
    raw_file_path: str | None = None
    char_count: int = 0
    line_count: int = 0
    outline: list[SectionOutlineItem] = Field(default_factory=list)
    preview: str = ""
    notice: str = ""


class AuthStatus(BaseModel):
    """平台认证与校园门户连接状态。"""

    profile: str
    provider: str
    authenticated: bool
    access_mode: str = "unknown"
    active_origin: str = ""
    entry_url: str = ""
    institution_name: str = ""
    browser_running: bool = False
    cdp_endpoint: str = ""
    current_page_url: str = ""
    message: str = ""


def parse_paper_uri(uri: str, default_provider: str = "cnki") -> tuple[str, str]:
    """解析全局文献 URI（例如 'cnki:CJFDLAST2025:JSJX202501003' -> ('cnki', 'CJFDLAST2025:JSJX202501003')）。"""
    raw = uri.strip()
    if not raw:
        raise ScholarBridgeError(
            ErrorCode.INVALID_URI,
            "文献 URI 不能为空。",
            action_hint="请先使用 `acad search` 获取有效的文献 `uri` 字段。",
        )
    known_prefixes = (
        "cnki:",
        "wanfang:",
        "cas:",
        "ncpssd:",
        "cqvip:",
        "doi:",
        "nature:",
        "gscholar:",
        "openalex:",
        "s2:",
        "arxiv:",
    )
    lowered = raw.lower()
    for prefix in known_prefixes:
        if lowered.startswith(prefix):
            provider = prefix[:-1]
            native_id = raw[len(prefix):].strip()
            if not native_id:
                break
            return provider, native_id
    # 若未显式携带前缀，回退至默认数据源
    return default_provider, raw
