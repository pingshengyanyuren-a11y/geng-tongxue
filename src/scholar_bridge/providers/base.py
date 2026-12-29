"""学术数据库平台插件抽象基类（BaseProvider）。

所有平台（Phase 1 知网、Phase 2 万方/中科院/哲社科/维普、Phase 3 OpenAlex/IEEE/Elsevier）
均继承此基类并仅实现平台自身特有的检索、详情、引文与全文获取逻辑。
缓存、限流、配额熔断、引文格式化与 Markdown 清洗统一由 core 公共层提供。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from scholar_bridge.core.cache import LocalCacheDB
from scholar_bridge.core.citations import CitationStyle, format_citation
from scholar_bridge.core.limiter import PoliteRateLimiter
from scholar_bridge.core.models import (
    AuthStatus,
    CitationNetwork,
    FulltextResult,
    SearchQuery,
    SearchResultPage,
    UnifiedPaper,
)


class BaseProvider(ABC):
    """学术数据库 Provider 统一接口契约。"""

    provider_id: str = "base"
    display_name: str = "Base Academic Provider"
    requires_browser_auth: bool = True

    def __init__(
        self,
        profile_name: str = "campus",
        cache_db: LocalCacheDB | None = None,
        rate_limiter: PoliteRateLimiter | None = None,
    ) -> None:
        self.profile_name = profile_name
        self.cache_db = cache_db or LocalCacheDB()
        self.rate_limiter = rate_limiter or PoliteRateLimiter(cache_db=self.cache_db)

    @abstractmethod
    async def check_auth(self) -> AuthStatus:
        """检查当前平台会话与机构权限状态。"""

    @abstractmethod
    async def search(self, query: SearchQuery) -> SearchResultPage:
        """执行文献列表检索并自动写入本地元数据缓存。"""

    @abstractmethod
    async def get_detail(self, native_id: str, refresh: bool = False) -> UnifiedPaper:
        """获取单篇文献完整元数据详情。"""

    @abstractmethod
    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """获取文献的参考文献（references）与引证文献（cited_by）。"""

    @abstractmethod
    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """按需获取文献全文并输出为 Agent 友好的结构化 Markdown（或原始 PDF）。"""

    async def export_citation(
        self,
        native_id: str,
        style: CitationStyle = "gbt7714",
    ) -> str:
        """统一导出标准格式参考文献（默认复用 core/citations.py 确定性格式化引擎）。"""
        paper = await self.get_detail(native_id, refresh=False)
        return format_citation(paper, style=style)
