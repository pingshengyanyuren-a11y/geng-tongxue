"""独立校园认证底座（campus_auth）的数据契约与异常协议。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class CampusAuthErrorCode(str, Enum):
    """校园认证底座标准错误码。"""

    NOT_LOGGED_IN = "NOT_LOGGED_IN"
    SCHOOL_NOT_FOUND = "SCHOOL_NOT_FOUND"
    SECURITY_DOMAIN_BLOCKED = "SECURITY_DOMAIN_BLOCKED"
    HUMAN_VERIFICATION_REQUIRED = "HUMAN_VERIFICATION_REQUIRED"
    BROWSER_UNAVAILABLE = "BROWSER_UNAVAILABLE"
    SSO_HANDSHAKE_TIMEOUT = "SSO_HANDSHAKE_TIMEOUT"


class CampusAuthError(Exception):
    """校园认证与安全沙盒异常。"""

    def __init__(
        self,
        code: CampusAuthErrorCode,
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


class UniversityProfile(BaseModel):
    """单所高校的统一身份认证与 CARSI 联邦节点元数据。"""

    name_zh: str = Field(description="高校中文全称，例如 '清华大学'")
    name_en: str = Field(default="", description="高校标准英文名称，例如 'Tsinghua University'")
    pinyin: str = Field(default="", description="拼音检索键，例如 'qinghuadaxue'")
    aliases: list[str] = Field(default_factory=list, description="常用简称，例如 ['清华', 'thu']")
    idp_entity_id: str = Field(
        default="",
        description="全球标准 CARSI / Shibboleth IdP EntityID，例如 'https://idp.tsinghua.edu.cn/idp/shibboleth'",
    )
    portal_url: str = Field(default="", description="学校官方信息门户或官网登录入口 URL")
    library_url: str = Field(default="", description="学校图书馆主页 URL")


class CampusPassportState(BaseModel):
    """本地持久化的校园学术通行证状态（对标 ~/.config/gh/hosts.yml）。"""

    profile_name: str = "campus"
    logged_in: bool = False
    university: UniversityProfile | None = None
    browser_pid: int | None = None
    cdp_port: int | None = None
    browser_executable: str = ""
    authenticated_at: str = ""
    unlocked_resources: dict[str, str] = Field(
        default_factory=dict,
        description="已通过 JIT 单点登录自动解锁的数据库及激活时间，如 {'cnki': '2026-12-11T...', 'nature': '...'}",
    )
