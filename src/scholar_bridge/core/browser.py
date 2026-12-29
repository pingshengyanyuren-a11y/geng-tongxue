"""校园门户浏览器会话桥接引擎（Browser-Bridge Driver）。

核心职责：
1. 自动探测本地已安装的原生 Google Chrome 或 Microsoft Edge（零内核下载）；
2. 启动或热连接（CDP 127.0.0.1）绑定到独立持久化 Profile 的可见浏览器进程，
   完美保留校园图书馆 WebVPN、CARSI 或省市图书馆 SSO 的内存及持久化会话；
3. 内置严格的安全与合规门禁检测：一旦发现平台弹出安全验证/验证码或门户会话过期重定向，
   立即中止自动化操作并返回结构化状态码交由人类用户在可见窗口确认，绝不尝试绕过；
4. 提供兼容 CDP 模式的双保险文件下载器与同源 URL 解析工具。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import shutil
import time
from typing import AsyncIterator, Callable, Coroutine, Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from campus_auth.broker import CampusAuthBroker, discover_system_browser, is_cdp_port_alive
from campus_auth.models import CampusAuthError, CampusAuthErrorCode
from campus_auth.whitelist import AcademicDomainGuard
from scholar_bridge.core.config import (
    ProfileSessionState,
    load_profile_session,
    save_profile_session,
)
from scholar_bridge.core.http_client import probe_json_endpoint
from scholar_bridge.core.models import ErrorCode, ScholarBridgeError

# 安全验证/人机挑战特征词（命中时必须立即暂停并交由人工确认，严禁自动点击或绕过）
VERIFICATION_URL_PATTERNS: tuple[str, ...] = (
    "/verify/",
    "captcha",
    "secverify",
    "slider",
    "anticrawler",
    "waf_verify",
    "/sorry/index",
    "ipv4.google.com/sorry",
)

VERIFICATION_TEXT_MARKERS: tuple[str, ...] = (
    "拖动下方滑块",
    "请完成安全验证",
    "点击按钮进行验证",
    "访问过于频繁，请完成验证",
    "人机身份验证",
    "请输入图形验证码",
    "安全验证 - 中国知网",
    "请证明您不是机器人",
    "unusual traffic from your computer network",
    "I'm not a robot",
)

# 校园网统一身份认证 / WebVPN 登录拦截页 URL 与标题特征
PORTAL_LOGIN_URL_PATTERNS: tuple[str, ...] = (
    "/authserver/login",
    "/cas/login",
    "/idp/profile/saml2",
    "webvpn_login",
    "/wengine-auth/login",
    "/portal/login",
    "fsso.cnki.net/login",
)

PORTAL_LOGIN_TITLE_MARKERS: tuple[str, ...] = (
    "统一身份认证",
    "智慧校园登录",
    "WebVPN登录",
    "CARSI资源共享",
    "电子资源校外访问系统",
    "单点登录",
)


def map_campus_auth_error(err: CampusAuthError) -> ScholarBridgeError:
    """将独立认证底座 CampusAuthError 映射为上层论文模块统一的 ScholarBridgeError。"""
    code_map = {
        CampusAuthErrorCode.NOT_LOGGED_IN: ErrorCode.AUTH_REQUIRED,
        CampusAuthErrorCode.HUMAN_VERIFICATION_REQUIRED: ErrorCode.HUMAN_VERIFICATION_REQUIRED,
        CampusAuthErrorCode.BROWSER_UNAVAILABLE: ErrorCode.BROWSER_UNAVAILABLE,
        CampusAuthErrorCode.SECURITY_DOMAIN_BLOCKED: ErrorCode.PROVIDER_ERROR,
        CampusAuthErrorCode.SCHOOL_NOT_FOUND: ErrorCode.INVALID_URI,
        CampusAuthErrorCode.SSO_HANDSHAKE_TIMEOUT: ErrorCode.AUTH_REQUIRED,
    }
    return ScholarBridgeError(
        code_map.get(err.code, ErrorCode.AUTH_REQUIRED),
        err.message,
        action_hint=err.action_hint,
        details=err.details,
    )


def discover_local_browser(preferred: str = "auto") -> str:
    """委托独立认证底座 `campus_auth` 查找本地 Chrome 或 Edge 可执行文件路径。"""
    try:
        return discover_system_browser(preferred)
    except CampusAuthError as err:
        raise map_campus_auth_error(err) from err


async def is_cdp_alive(port: int | None) -> dict[str, Any] | None:
    """检查本地指定端口上的浏览器 CDP 实例是否正在运行。"""
    if not port:
        return None
    return await probe_json_endpoint(f"http://127.0.0.1:{port}/json/version", timeout_sec=1.5)


async def ensure_persistent_browser(
    profile_name: str = "campus",
    start_url: str = "about:blank",
) -> tuple[ProfileSessionState, str]:
    """统一委托独立认证底座 `CampusAuthBroker` 启动或复用受学术白名单沙盒保护的持久化浏览器。"""
    broker = CampusAuthBroker(profile_name=profile_name)
    try:
        passport_state, endpoint = await broker.ensure_browser_running(start_url=start_url)
    except CampusAuthError as err:
        raise map_campus_auth_error(err) from err

    state = load_profile_session(profile_name)
    state.browser_pid = passport_state.browser_pid
    state.cdp_port = passport_state.cdp_port
    state.browser_executable = passport_state.browser_executable
    save_profile_session(state)
    return state, endpoint


@asynccontextmanager
async def connect_profile_browser(
    profile_name: str = "campus",
    auto_launch: bool = True,
    start_url: str = "about:blank",
) -> AsyncIterator[tuple[Browser, BrowserContext, ProfileSessionState]]:
    """通过独立认证底座 `CampusAuthBroker` 连接共享的高校通行证持久化浏览器会话。"""
    try:
        AcademicDomainGuard.assert_permitted(start_url)
    except CampusAuthError as err:
        raise map_campus_auth_error(err) from err

    broker = CampusAuthBroker(profile_name=profile_name)
    passport = broker.load_state()
    state = load_profile_session(profile_name)

    # 优先读取 CampusAuthBroker 的活跃 CDP 端口，确保与 `campus-auth login` 100% 共享同一浏览器会话
    active_port = passport.cdp_port if await is_cdp_port_alive(passport.cdp_port) else state.cdp_port
    if not await is_cdp_port_alive(active_port):
        if not auto_launch:
            raise ScholarBridgeError(
                ErrorCode.AUTH_REQUIRED,
                f"校园通行证 Profile '{profile_name}' 当前没有运行中的已认证浏览器会话。",
                action_hint="请先运行 `campus-auth login`（或 `acad auth login`）登录您的学校统一身份认证。",
            )
        state, endpoint = await ensure_persistent_browser(profile_name=profile_name, start_url=start_url)
    else:
        state.cdp_port = active_port
        save_profile_session(state)
        endpoint = f"http://127.0.0.1:{active_port}"

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(endpoint)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        try:
            yield browser, context, state
        finally:
            pass


def inspect_html_for_security_gate(
    url: str,
    title: str,
    visible_text_sample: str,
    has_password_input: bool = False,
) -> ScholarBridgeError | None:
    """纯函数：检测页面是否落入安全验证拦截页或校园门户未登录页。

    严格遵守安全准则：一旦识别到验证码/人机验证，立即返回异常对象中止自动化，绝不绕过。
    """
    lower_url = url.lower()
    lower_title = title.strip()
    sample = visible_text_sample[:2500]

    # 1. 检测平台验证码 / 滑块 / 人机验证门禁
    if any(pat in lower_url for pat in VERIFICATION_URL_PATTERNS) or any(
        marker in sample or marker in lower_title for marker in VERIFICATION_TEXT_MARKERS
    ):
        return ScholarBridgeError(
            ErrorCode.HUMAN_VERIFICATION_REQUIRED,
            "检测到目标平台弹出安全验证页面，CLI 已立即停止自动化请求以保护您的账号安全。",
            action_hint="请切换到已打开的浏览器窗口手动完成页面验证，验证通过后再重新运行命令。",
            details={"current_url": url, "page_title": title},
        )

    # 2. 检测校园网统一身份认证 / WebVPN 会话超时重定向登录页
    if any(pat in lower_url for pat in PORTAL_LOGIN_URL_PATTERNS) or (
        has_password_input and any(marker in lower_title or marker in sample for marker in PORTAL_LOGIN_TITLE_MARKERS)
    ):
        return ScholarBridgeError(
            ErrorCode.AUTH_REQUIRED,
            "当前校园门户 / WebVPN 会话尚未登录或已超时过期（页面处于统一身份认证登录页）。",
            action_hint="请在已打开的浏览器窗口（或运行 `acad auth login`）完成校园门户认证并进入目标数据库后再试。",
            details={"current_url": url, "page_title": title},
        )

    return None


async def assert_page_clear_of_gates(page: Page) -> None:
    """在每次关键导航或检索后检查当前页面是否触发了安全验证或登录过期。"""
    url = page.url
    try:
        title = await page.title()
    except Exception:
        title = ""
    try:
        body_text = await page.evaluate(
            "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 2500) : '')"
        )
        has_pwd = await page.evaluate(
            "() => Boolean(document.querySelector('input[type=\"password\"]'))"
        )
    except Exception:
        body_text = ""
        has_pwd = False

    gate_error = inspect_html_for_security_gate(
        url=url,
        title=title,
        visible_text_sample=str(body_text or ""),
        has_password_input=bool(has_pwd),
    )
    if gate_error is not None:
        raise gate_error


def infer_access_mode(url: str, institution_name: str = "") -> str:
    """根据当前已授权数据库标签页的真实域名与机构名推断校园接入模式。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()

    if not host:
        return "unknown"
    # WebVPN / 图书馆反向代理特征：域名不是目标数据库官方域名（含 webvpn, vpn, libproxy, ezproxy, edu.cn 等）
    if any(k in host for k in ("webvpn", "libproxy", "ezproxy", "wrdvpn", "vpn.")) or host.endswith(".edu.cn"):
        return "webvpn"
    if institution_name and "图书馆" in institution_name and not any(
        u in institution_name for u in ("大学", "学院", "校区", "研究院", "研究所")
    ):
        return "public_library"
    if institution_name:
        return "direct_ip_or_carsi"
    return "direct_or_guest"


