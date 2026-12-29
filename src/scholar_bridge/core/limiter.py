"""跨进程拟人化礼貌限流器与全文下载配额熔断模块。

保护高校师生校园网账号安全，严格遵守高校图书馆《电子资源合理使用规范》，
从内核层阻止 AI Agent 编写死循环高频并发抓取导致 IP 或学号被封禁。
"""

from __future__ import annotations

import asyncio
import random
import time

from scholar_bridge.core.cache import LocalCacheDB
from scholar_bridge.core.config import RateLimitConfig, load_global_config
from scholar_bridge.core.models import ErrorCode, ScholarBridgeError


class PoliteRateLimiter:
    """支持跨 CLI 短进程状态同步的礼貌限流与下载熔断保护器。"""

    def __init__(
        self,
        cache_db: LocalCacheDB | None = None,
        config: RateLimitConfig | None = None,
    ) -> None:
        self.cache_db = cache_db or LocalCacheDB()
        self.config = config or load_global_config().rate_limit

    async def wait_before_request(self, provider: str) -> None:
        """在发起检索或详情页访问前执行拟人化随机冷却延迟。"""
        last_ts = self.cache_db.get_last_event_time(provider, "request")
        if last_ts is not None:
            target_gap = random.uniform(
                self.config.min_request_interval_sec,
                self.config.max_request_interval_sec,
            )
            elapsed = time.time() - last_ts
            if elapsed < target_gap:
                await asyncio.sleep(target_gap - elapsed)
        self.cache_db.record_audit_event(provider, "request")

    def check_download_quota(self, provider: str) -> dict[str, int]:
        """校验全文下载配额，超限时立即触发硬性熔断并向 Agent 返回清晰提示。"""
        now = time.time()
        last_minute_count = self.cache_db.count_events_since(provider, "download", now - 60.0)
        last_day_count = self.cache_db.count_events_since(provider, "download", now - 86400.0)

        if last_minute_count >= self.config.max_downloads_per_minute:
            raise ScholarBridgeError(
                ErrorCode.RATE_LIMIT_EXCEEDED,
                f"触发每分钟全文下载礼貌保护上限（当前 {last_minute_count}/{self.config.max_downloads_per_minute} 篇/分钟）。",
                action_hint="请先阅读已下载文献的 Markdown，等待约 60 秒后再按需获取下一篇，切勿批量盲目下载。",
                details={
                    "downloads_last_minute": last_minute_count,
                    "limit_per_minute": self.config.max_downloads_per_minute,
                    "downloads_last_24h": last_day_count,
                    "limit_per_24h": self.config.max_downloads_per_day,
                },
            )

        if last_day_count >= self.config.max_downloads_per_day:
            raise ScholarBridgeError(
                ErrorCode.RATE_LIMIT_EXCEEDED,
                f"触发 24 小时全文下载安全熔断阈值（当前 {last_day_count}/{self.config.max_downloads_per_day} 篇/24h）。",
                action_hint="为保护您的校园图书馆账号免受违规批量下载风控，今日自动下载已达安全上限。请优先利用 `acad detail` 分析摘要或阅读本地已缓存文献。",
                details={
                    "downloads_last_24h": last_day_count,
                    "limit_per_24h": self.config.max_downloads_per_day,
                },
            )

        return {
            "downloads_last_minute": last_minute_count,
            "remaining_per_minute": max(0, self.config.max_downloads_per_minute - last_minute_count),
            "downloads_last_24h": last_day_count,
            "remaining_per_24h": max(0, self.config.max_downloads_per_day - last_day_count),
        }

    def record_download(self, provider: str) -> None:
        """在成功执行一次真实远端全文拉取后记入配额流水（命中本地缓存不扣配额）。"""
        self.cache_db.record_audit_event(provider, "download")

    def get_quota_summary(self, provider: str = "cnki") -> dict[str, int]:
        """获取当前配额余量摘要，用于 `acad auth doctor` 健康巡检。"""
        now = time.time()
        last_minute_count = self.cache_db.count_events_since(provider, "download", now - 60.0)
        last_day_count = self.cache_db.count_events_since(provider, "download", now - 86400.0)
        return {
            "downloads_last_minute": last_minute_count,
            "limit_per_minute": self.config.max_downloads_per_minute,
            "downloads_last_24h": last_day_count,
            "limit_per_24h": self.config.max_downloads_per_day,
        }
