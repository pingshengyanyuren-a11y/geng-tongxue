"""学术域名安全白名单沙盒（Academic Domain Whitelist Sandbox）。

核心安全职责：
由于高校统一身份认证（CAS / SSO）的一张主会话票据往往同时具备访问教务选课、成绩单、
财务缴费、校园邮箱、学工系统的权限，本模块在独立认证底座层实施硬性域名隔离：
- 严禁上层 AI Agent 通过认证底座访问任何教务、财务、邮箱、人事等非学术校内业务系统；
- 仅允许访问白名单内的国内外学术出版数据库及标准 SAML/CARSI/CAS 认证握手端点。
"""

from __future__ import annotations

from urllib.parse import urlparse

from campus_auth.models import CampusAuthError, CampusAuthErrorCode

# 允许访问的国内外主流学术数据库根域名后缀白名单
ALLOWED_ACADEMIC_DOMAIN_SUFFIXES: tuple[str, ...] = (
    # 国内学术平台
    "cnki.net",
    "cnki.com.cn",
    "wanfangdata.com.cn",
    "cqvip.com",
    "chinaxiv.org",
    "pubscholar.cn",
    "ncpssd.cn",
    "ncpssd.org",
    "chaoxing.com",
    "duxiu.com",
    "sciencereading.cn",
    "cscd.ac.cn",
    # 国际顶级学术出版商与检索平台
    "doi.org",
    "nature.com",
    "springer.com",
    "springernature.com",
    "biomedcentral.com",
    "sciencedirect.com",
    "elsevier.com",
    "ieee.org",
    "wiley.com",
    "acm.org",
    "acs.org",
    "rsc.org",
    "tandfonline.com",
    "mdpi.com",
    "sagepub.com",
    "oup.com",
    "cambridge.org",
    "science.org",
    "pnas.org",
    "cell.com",
    "aps.org",
    "iop.org",
    "webofknowledge.com",
    "webofscience.com",
    "clarivate.com",
    "scopus.com",
    "ebscohost.com",
    "jstor.org",
    "arxiv.org",
    "biorxiv.org",
    "medrxiv.org",
    "openalex.org",
    "semanticscholar.org",
    "crossref.org",
    "scholar.google.com",
    "scholar.google.com.hk",
    # CARSI 教育网联邦公共网域
    "carsi.edu.cn",
)

# 严禁上层 Agent 访问的校内个人隐私/行政敏感子域名关键词黑名单（最高优先级拦截）
BLOCKED_CAMPUS_SENSITIVE_SUBDOMAINS: tuple[str, ...] = (
    "jwxt.",    # 教务系统
    "jwc.",     # 教务处
    "jiaowu.",  # 教务
    "grade.",   # 成绩查询
    "cw.",      # 财务处
    "cwc.",     # 财务处
    "pay.",     # 缴费平台
    "fee.",     # 学费系统
    "mail.",    # 校园邮箱
    "email.",   # 校园邮箱
    "hr.",      # 人事系统
    "xgxt.",    # 学工系统
    "oa.",      # 校内行政 OA
    "card.",    # 校园一卡通消费隐私
    "ecard.",   # 校园卡
)

# 允许在 `.edu.cn` 高校域名下用于 SSO 认证握手或图书馆资源访问的安全前缀特征
ALLOWED_CAMPUS_AUTH_AND_LIB_KEYWORDS: tuple[str, ...] = (
    "idp",
    "authserver",
    "cas",
    "sso",
    "iam",
    "pass",
    "login",
    "oauth",
    "shibboleth",
    "lib",
    "library",
    "webvpn",
    "vpn",
    "proxy",
    "ezproxy",
    "mynew.",
    "my.",
)


class AcademicDomainGuard:
    """学术资源访问安全白名单守卫。"""

    @staticmethod
    def is_url_permitted(url: str) -> tuple[bool, str]:
        """校验目标 URL 是否符合学术域名白名单与校内敏感系统隔离规范。

        返回 (是否放行, 原因说明)。
        """
        raw = (url or "").strip()
        if raw in ("about:blank", ""):
            return True, "空白初始化页"

        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https"):
            return False, f"禁止非 HTTP/HTTPS 协议访问：{parsed.scheme}"

        host = (parsed.hostname or "").lower()
        if not host:
            return False, "无效的目标主机名"

        # 1. 最高优先级黑名单：无条件拦截校内教务、财务、邮箱、一卡通等隐私子域名
        for sensitive in BLOCKED_CAMPUS_SENSITIVE_SUBDOMAINS:
            if host.startswith(sensitive) or f".{sensitive}" in host:
                return False, f"安全沙盒已拦截校内非学术敏感系统域名：{host}"

        # 2. 检查是否命中全球学术数据库白名单域名
        for suffix in ALLOWED_ACADEMIC_DOMAIN_SUFFIXES:
            if host == suffix or host.endswith(f".{suffix}"):
                return True, f"命中白名单学术域名 ({suffix})"

        # 3. 检查是否为高校 (.edu.cn / .ac.cn / .edu) 的统一身份认证 IdP、图书馆或 WebVPN 网关
        if host.endswith((".edu.cn", ".ac.cn", ".edu", ".edu.hk", ".edu.mo")):
            if any(k in host or k in parsed.path.lower() for k in ALLOWED_CAMPUS_AUTH_AND_LIB_KEYWORDS):
                return True, f"允许高校统一认证 / 图书馆网关握手 ({host})"
            return False, f"禁止通过 Agent 会话访问非图书馆/非认证类校内网站：{host}"

        return False, f"域名 '{host}' 不在受信任的学术数据库白名单内"

    @classmethod
    def assert_permitted(cls, url: str) -> None:
        """断言 URL 合法；若命中敏感校内系统或非学术域名则立即抛出 SECURITY_DOMAIN_BLOCKED。"""
        ok, reason = cls.is_url_permitted(url)
        if not ok:
            raise CampusAuthError(
                CampusAuthErrorCode.SECURITY_DOMAIN_BLOCKED,
                reason,
                action_hint="CampusAuth 安全沙盒仅允许代理学术数据库与图书馆资源请求，已物理阻断对教务、财务、邮箱等校内系统的访问。",
                details={"blocked_url": url},
            )
