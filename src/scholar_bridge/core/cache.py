"""本地 SQLite 缓存、跨进程请求审计与文献归一化去重公共模块。

由于 CLI 工具每次由 Agent 以独立短进程方式调用，所有的：
1) 文献元数据缓存（避免重复请求详情页）
2) 全文 Markdown 本地归档路径映射（避免重复下载扣减图书馆配额）
3) 跨进程请求时间戳与下载次数统计（供礼貌限流器跨进程读取）
均统一通过本模块的 SQLite 数据库持久化管理。
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from scholar_bridge.core.config import get_cache_db_path
from scholar_bridge.core.models import UnifiedPaper


class LocalCacheDB:
    """基于内置 sqlite3 的轻量级本地持久化缓存与配额账本。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_cache_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS papers (
                    uri TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_papers_dedup ON papers(dedup_key);

                CREATE TABLE IF NOT EXISTS fulltexts (
                    uri TEXT PRIMARY KEY,
                    extraction_mode TEXT NOT NULL,
                    markdown_path TEXT,
                    raw_file_path TEXT,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS request_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    action_type TEXT NOT NULL, -- 'request' | 'download'
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_lookup
                    ON request_audit(provider, action_type, created_at);
                """
            )

    @staticmethod
    def compute_dedup_key(title: str, authors: list[str], year: int | None) -> str:
        """计算跨库文献去重指纹（标准化标题 + 第一作者 + 年份）。"""
        norm_title = re.sub(r"[\s\W_]+", "", title.lower())
        first_author = re.sub(r"[\s\W_]+", "", (authors[0].lower() if authors else ""))
        year_str = str(year or "")
        return f"{norm_title}|{first_author}|{year_str}"

    def upsert_paper(self, paper: UnifiedPaper) -> None:
        """写入或更新单篇文献元数据缓存。"""
        dedup = self.compute_dedup_key(paper.title, paper.authors, paper.year)
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO papers (uri, provider, dedup_key, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(uri) DO UPDATE SET
                    provider = excluded.provider,
                    dedup_key = excluded.dedup_key,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (paper.uri, paper.provider, dedup, paper.model_dump_json(), now),
            )

    def upsert_papers(self, papers: list[UnifiedPaper]) -> None:
        """批量缓存检索到的文献列表。"""
        for paper in papers:
            self.upsert_paper(paper)

    def get_paper(self, uri: str, max_age_sec: float = 86400 * 7) -> UnifiedPaper | None:
        """从本地缓存读取文献元数据（默认有效期 7 天）。"""
        cutoff = time.time() - max_age_sec
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM papers WHERE uri = ? AND updated_at >= ?",
                (uri, cutoff),
            ).fetchone()
        if not row:
            return None
        try:
            return UnifiedPaper.model_validate_json(row["payload_json"])
        except Exception:
            return None

    def save_fulltext_record(
        self,
        uri: str,
        extraction_mode: str,
        markdown_path: str | None,
        raw_file_path: str | None,
    ) -> None:
        """记录已获取的本地全文文件路径，防止重复下载。"""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fulltexts (uri, extraction_mode, markdown_path, raw_file_path, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(uri) DO UPDATE SET
                    extraction_mode = excluded.extraction_mode,
                    markdown_path = excluded.markdown_path,
                    raw_file_path = excluded.raw_file_path,
                    updated_at = excluded.updated_at
                """,
                (uri, extraction_mode, markdown_path, raw_file_path, time.time()),
            )

    def get_cached_fulltext_paths(self, uri: str) -> tuple[str, str | None, str | None] | None:
        """查询本地是否已存在有效的全文归档文件。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT extraction_mode, markdown_path, raw_file_path FROM fulltexts WHERE uri = ?",
                (uri,),
            ).fetchone()
        if not row:
            return None
        md_path = row["markdown_path"]
        raw_path = row["raw_file_path"]
        md_ok = bool(md_path and Path(md_path).exists())
        raw_ok = bool(raw_path and Path(raw_path).exists())
        if not md_ok and not raw_ok:
            return None
        return (
            str(row["extraction_mode"]),
            md_path if md_ok else None,
            raw_path if raw_ok else None,
        )

    def record_audit_event(self, provider: str, action_type: str) -> None:
        """记录一次跨进程网络请求或全文下载事件。"""
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO request_audit (provider, action_type, created_at) VALUES (?, ?, ?)",
                (provider, action_type, now),
            )
            # 定期清理超过 3 天的历史审计流水，保持数据库极小体积
            conn.execute("DELETE FROM request_audit WHERE created_at < ?", (now - 86400 * 3,))

    def get_last_event_time(self, provider: str, action_type: str = "request") -> float | None:
        """获取指定平台最近一次请求的时间戳。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT MAX(created_at) AS last_ts
                FROM request_audit
                WHERE provider = ? AND action_type = ?
                """,
                (provider, action_type),
            ).fetchone()
        if not row or row["last_ts"] is None:
            return None
        return float(row["last_ts"])

    def count_events_since(self, provider: str, action_type: str, since_ts: float) -> int:
        """统计自指定时间以来发生的特定动作次数（用于每分钟/每日下载配额统计）。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM request_audit
                WHERE provider = ? AND action_type = ? AND created_at >= ?
                """,
                (provider, action_type, since_ts),
            ).fetchone()
        return int(row["cnt"]) if row else 0


def deduplicate_papers(papers: list[UnifiedPaper]) -> list[UnifiedPaper]:
    """对多源聚合检索结果进行归一化去重，优先保留具备全文权限与元数据更完整的条目。"""
    merged: dict[str, UnifiedPaper] = {}
    for p in papers:
        key = LocalCacheDB.compute_dedup_key(p.title, p.authors, p.year)
        if key not in merged:
            merged[key] = p
            continue
        existing = merged[key]
        # 优先保留具备 HTML 或 PDF 全文的记录
        new_score = (2 if p.has_html_fulltext else 0) + (1 if p.has_pdf_fulltext else 0) + (1 if p.abstract else 0)
        old_score = (
            (2 if existing.has_html_fulltext else 0)
            + (1 if existing.has_pdf_fulltext else 0)
            + (1 if existing.abstract else 0)
        )
        if new_score > old_score:
            merged[key] = p
    return list(merged.values())
