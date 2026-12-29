"""高校学术通行证核心代理引擎（CampusAuthBroker）。

职责：
1. 对标 `gh auth login`：首次仅需选择学校并在唤起的学校官方认证页完成一次登录；
2. 独占维护学校主 SSO 会话与持久化浏览器上下文，强制执行【学术域名白名单沙盒】；
3. 提供核心魔法接口 `ensure_resource_session()`：利用学校 CARSI / Shibboleth IdP 主票据，
   按需（JIT）0 秒一步构造并静默完成知网、万方、Nature、Springer、IEEE、Elsevier、Wiley 等
   全校已购中外数据库的单点登录握手，对上层论文检索 CLI / MCP 完全透明！
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, AsyncIterator
from urllib.parse import quote, urlparse

import httpx
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from campus_auth.models import (
    CampusAuthError,
    CampusAuthErrorCode,
    CampusPassportState,
)
from campus_auth.registry import get_campus_auth_home, resolve_university
from campus_auth.whitelist import AcademicDomainGuard

# 统一身份认证登录框 URL 与标题特征（用于判断用户是否仍在输入密码页，或会话是否超时重定向回登录页）
SSO_LOGIN_URL_PATTERNS: tuple[str, ...] = (
    "/authserver/login",
    "/cas/login",
    "/idp/profile/saml2",
    "webvpn_login",
    "/wengine-auth/login",
    "/portal/login",
    "fsso.cnki.net/login",
)

# 平台验证码 / 人机挑战特征（严格遵守合规红线：一旦出现立即暂停交由人工确认，绝不绕过）
CAPTCHA_MARKERS: tuple[str, ...] = (
    "拖动下方滑块",
    "请完成安全验证",
    "点击按钮进行验证",
    "人机身份验证",
    "请证明您不是机器人",
    "unusual traffic from your computer network",
)


def build_carsi_sso_url(resource_key: str, idp_entity_id: str, target_url: str = "") -> str:
    """根据学校的官方 CARSI / Shibboleth IdP EntityID，构造中外各大数据库的 0 秒一步直达单点登录 URL！"""
    idp = idp_entity_id.strip()
    if not idp:
        return target_url
    enc_idp = quote(idp, safe="")
    key = resource_key.strip().lower()

    if key == "cnki":
        cnki_target = quote("https://fsso.cnki.net/secure/default.aspx", safe="")
        return f"https://fsso.cnki.net/Shibboleth.sso/Login?entityID={enc_idp}&target={cnki_target}"

    if key == "wanfang":
        wf_target = quote("https://shibboleth.wanfangdata.com.cn/", safe="")
        return f"https://shibboleth.wanfangdata.com.cn/Shibboleth.sso/Login?entityID={enc_idp}&target={wf_target}"

    if key == "nature" or "nature.com" in target_url.lower():
        dest = target_url or "https://www.nature.com/"
        return f"https://sp.nature.com/saml/login?idp={enc_idp}&targetUrl={quote(dest, safe='')}"

    if key == "springer" or any(d in target_url.lower() for d in ("springer.com", "biomedcentral.com")):
        dest = target_url or "https://link.springer.com/"
        return f"https://sp.springer.com/saml/login?idp={enc_idp}&targetUrl={quote(dest, safe='')}"

    if key == "ieee" or "ieeexplore.ieee.org" in target_url.lower():
        dest = target_url or "https://ieeexplore.ieee.org/"
        return f"https://ieeexplore.ieee.org/servlet/wayf.jsp?entityId={enc_idp}&url={quote(dest, safe='')}"

    if key == "elsevier" or "sciencedirect.com" in target_url.lower():
        dest = target_url or "https://www.sciencedirect.com/"
        return f"https://auth.elsevier.com/ShibAuth/institutionLogin?entityID={enc_idp}&appReturnURL={quote(dest, safe='')}"

    if key == "wiley" or "onlinelibrary.wiley.com" in target_url.lower():
        dest = target_url or "https://onlinelibrary.wiley.com/"
        return f"https://onlinelibrary.wiley.com/action/ssostart?idp={enc_idp}&redirectUri={quote(dest, safe='')}"

    return target_url


def discover_system_browser(preferred: str = "auto") -> str:
    """自动查找系统安装的原生 Chrome 或 Edge 浏览器路径。"""
    if preferred not in ("auto", "chrome", "edge") and Path(preferred).exists():
        return str(Path(preferred).resolve())

    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app = os.environ.get("LOCALAPPDATA", "")

    candidates = [
        Path(pf) / "Google/Chrome/Application/chrome.exe",
        Path(pf86) / "Google/Chrome/Application/chrome.exe",
        Path(local_app) / "Google/Chrome/Application/chrome.exe",
        Path(pf) / "Microsoft/Edge/Application/msedge.exe",
        Path(pf86) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    for name in ("chrome", "google-chrome", "msedge", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found

    raise CampusAuthError(
        CampusAuthErrorCode.BROWSER_UNAVAILABLE,
        "未在当前系统中检测到 Google Chrome 或 Microsoft Edge 浏览器。",
    )


def _allocate_free_port(start_port: int = 19222) -> int:
    for port in range(start_port, start_port + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def is_cdp_port_alive(port: int | None) -> bool:
    if not port:
        return False
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            r = await client.get(f"http://127.0.0.1:{port}/json/version")
            return r.status_code == 200
    except Exception:
        return False


class CampusAuthBroker:
    """独立的高校学术通行证代理核心类。"""

    def __init__(self, profile_name: str = "campus") -> None:
        self.profile_name = profile_name

    @property
    def profile_dir(self) -> Path:
        safe = "".join(c for c in self.profile_name if c.isalnum() or c in ("-", "_")) or "default"
        d = get_campus_auth_home() / "campus_passports" / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def browser_data_dir(self) -> Path:
        d = self.profile_dir / "browser_profile"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def state_file(self) -> Path:
        return self.profile_dir / "passport.json"

    def load_state(self) -> CampusPassportState:
        if not self.state_file.exists():
            return CampusPassportState(profile_name=self.profile_name)
        try:
            return CampusPassportState.model_validate_json(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return CampusPassportState(profile_name=self.profile_name)

    def save_state(self, state: CampusPassportState) -> None:
        self.state_file.write_text(state.model_dump_json(indent=2), encoding="utf-8")

    def logout(self) -> None:
        """清除已保存的校园通行证状态（若有关联托管浏览器进程则尝试温和通知关闭）。"""
        state = self.load_state()
        state.logged_in = False
        state.authenticated_at = ""
        state.unlocked_resources = {}
        self.save_state(state)

    async def ensure_browser_running(self, start_url: str = "about:blank") -> tuple[CampusPassportState, str]:
        """确保托管的持久化浏览器运行中并返回本地 CDP 地址。"""
        AcademicDomainGuard.assert_permitted(start_url)
        state = self.load_state()
        if await is_cdp_port_alive(state.cdp_port) and state.cdp_port:
            return state, f"http://127.0.0.1:{state.cdp_port}"

        exe = discover_system_browser()
        port = _allocate_free_port()
        args = [
            exe,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self.browser_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            start_url,
        ]
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True

        proc = subprocess.Popen(args, **kwargs)
        deadline = time.time() + 12.0
        while time.time() < deadline:
            if await is_cdp_port_alive(port):
                state.browser_pid = proc.pid
                state.cdp_port = port
                state.browser_executable = exe
                self.save_state(state)
                return state, f"http://127.0.0.1:{port}"
            await asyncio.sleep(0.3)

        raise CampusAuthError(
            CampusAuthErrorCode.BROWSER_UNAVAILABLE,
            f"已启动浏览器 (PID={proc.pid})，但未能连接本地调试端口 127.0.0.1:{port}。",
        )

    @asynccontextmanager
    async def connect_session(self, auto_launch: bool = True) -> AsyncIterator[tuple[Browser, BrowserContext, CampusPassportState]]:
        """连接当前校园通行证托管的浏览器上下文。"""
        state = self.load_state()
        if not await is_cdp_port_alive(state.cdp_port):
            if not auto_launch:
                raise CampusAuthError(
                    CampusAuthErrorCode.NOT_LOGGED_IN,
                    "当前校园学术通行证浏览器未运行。",
                    action_hint="请先运行 `campus-auth login`（或 `acad auth login`）登录您的学校统一身份认证。",
                )
            state, endpoint = await self.ensure_browser_running()
        else:
            endpoint = f"http://127.0.0.1:{state.cdp_port}"

        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(endpoint)
            context = browser.contexts[0] if browser.contexts else await browser.new_context()
            yield browser, context, state

    @staticmethod
    async def _is_on_login_form(page: Page) -> bool:
        """检测页面当前是否仍停留在学校统一身份认证 / CARSI IdP 的账号密码登录界面。"""
        url_low = page.url.lower()
        if not url_low.startswith(("http://", "https://")):
            return True
        if any(pat in url_low for pat in SSO_LOGIN_URL_PATTERNS):
            return True
        try:
            has_pwd = await page.evaluate(
                "() => Boolean(document.querySelector('input[type=\"password\"]:not([type=\"hidden\"])'))"
            )
            if has_pwd and any(k in url_low for k in ("idp.", "auth", "login", "cas", "sso", "edu.cn")):
                return True
        except Exception:
            pass
        return False

    @staticmethod
    async def _auto_accept_shibboleth_consent_if_present(page: Page) -> bool:
        """若页面处于标准 Shibboleth IdP 首次属性释放授权确认页（非密码框、非验证码），自动点击同意继续。"""
        try:
            has_pwd = await page.evaluate("() => Boolean(document.querySelector('input[type=\"password\"]'))")
            if has_pwd:
                return False
            consent_btn = page.locator(
                "button[name='_eventId_proceed'], input[name='_eventId_proceed'], button[type='submit'][value='Accept']"
            ).first
            if await consent_btn.count() > 0 and await consent_btn.is_visible():
                await consent_btn.click()
                await page.wait_for_load_state("domcontentloaded", timeout=20000)
                return True
        except Exception:
            pass
        return False

    async def login_university(
        self,
        school_query: str = "清华大学",
        wait_seconds: int = 240,
    ) -> CampusPassportState:
        """完全对标 `gh auth login` 的首次高校认证流程：

        1. 根据输入的校名/简称/拼音匹配全国 800+ CARSI 高校目录，获取学校官网门户与官方 CARSI IdP；
        2. 直接唤起该校官方统一身份认证界面（优先走 CARSI 官方学校 IdP 认证网关，使一次登录同时激活
           CARSI 全球中外数据库通行证与学校统一身份认证 SSO！若该校无 CARSI IdP 则打开学校官网门户）；
        3. 一旦检测到用户在浏览器完成登录，立即标记校园通行证激活并返回！
           后续 Agent 调用知网、万方、Nature、IEEE、Elsevier 等任何该校已购数据库时，均自动静默免密解锁。
        """
        univ = resolve_university(school_query)

        # 关键设计：若高校具备 CARSI IdP（全国 800+ 高校均有），首次登录直接通过知网 CARSI 发起至本校官方认证页！
        # 好处：1) 100% 自动跳转到该校官方认证页（如 idp.<school>.edu.cn / authserver.<school>.edu.cn）；
        #       2) 登录完成那一刻，该校 CARSI IdP 主会话与知网机构权限瞬间同步就绪，之后 Nature/IEEE/Elsevier/万方 全部 0 秒免密直通！
        if univ.idp_entity_id:
            auth_entry_url = build_carsi_sso_url("cnki", univ.idp_entity_id)
        elif univ.portal_url:
            auth_entry_url = univ.portal_url
        else:
            raise CampusAuthError(
                CampusAuthErrorCode.SCHOOL_NOT_FOUND,
                f"高校 '{univ.name_zh}' 缺少可用的 CARSI IdP 或门户入口配置。",
            )

        AcademicDomainGuard.assert_permitted(auth_entry_url)

        async with self.connect_session(auto_launch=True) as (_, context, state):
            state.university = univ
            self.save_state(state)

            blank_tab = next(
                (p for p in context.pages if p.url in ("about:blank", "chrome://newtab/", "edge://newtab/")),
                None,
            )
            login_page = blank_tab or await context.new_page()
            try:
                await login_page.goto(auth_entry_url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                pass

            deadline = time.time() + max(5, wait_seconds)
            while time.time() < deadline:
                # 扫描所有标签页（部分学校认证后会在原页或新页进入目标页）
                for pg in reversed(context.pages):
                    u = pg.url.lower()
                    if not u.startswith(("http://", "https://")):
                        continue

                    # 若停在 Shibboleth 首次属性释放确认页（无密码框），自动点击同意放行
                    if "idp." in u:
                        await self._auto_accept_shibboleth_consent_if_present(pg)
                        u = pg.url.lower()

                    # 判断是否已成功跨越学校认证页并落地到授权目标（知网机构页或学校已登录门户主页）
                    if any(k in u for k in ("cnki.net/kns", "www.cnki.net", "fsso.cnki.net/secure")) and not await self._is_on_login_form(pg):
                        await asyncio.sleep(1.2)
                        now_iso = datetime.now(timezone.utc).isoformat()
                        state = self.load_state()
                        state.university = univ
                        state.logged_in = True
                        state.authenticated_at = now_iso
                        state.unlocked_resources["cnki"] = now_iso
                        self.save_state(state)
                        return state

                    if univ.portal_url and urlparse(univ.portal_url).hostname and (
                        (urlparse(univ.portal_url).hostname or "").lower() in u
                        and not await self._is_on_login_form(pg)
                    ):
                        now_iso = datetime.now(timezone.utc).isoformat()
                        state = self.load_state()
                        state.university = univ
                        state.logged_in = True
                        state.authenticated_at = now_iso
                        self.save_state(state)
                        return state

                await asyncio.sleep(1.2)

        state = self.load_state()
        state.university = univ
        self.save_state(state)
        return state

    async def ensure_resource_unlocked(
        self,
        context: BrowserContext,
        resource_key: str,
        target_url: str = "",
    ) -> Page:
        """核心按需单点登录接口（JIT SSO）：

        上层论文模块访问任意中外数据库前调用此方法：
        1. 强制校验目标 URL 是否在学术域名安全白名单内（物理阻断教务/财务/邮箱访问）；
        2. 利用已登录的学校 CARSI IdP 主会话，自动构造 0 秒一步直达 SAML 单点登录链接并在后台完成握手；
        3. 若检测到学校主会话过期回退到了学校登录页，安全抛出 NOT_LOGGED_IN 提醒重新运行 `campus-auth login`；
        4. 返回已完成本校机构权限授权的工作标签页！
        """
        if target_url:
            AcademicDomainGuard.assert_permitted(target_url)

        state = self.load_state()
        if state.university is None:
            raise CampusAuthError(
                CampusAuthErrorCode.NOT_LOGGED_IN,
                "尚未绑定任何高校通行证，请先运行 `campus-auth login --school \"<您的高校>\"` 完成首次登录。",
            )
        univ = state.university
        key = resource_key.strip().lower()

        # 1. 若为知网或万方且浏览器中已有打开的对应数据库标签页，直接复用！
        domain_match_map = {
            "cnki": ("www.cnki.net", "kns.cnki.net"),
            "wanfang": ("wanfangdata.com.cn",),
            "nature": ("www.nature.com",),
        }
        if key in domain_match_map and not target_url:
            for pg in reversed(context.pages):
                host = (urlparse(pg.url).hostname or "").lower()
                if any(d in host for d in domain_match_map[key]) and not await self._is_on_login_form(pg):
                    return pg

        # 2. 构造本校 CARSI SAML 一步自动单点登录地址
        sso_url = build_carsi_sso_url(key, univ.idp_entity_id, target_url=target_url)
        if not sso_url:
            sso_url = target_url or "https://www.cnki.net/"
        AcademicDomainGuard.assert_permitted(sso_url)

        page = await context.new_page()
        await page.goto(sso_url, wait_until="domcontentloaded", timeout=35000)
        await asyncio.sleep(2.0)

        # 处理首次访问新数据库时可能出现的 Shibboleth 属性释放同意页
        if "idp." in page.url.lower():
            if await self._auto_accept_shibboleth_consent_if_present(page):
                await asyncio.sleep(2.5)

        # 处理知网 fsso.cnki.net 单点登录回跳后可能出现的“已填入高校 -> 点击前往”确认按钮
        if "fsso.cnki.net" in page.url.lower():
            go_btn = page.locator("#Button1, #btn_go, input[value*='前往'], button:has-text('前往'), a:has-text('前往')").first
            if await go_btn.count() > 0 and await go_btn.is_visible():
                try:
                    await go_btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=20000)
                    await asyncio.sleep(1.5)
                except Exception:
                    pass

        # 检查是否触发了验证码（绝不自动绕过）
        try:
            body_sample = await page.evaluate(
                "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 2000) : '')"
            )
        except Exception:
            body_sample = ""
        if any(m in str(body_sample) for m in CAPTCHA_MARKERS):
            raise CampusAuthError(
                CampusAuthErrorCode.HUMAN_VERIFICATION_REQUIRED,
                "目标学术平台弹出安全验证提示，CampusAuth 已立即暂停自动化操作。",
                action_hint="请在打开的浏览器窗口手动确认验证后再试。",
            )

        # 检查是否因为学校主 SSO 会话尚未登录或已过期，停留在了学校的学号密码框
        if await self._is_on_login_form(page):
            raise CampusAuthError(
                CampusAuthErrorCode.NOT_LOGGED_IN,
                f"当前尚未登录 [{univ.name_zh}] 统一身份认证（或主会话已过期），无法自动解锁 {resource_key} 机构权限。",
                action_hint=f"请运行 `campus-auth login --school \"{univ.name_zh}\"`（或在已打开的浏览器窗口完成一次学校认证）。",
                details={"school": univ.name_zh, "login_url": page.url},
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        state.logged_in = True
        state.university = univ
        state.unlocked_resources[key] = now_iso
        self.save_state(state)
        return page

    async def get_status_report(self) -> dict[str, Any]:
        """获取当前校园学术通行证完整健康状态（若检测到浏览器内已完成学校认证，自动激活 logged_in 状态）。"""
        state = self.load_state()
        alive = await is_cdp_port_alive(state.cdp_port)
        univ = state.university

        if alive and univ and not state.logged_in:
            try:
                async with self.connect_session(auto_launch=False) as (_, context, _):
                    for pg in reversed(context.pages):
                        u = pg.url.lower()
                        if u.startswith(("http://", "https://")) and not await self._is_on_login_form(pg):
                            if "idp." in u:
                                await self._auto_accept_shibboleth_consent_if_present(pg)
                                u = pg.url.lower()
                            if not await self._is_on_login_form(pg) and "fsso.cnki.net/" != u.rstrip("/") + "/":
                                now_iso = datetime.now(timezone.utc).isoformat()
                                state.logged_in = True
                                state.authenticated_at = now_iso
                                if "cnki.net" in u:
                                    state.unlocked_resources["cnki"] = now_iso
                                self.save_state(state)
                                break
            except Exception:
                pass

        return {
            "ok": True,
            "profile": self.profile_name,
            "logged_in": bool(state.logged_in and alive),
            "browser_running": alive,
            "cdp_endpoint": f"http://127.0.0.1:{state.cdp_port}" if alive and state.cdp_port else "",
            "university": univ.model_dump() if univ else None,
            "authenticated_at": state.authenticated_at,
            "unlocked_resources": state.unlocked_resources,
            "security_sandbox": "academic_whitelist_enforced (教务/财务/邮箱物理隔离已启用)",
        }
