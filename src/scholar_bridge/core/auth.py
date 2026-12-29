"""校园图书馆 / 门户认证与会话生命周期管理模块（`acad auth` 核心逻辑）。

支持四大校园接入方式的引导登录、外部 CDP 挂载、门户动态基址书签自动嗅探及健康诊断：
1. 校园网内网 / 系统 VPN 直连（默认打开 https://kns.cnki.net/kns8s/）
2. CARSI 高校联盟校外免 VPN 扫码认证（默认打开 https://fsso.cnki.net/）
3. 学校图书馆 WebVPN 导航门户跳转（传入 --portal-url https://lib.xxx.edu.cn，自动追踪新开标签页）
4. 省市公共图书馆读者门户 SSO 跳转
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page

from scholar_bridge.core.browser import (
    connect_profile_browser,
    discover_local_browser,
    infer_access_mode,
    inspect_html_for_security_gate,
    is_cdp_alive,
)
from scholar_bridge.core.config import (
    PlatformBookmark,
    get_home_dir,
    load_global_config,
    load_profile_session,
    save_profile_session,
)
from scholar_bridge.core.limiter import PoliteRateLimiter
from scholar_bridge.core.models import AuthStatus, ErrorCode, ScholarBridgeError

# 高校门户与 CARSI 通用快捷入口预设
CAMPUS_PORTAL_PRESETS: dict[str, str] = {
    "carsi-cnki": "https://fsso.cnki.net/",
    "carsi-wanfang": "https://fsso.wanfangdata.com.cn/",
}

# 各数据源平台的推荐直连与 CARSI 入口地址，以及用于自动嗅探已登录标签页的特征规则
PROVIDER_PORTAL_SPECS: dict[str, dict[str, Any]] = {
    "cnki": {
        "name": "中国知网 (CNKI)",
        "direct_url": "https://www.cnki.net/",
        "carsi_url": "https://fsso.cnki.net/",
        "url_keywords": ("kns.cnki.net", "kns-cnki-net", "www.cnki.net", "/kns8", "/kcms2/"),
        "title_keywords": ("中国知网", "CNKI"),
        "inst_js_extractor": """() => {
            const selectors = [
                '.ecp_header_unitName',
                '#ecpHeaderContainer .ecp_header_unitName',
                '#Ecp_loginShowName1',
                '#Ecp_loginShowName',
                '.ecp_login-user',
                '.login-user-name',
                '#headerBox .username',
                '.head-right .org-name',
                'a[id*="loginShowName"]'
            ];
            for (const sel of selectors) {
                const el = document.querySelector(sel);
                if (el && el.innerText && el.innerText.trim()) {
                    return el.innerText.trim();
                }
            }
            const bodyText = document.body ? document.body.innerText.slice(0, 1200) : '';
            const m = bodyText.match(/欢迎[您,]?\\s*([^\\n\\r|｜退出登录]{2,28}(?:大学|学院|图书馆|研究院|研究所|中心|医院))/);
            return m ? m[1].trim() : '';
        }""",
    },
    "wanfang": {
        "name": "万方数据 (Wanfang Data)",
        "direct_url": "https://www.wanfangdata.com.cn/",
        "carsi_url": "https://fsso.wanfangdata.com.cn/",
        "url_keywords": ("wanfangdata.com.cn", "wanfangdata-com-cn"),
        "title_keywords": ("万方数据", "Wanfang"),
        "inst_js_extractor": """() => {
            const selectors = [
                '.institution-name',
                '.org-name',
                '.login-org',
                '.header-right .user-name',
                '.wf-header .org',
                'span[class*="org"]'
            ];
            for (const sel of selectors) {
                const el = document.querySelector(sel);
                if (el && el.innerText && el.innerText.trim()) {
                    return el.innerText.trim();
                }
            }
            return '';
        }""",
    },
    "nature": {
        "name": "Nature / Springer Nature (高校机构认证)",
        "direct_url": "https://www.nature.com/",
        "carsi_url": "https://wayf.springernature.com/?redirect_uri=https%3A%2F%2Fwww.nature.com%2F",
        "url_keywords": ("www.nature.com", "link.springer.com", "nature-com"),
        "title_keywords": ("Nature", "Springer"),
        "inst_js_extractor": """() => {
            const bodyText = document.body ? document.body.innerText.slice(0, 4000) : '';
            const m1 = bodyText.match(/Access provided by\\s+([^\\n\\r|.]{2,60})/i);
            if (m1) return m1[1].trim();
            const m2 = bodyText.match(/full access to this article via\\s+([^\\n\\r|.]{2,60})/i);
            if (m2) return m2[1].trim();
            const el = document.querySelector('[data-test="institutional-branding"], .c-header__institution');
            return el && el.innerText ? el.innerText.trim() : '';
        }""",
    },
    "gscholar": {
        "name": "Google Scholar (谷歌学术)",
        "direct_url": "https://scholar.google.com/",
        "carsi_url": "https://scholar.google.com/",
        "url_keywords": ("scholar.google.",),
        "title_keywords": ("Google Scholar", "Google 学术"),
        "inst_js_extractor": "() => 'Google Scholar Session'",
    },
}


def _matches_provider_page(url: str, title: str, provider: str = "cnki") -> bool:
    """判断某个浏览器标签页是否已经进入了目标数据库（排除了中间认证登录页）。"""
    spec = PROVIDER_PORTAL_SPECS.get(provider, PROVIDER_PORTAL_SPECS["cnki"])
    lower_url = url.lower()
    if not lower_url.startswith(("http://", "https://")):
        return False
    # 排除 CARSI 选择学校中间页及统一身份认证登录框
    if "fsso.cnki.net" in lower_url and "/kns" not in lower_url:
        return False
    gate = inspect_html_for_security_gate(url=url, title=title, visible_text_sample="")
    if gate is not None:
        return False

    if any(kw in lower_url for kw in spec["url_keywords"]):
        return True
    if any(kw.lower() in title.lower() for kw in spec["title_keywords"]):
        return True
    return False


async def sniff_provider_tab(context: BrowserContext, provider: str = "cnki") -> tuple[Page | None, str]:
    """在当前浏览器所有打开的标签页中嗅探已进入目标数据库的标签页及机构名称。"""
    spec = PROVIDER_PORTAL_SPECS.get(provider, PROVIDER_PORTAL_SPECS["cnki"])
    matched_page: Page | None = None
    institution = ""

    # 倒序扫描（最新点开的数据库标签页通常在最右侧）
    for page in reversed(context.pages):
        url = page.url
        try:
            title = await page.title()
        except Exception:
            title = ""
        if not _matches_provider_page(url, title, provider=provider):
            continue
        matched_page = page
        try:
            inst_val = await page.evaluate(spec["inst_js_extractor"])
            if isinstance(inst_val, str) and inst_val.strip():
                institution = inst_val.strip()
                break
        except Exception:
            pass

    return matched_page, institution


def build_bookmark_from_page(url: str, institution: str, provider: str = "cnki") -> PlatformBookmark:
    """根据嗅探到的真实数据库页面 URL 构建动态门户书签（自动兼容 WebVPN 路径前缀）。"""
    parsed = urlparse(url)
    active_origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    access_mode = infer_access_mode(url, institution_name=institution)

    # 若当前停留在知网详情页或其他子页，尽量归一到同一网关下的检索入口；若在 WebVPN 下则直接保留有效入口 URL
    entry_url = url
    if access_mode != "webvpn" and "cnki.net" in (parsed.hostname or "").lower():
        entry_url = "https://kns.cnki.net/kns8s/"

    return PlatformBookmark(
        provider=provider,
        entry_url=entry_url,
        active_origin=active_origin,
        access_mode=access_mode,
        institution_name=institution,
        verified_at=datetime.now(timezone.utc).isoformat(),
    )


async def interactive_portal_login(
    profile_name: str = "campus",
    provider: str = "cnki",
    mode: str = "auto",
    portal_url: str | None = None,
    wait_seconds: int = 180,
    require_institution: bool = False,
) -> AuthStatus:
    """打开可见持久化浏览器，引导用户通过校园门户/CARSI/WebVPN 登录并自动嗅探绑定会话。"""
    spec = PROVIDER_PORTAL_SPECS.get(provider, PROVIDER_PORTAL_SPECS["cnki"])
    existing_state = load_profile_session(profile_name)
    saved_bm = existing_state.bookmarks.get(provider)

    if portal_url:
        target_start_url = portal_url.strip()
    elif mode == "carsi":
        target_start_url = spec["carsi_url"]
    elif saved_bm and saved_bm.entry_url:
        target_start_url = saved_bm.entry_url
    else:
        target_start_url = spec["direct_url"]

    async with connect_profile_browser(
        profile_name=profile_name,
        auto_launch=True,
        start_url=target_start_url,
    ) as (_, context, state):
        # 如果浏览器之前已打开但没有任何匹配页，主动新开一个引导页
        page, inst = await sniff_provider_tab(context, provider=provider)
        if page is None:
            first_blank = next((p for p in context.pages if p.url in ("about:blank", "chrome://newtab/", "edge://newtab/")), None)
            nav_page = first_blank or await context.new_page()
            try:
                await nav_page.goto(target_start_url, wait_until="domcontentloaded", timeout=25000)
            except Exception:
                pass

        deadline = time.time() + max(5, wait_seconds)
        best_page: Page | None = None
        best_inst = ""

        while time.time() < deadline:
            page, inst = await sniff_provider_tab(context, provider=provider)
            if page is not None:
                best_page = page
                best_inst = inst
                # 如果已识别到机构名称（如“XX大学”），立即自动完成绑定！
                if inst:
                    break
                # 若不强制要求机构标识且用户本身就在校园网/游客可检索页，等 4 秒观察是否有异步加载的机构名
                if not require_institution and mode not in ("carsi", "webvpn") and not portal_url:
                    await asyncio.sleep(2.5)
                    _, retry_inst = await sniff_provider_tab(context, provider=provider)
                    if retry_inst:
                        best_inst = retry_inst
                    break
            await asyncio.sleep(1.5)

        if best_page is None:
            return AuthStatus(
                profile=profile_name,
                provider=provider,
                authenticated=False,
                browser_running=True,
                cdp_endpoint=f"http://127.0.0.1:{state.cdp_port}",
                message=(
                    f"浏览器窗口已打开，但在 {wait_seconds} 秒等待期内尚未检测到进入 {spec['name']} 页面。"
                    "您可以继续在该浏览器窗口完成校园门户登录并点进知网，随后运行 `acad auth status` 自动完成绑定。"
                ),
            )

        bookmark = build_bookmark_from_page(best_page.url, best_inst, provider=provider)
        state = load_profile_session(profile_name)
        state.bookmarks[provider] = bookmark
        save_profile_session(state)

        auth_ok = bool(best_inst) or bookmark.access_mode == "webvpn"
        msg = (
            f"已成功绑定 {spec['name']} 会话（机构：{best_inst or '已通过门户隧道接入'}，模式：{bookmark.access_mode}）。"
            if auth_ok
            else f"已连接 {spec['name']} 页面（当前未检测到机构登录名，可正常检索摘要；如需下载付费全文请在已打开的浏览器窗口完成校园登录）。"
        )
        return AuthStatus(
            profile=profile_name,
            provider=provider,
            authenticated=True,
            access_mode=bookmark.access_mode,
            active_origin=bookmark.active_origin,
            entry_url=bookmark.entry_url,
            institution_name=best_inst,
            browser_running=True,
            cdp_endpoint=f"http://127.0.0.1:{state.cdp_port}",
            current_page_url=best_page.url,
            message=msg,
        )


def read_chrome_devtools_active_port() -> int | None:
    """读取 Google Chrome 官方标准 DevToolsActivePort 文件中的调试端口号（需用户在 chrome://inspect/#remote-debugging 开启）。"""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if not local_app_data:
        return None
    port_file = Path(local_app_data) / "Google/Chrome/User Data/DevToolsActivePort"
    if not port_file.exists():
        return None
    try:
        lines = [ln.strip() for ln in port_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if lines and lines[0].isdigit():
            return int(lines[0])
    except Exception:
        return None
    return None


async def attach_existing_cdp_browser(
    cdp_port: int | None = None,
    profile_name: str = "campus",
    provider: str = "cnki",
) -> AuthStatus:
    """挂载用户自己已开启远程调试的 Chrome/Edge 浏览器会话（未指定端口时自动读取官方 DevToolsActivePort）。"""
    resolved_port = cdp_port if cdp_port is not None else read_chrome_devtools_active_port()
    if not resolved_port:
        raise ScholarBridgeError(
            ErrorCode.BROWSER_UNAVAILABLE,
            "未指定 --cdp-port，且未检测到默认 Chrome 的 DevToolsActivePort 文件。",
            action_hint="请在 Chrome 地址栏打开 `chrome://inspect/#remote-debugging` 开启远程调试，或直接使用 `campus-auth login --school \"<您的高校>\"` 启动托管浏览器。",
        )
    alive = await is_cdp_alive(resolved_port)
    if not alive:
        raise ScholarBridgeError(
            ErrorCode.BROWSER_UNAVAILABLE,
            f"无法连接到本地 CDP 端口 127.0.0.1:{resolved_port}。",
            action_hint=f"请确认目标浏览器仍在运行且已开启远程调试端口 {resolved_port}，或直接使用 `acad auth login` 由本工具自动托管浏览器。",
        )

    state = load_profile_session(profile_name)
    state.cdp_port = resolved_port
    save_profile_session(state)
    return await get_provider_auth_status(profile_name=profile_name, provider=provider)


async def get_provider_auth_status(
    profile_name: str = "campus",
    provider: str = "cnki",
) -> AuthStatus:
    """非阻塞检查指定 Profile 与数据源当前的浏览器存活及校园认证状态。"""
    state = load_profile_session(profile_name)
    alive = await is_cdp_alive(state.cdp_port)
    saved_bm = state.bookmarks.get(provider)

    if not alive:
        return AuthStatus(
            profile=profile_name,
            provider=provider,
            authenticated=False,
            access_mode=saved_bm.access_mode if saved_bm else "unknown",
            active_origin=saved_bm.active_origin if saved_bm else "",
            entry_url=saved_bm.entry_url if saved_bm else "",
            institution_name=saved_bm.institution_name if saved_bm else "",
            browser_running=False,
            message=(
                "后台持久化浏览器当前未运行。"
                + (
                    f"已保存历史门户入口 ({saved_bm.active_origin})，执行检索或运行 `acad auth login` 将自动唤醒。"
                    if saved_bm
                    else "请先运行 `acad auth login` 登录校园图书馆门户。"
                )
            ),
        )

    async with connect_profile_browser(profile_name=profile_name, auto_launch=False) as (_, context, live_state):
        page, inst = await sniff_provider_tab(context, provider=provider)
        if page is not None:
            bm = build_bookmark_from_page(page.url, inst or (saved_bm.institution_name if saved_bm else ""), provider=provider)
            live_state.bookmarks[provider] = bm
            save_profile_session(live_state)
            return AuthStatus(
                profile=profile_name,
                provider=provider,
                authenticated=True,
                access_mode=bm.access_mode,
                active_origin=bm.active_origin,
                entry_url=bm.entry_url,
                institution_name=bm.institution_name,
                browser_running=True,
                cdp_endpoint=f"http://127.0.0.1:{live_state.cdp_port}",
                current_page_url=page.url,
                message=f"会话在线（机构：{bm.institution_name or '未显示机构名/公共访问'}，模式：{bm.access_mode}）。",
            )

    return AuthStatus(
        profile=profile_name,
        provider=provider,
        authenticated=bool(saved_bm),
        access_mode=saved_bm.access_mode if saved_bm else "unknown",
        active_origin=saved_bm.active_origin if saved_bm else "",
        entry_url=saved_bm.entry_url if saved_bm else "",
        institution_name=saved_bm.institution_name if saved_bm else "",
        browser_running=True,
        cdp_endpoint=f"http://127.0.0.1:{state.cdp_port}",
        message="浏览器在线，当前未打开目标数据库标签页（调用检索命令时将自动按已存门户书签打开）。",
    )


async def run_environment_doctor(profile_name: str = "campus", provider: str = "cnki") -> dict[str, Any]:
    """执行全方位环境与会话健康巡检（`acad auth doctor`）。"""
    cfg = load_global_config()
    report: dict[str, Any] = {
        "ok": True,
        "home_dir": str(get_home_dir()),
        "profile": profile_name,
        "provider": provider,
    }
    try:
        browser_exe = discover_local_browser(cfg.preferred_browser)
        report["browser_discovered"] = True
        report["browser_executable"] = browser_exe
    except ScholarBridgeError as err:
        report["ok"] = False
        report["browser_discovered"] = False
        report["browser_error"] = err.message

    auth_status = await get_provider_auth_status(profile_name=profile_name, provider=provider)
    report["auth_status"] = auth_status.model_dump()

    limiter = PoliteRateLimiter()
    report["download_quota"] = limiter.get_quota_summary(provider=provider)
    return report
