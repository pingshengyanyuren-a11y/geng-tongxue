"""独立高校学术通行证命令行入口（`campus-auth` CLI，交互体验对标 `gh auth`）。"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
import typer

from campus_auth.broker import CampusAuthBroker
from campus_auth.daemon import run_broker_daemon
from campus_auth.models import CampusAuthError
from campus_auth.registry import resolve_university, search_universities
from campus_auth.whitelist import AcademicDomainGuard

app = typer.Typer(
    name="campus-auth",
    help="中国高校学术通行证独立认证底座（对标 gh auth login：一次登录学校统一认证，按需自动解锁全校中外数据库）。",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _emit_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


@app.command("login")
def cmd_login(
    school: str | None = typer.Option(None, "--school", "-s", help="高校名称、简称或拼音（如 '清华大学' 或 'thu'）"),
    profile: str = typer.Option("campus", "--profile", "-p", help="通行证配置集名称"),
    wait_seconds: int = typer.Option(240, "--wait", help="等待在浏览器窗口完成学校认证的最长秒数"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出认证结果"),
) -> None:
    """像 `gh auth login` 一样选择您的高校并唤起学校官方认证页，登录一次即可解锁全校已购学术资源。"""
    try:
        broker = CampusAuthBroker(profile_name=profile)
        existing = broker.load_state()
        default_school = existing.university.name_zh if existing.university else ""

        if not school:
            if as_json or not sys.stdin.isatty():
                school = default_school
            else:
                school = Prompt.ask("? 请输入您所在的高校名称（支持全称/简称/拼音，全国 800+ 高校通用）", default=default_school)

        univ = resolve_university(school)
        if not as_json:
            console.print(
                Panel(
                    f"[bold green]✓[/bold green] 已匹配高校：[bold cyan]{univ.name_zh}[/bold cyan] ({univ.name_en or univ.pinyin})\n"
                    f"[bold green]✓[/bold green] CARSI 联邦节点：{univ.idp_entity_id or '门户直连'}\n"
                    f"[bold green]✓[/bold green] 学术白名单沙盒：已启用（自动阻断教务/财务/邮箱等非学术系统）\n\n"
                    f"[bold yellow]![/bold yellow] 正在为您唤起 [{univ.name_zh}] 官方统一身份认证浏览器窗口...\n"
                    f"  请在弹出的窗口中完成一次学号登录（登录成功后請保持该浏览器最小化开启，无需手动点进各数据库）。",
                    title="CampusAuth 高校学术通行证向导",
                    border_style="cyan",
                )
            )

        state = asyncio.run(broker.login_university(school_query=univ.name_zh, wait_seconds=wait_seconds))
        if as_json:
            _emit_json({"ok": state.logged_in, **state.model_dump()})
            return

        if state.logged_in:
            console.print(
                Panel(
                    f"[bold green]✓ Logged in to {univ.name_zh}![/bold green]\n"
                    f"现在您的 AI Agent 可以自由无感调用本校购买的所有中外学术数据库：\n"
                    f"  • 国内库：中国知网 (CNKI)、万方数据\n"
                    f"  • 国际库：Nature、SpringerLink、IEEE Xplore、Elsevier ScienceDirect、Wiley 等\n"
                    f"（首次调用任意新库时，后台将利用本次校园通行证自动静默完成单点登录！）",
                    title="认证成功",
                    border_style="green",
                )
            )
        else:
            console.print(
                Panel(
                    f"浏览器窗口已打开 [{univ.name_zh}] 官方认证界面，等待期内尚未检测到登录完成。\n"
                    f"您可以继续在该窗口输完账号登录，完成后随时运行 `campus-auth status` 即可自动激活！",
                    title="等待完成登录",
                    border_style="yellow",
                )
            )
    except CampusAuthError as err:
        if as_json:
            _emit_json(err.to_payload())
        else:
            console.print(f"[bold red][{err.code.value}][/bold red] {err.message}")
        raise typer.Exit(code=1)


@app.command("status")
def cmd_status(
    profile: str = typer.Option("campus", "--profile", "-p", help="通行证配置集名称"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出通行证状态"),
) -> None:
    """查看当前绑定的高校通行证状态及已自动解锁的数据库清单（对标 `gh auth status`）。"""
    broker = CampusAuthBroker(profile_name=profile)
    report = asyncio.run(broker.get_status_report())
    if as_json:
        _emit_json(report)
        return
    univ = report["university"] or {}
    unlocked = ", ".join(report["unlocked_resources"].keys()) or "（按需调用时自动静默解锁）"
    console.print(
        Panel(
            f"绑定高校：{univ.get('name_zh', '未绑定')} ({univ.get('name_en', '-')})\n"
            f"CARSI IdP：{univ.get('idp_entity_id', '-')}\n"
            f"通行证在线：{'✓ 已激活 (' + report['cdp_endpoint'] + ')' if report['logged_in'] else '× 未登录或浏览器已关闭'}\n"
            f"已解锁资源：{unlocked}\n"
            f"安全策略：{report['security_sandbox']}",
            title=f"CampusAuth 状态 [{profile}]",
            border_style="green" if report["logged_in"] else "yellow",
        )
    )


@app.command("schools")
def cmd_schools(
    query: str = typer.Argument("", help="学校中文名、简称或拼音关键词（如 '清华'、'北京'、'nanjing'）"),
    limit: int = typer.Option(15, "--limit", "-n", help="最多展示条数"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出匹配高校列表"),
) -> None:
    """检索全国 800+ 所支持一键学术单点登录的 CARSI 高校目录。"""
    items = search_universities(query, limit=limit)
    if as_json:
        _emit_json({"ok": True, "count": len(items), "schools": [u.model_dump() for u in items]})
        return
    table = Table(title=f"全国高校学术通行证支持目录（匹配 '{query or '精选推荐'}'，展示 {len(items)} 所）")
    table.add_column("高校名称", style="bold cyan")
    table.add_column("英文名 / 拼音", style="white")
    table.add_column("官方 CARSI IdP EntityID", style="green")
    for u in items:
        table.add_row(u.name_zh, u.name_en or u.pinyin, u.idp_entity_id)
    console.print(table)


@app.command("unlock")
def cmd_unlock(
    resource: str = typer.Argument(..., help="要测试自动单点登录解锁的数据库：cnki | wanfang | nature | springer | ieee | elsevier | wiley"),
    target_url: str = typer.Option("", "--url", help="可选具体文章落地页 URL"),
    profile: str = typer.Option("campus", "--profile", "-p", help="通行证配置集名称"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出解锁结果"),
) -> None:
    """利用已登录的学校主通行证，后台 0 秒自动完成指定中外数据库的机构单点登录。"""
    broker = CampusAuthBroker(profile_name=profile)
    try:
        async def _run() -> dict[str, str]:
            async with broker.connect_session(auto_launch=False) as (_, ctx, state):
                pg = await broker.ensure_resource_unlocked(ctx, resource, target_url=target_url)
                title = await pg.title()
                return {
                    "school": state.university.name_zh if state.university else "",
                    "resource": resource,
                    "final_url": pg.url,
                    "page_title": title,
                }

        res = asyncio.run(_run())
        if as_json:
            _emit_json({"ok": True, **res})
        else:
            console.print(
                Panel(
                    f"[bold green]✓ 已自动使用 [{res['school']}] 通行证解锁 {resource.upper()}！[/bold green]\n"
                    f"落地标题：{res['page_title']}\n"
                    f"落地地址：{res['final_url']}",
                    title="JIT 自动单点登录成功",
                    border_style="green",
                )
            )
    except CampusAuthError as err:
        if as_json:
            _emit_json(err.to_payload())
        else:
            console.print(f"[bold red][{err.code.value}][/bold red] {err.message}\n提示：{err.action_hint}")
        raise typer.Exit(code=2)


@app.command("check-url")
def cmd_check_url(
    url: str = typer.Argument(..., help="要测试学术白名单安全沙盒的目标 URL"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出校验结果"),
) -> None:
    """测试某个 URL 是否被学术白名单沙盒允许（验证教务/财务/邮箱等隐私系统是否被拦截）。"""
    ok, reason = AcademicDomainGuard.is_url_permitted(url)
    if as_json:
        _emit_json({"ok": ok, "url": url, "reason": reason})
    else:
        color = "green" if ok else "red"
        label = "允许访问" if ok else "已安全拦截"
        console.print(f"[{color}][{label}][/{color}] {url} -> {reason}")
    if not ok:
        raise typer.Exit(code=3)


@app.command("serve")
def cmd_serve(
    port: int = typer.Option(19333, "--port", help="本地回环监听端口（仅绑定 127.0.0.1）"),
    profile: str = typer.Option("campus", "--profile", "-p", help="通行证配置集名称"),
) -> None:
    """启动本地 HTTP Broker 守护进程（127.0.0.1:19333），供外部多语言 Agent 模块解耦调用。"""
    console.print(f"[cyan]CampusAuth Broker Daemon 已启动：http://127.0.0.1:{port} (profile={profile})[/cyan]")
    run_broker_daemon(host="127.0.0.1", port=port, profile_name=profile)


@app.command("logout")
def cmd_logout(
    profile: str = typer.Option("campus", "--profile", "-p", help="通行证配置集名称"),
) -> None:
    """注销本地校园通行证会话状态。"""
    CampusAuthBroker(profile_name=profile).logout()
    console.print(f"[green]✓ 已注销校园通行证状态 ({profile})。[/green]")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