def resolve_portal_url(base_page_url: str, href: str) -> str:
    """在保持校园 WebVPN / 反向代理路径前缀的前提下安全解析相对链接。"""
    raw = (href or "").strip()
    if not raw or raw.startswith("javascript:"):
        return ""
    return urljoin(base_page_url, raw)


async def download_file_via_action(
    context: BrowserContext,
    page: Page,
    trigger_coro: Callable[[], Coroutine[Any, Any, None]],
    dest_dir: Path,
    filename_stem: str,
    timeout_ms: int = 45000,
) -> Path:
    """在 CDP 持久化浏览器上下文中触发文件下载并可靠保存到目标目录。

    同时启用 CDP 下载目录兜底与 Playwright expect_download 事件捕获双保险。
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = dest_dir / ".staging_dl"
    staging_dir.mkdir(parents=True, exist_ok=True)

    # 通过 CDP Session 允许下载并指定临时落地目录
    cdp_session = None
    try:
        cdp_session = await context.new_cdp_session(page)
        await cdp_session.send(
            "Page.setDownloadBehavior",
            {"behavior": "allow", "downloadPath": str(staging_dir.resolve())},
        )
    except Exception:
        pass

    before_files = {p.name: p.stat().st_mtime for p in staging_dir.glob("*") if p.is_file()}

    try:
        async with page.expect_download(timeout=timeout_ms) as dl_info:
            await trigger_coro()
        download = await dl_info.value
        suggested = download.suggested_filename or f"{filename_stem}.pdf"
        ext = Path(suggested).suffix or ".pdf"
        final_path = dest_dir / f"{filename_stem}{ext}"
        await download.save_as(str(final_path))
        return final_path
    except Exception as exc:
        # 兜底检查：部分版本 Chrome 在 CDP setDownloadBehavior 下直接把文件写入了 staging_dir
        deadline = time.time() + 8.0
        while time.time() < deadline:
            # 若存在正在下载的 .crdownload 则继续等待
            in_progress = list(staging_dir.glob("*.crdownload"))
            candidates = [
                p
                for p in staging_dir.glob("*")
                if p.is_file()
                and not p.name.endswith(".crdownload")
                and (p.name not in before_files or p.stat().st_mtime > before_files[p.name])
            ]
            if candidates and not in_progress:
                newest = max(candidates, key=lambda p: p.stat().st_mtime)
                ext = newest.suffix or ".pdf"
                final_path = dest_dir / f"{filename_stem}{ext}"
                shutil.move(str(newest), str(final_path))
                return final_path
            await asyncio.sleep(0.5)

        # 检查是否是因为点击下载弹出了安全验证或登录过期新窗口
        for ctx_page in context.pages[-2:]:
            await assert_page_clear_of_gates(ctx_page)

        raise ScholarBridgeError(
            ErrorCode.FULLTEXT_UNAVAILABLE,
            f"全文文件下载未能在预期时间内完成：{exc}",
            action_hint="请确认您当前的校园图书馆账号具备该库全文下载权限，并在打开的浏览器窗口检查是否弹出了登录提示。",
        ) from exc
    finally:
        if cdp_session is not None:
            try:
                await cdp_session.detach()
            except Exception:
                pass
