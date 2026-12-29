"""全局配置、存储路径与用户参数管理模块。

所有平台插件共享同一套目录规范与礼貌限流配置，支持通过环境变量
SCHOLAR_BRIDGE_HOME 覆盖主目录以方便多环境隔离与单元测试。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RateLimitConfig(BaseModel):
    """礼貌访问限流与下载配额熔断配置，防止触发高校图书馆及数据库风控。"""

    # 两次检索/详情请求之间的最小与最大随机间隔（秒）
    min_request_interval_sec: float = Field(default=1.8, ge=0.5)
    max_request_interval_sec: float = Field(default=3.6, ge=1.0)
    # 全文下载硬性配额保护
    max_downloads_per_minute: int = Field(default=3, ge=1, le=15)
    max_downloads_per_day: int = Field(default=35, ge=1, le=200)


class PlatformBookmark(BaseModel):
    """记录用户在特定校园门户 Profile 下已验证通过的数据库动态入口信息。"""

    provider: str
    entry_url: str
    active_origin: str
    access_mode: str = "unknown"  # direct_ip | carsi | webvpn | public_library | unknown
    institution_name: str = ""
    verified_at: str = ""


class ProfileSessionState(BaseModel):
    """单个认证 Profile 的本地浏览器连接与门户书签状态。"""

    profile_name: str = "campus"
    browser_pid: int | None = None
    cdp_port: int | None = None
    browser_executable: str = ""
    bookmarks: dict[str, PlatformBookmark] = Field(default_factory=dict)


class GlobalConfig(BaseModel):
    """ScholarBridge 全局持久化配置。"""

    default_profile: str = "campus"
    default_provider: str = "cnki"
    default_output_dir: str = "./literature"
    preferred_browser: str = "auto"  # auto | chrome | edge | custom path
    # 高校机构名称与官方 CARSI/Shibboleth IdP EntityID 配置（支持全国 800+ CARSI 高校自动识别或手动设置）
    institution_name_zh: str = ""
    institution_name_en: str = ""
    institution_idp_entity_id: str = ""
    # 可选代理配置（用于访问 Google Scholar 等需国际学术网络的数据源，如 http://127.0.0.1:7890）
    http_proxy: str = ""
    # 默认 Obsidian 文献卡片同步目录（可选）
    obsidian_vault_dir: str = ""
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)


def get_home_dir() -> Path:
    """获取 ScholarBridge 主状态目录（默认 ~/.scholar-bridge）。"""
    env_home = os.environ.get("SCHOLAR_BRIDGE_HOME")
    base = Path(env_home).expanduser().resolve() if env_home else (Path.home() / ".scholar-bridge").resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_config_path() -> Path:
    """获取全局配置文件路径。"""
    return get_home_dir() / "config.json"


def get_cache_db_path() -> Path:
    """获取本地 SQLite 缓存与配额日志数据库路径。"""
    return get_home_dir() / "cache.db"


def get_default_papers_cache_dir() -> Path:
    """获取内部全文归档缓存目录。"""
    path = get_home_dir() / "papers_cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_profile_dir(profile_name: str = "campus") -> Path:
    """获取指定认证 Profile 的目录。"""
    safe_name = "".join(ch for ch in profile_name if ch.isalnum() or ch in ("-", "_")) or "campus"
    path = get_home_dir() / "profiles" / safe_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_profile_browser_data_dir(profile_name: str = "campus") -> Path:
    """获取指定 Profile 专属的持久化浏览器 User Data 目录（与用户日常浏览器隔离）。"""
    path = get_profile_dir(profile_name) / "browser_data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_profile_session_path(profile_name: str = "campus") -> Path:
    """获取指定 Profile 的会话元数据文件路径。"""
    return get_profile_dir(profile_name) / "session.json"


def load_global_config() -> GlobalConfig:
    """加载全局配置，若不存在则创建默认配置。"""
    cfg_path = get_config_path()
    if not cfg_path.exists():
        cfg = GlobalConfig()
        save_global_config(cfg)
        return cfg
    try:
        data: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
        return GlobalConfig.model_validate(data)
    except Exception:
        return GlobalConfig()


def save_global_config(cfg: GlobalConfig) -> None:
    """保存全局配置到磁盘。"""
    cfg_path = get_config_path()
    cfg_path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")


def load_profile_session(profile_name: str = "campus") -> ProfileSessionState:
    """读取指定 Profile 的会话状态。"""
    session_path = get_profile_session_path(profile_name)
    if not session_path.exists():
        return ProfileSessionState(profile_name=profile_name)
    try:
        data = json.loads(session_path.read_text(encoding="utf-8"))
        return ProfileSessionState.model_validate(data)
    except Exception:
        return ProfileSessionState(profile_name=profile_name)


def save_profile_session(state: ProfileSessionState) -> None:
    """持久化保存指定 Profile 的会话状态。"""
    session_path = get_profile_session_path(state.profile_name)
    session_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
