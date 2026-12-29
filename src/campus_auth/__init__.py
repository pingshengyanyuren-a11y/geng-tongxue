"""CampusAuth：独立的中国高校统一身份认证与学术资源单点登录（CARSI / Shibboleth / Portal）底座包。

设计原则：
1. 与上层业务 Agent（如论文检索 CLI / MCP）彻底物理隔离，对业务模块零依赖；
2. 用户首次仅需像 `gh auth login` 一样选择高校并登录一次学校官方统一身份认证，
   本底座即持有学校主 SSO 会话，按需（JIT）自动解锁知网、万方、Nature、IEEE、Elsevier、Springer、Wiley 等全校已购数据库；
3. 内置严格的【学术域名白名单沙盒】，禁止上层 Agent 借用校园会话访问教务、财务、邮箱等校内个人隐私系统。
"""

from campus_auth.broker import CampusAuthBroker
from campus_auth.models import (
    CampusAuthError,
    CampusAuthErrorCode,
    CampusPassportState,
    UniversityProfile,
)
from campus_auth.registry import search_universities, resolve_university
from campus_auth.whitelist import AcademicDomainGuard

__all__ = [
    "AcademicDomainGuard",
    "CampusAuthBroker",
    "CampusAuthError",
    "CampusAuthErrorCode",
    "CampusPassportState",
    "UniversityProfile",
    "resolve_university",
    "search_universities",
]
