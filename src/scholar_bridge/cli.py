"""ScholarBridge (`acad`) 命令行主入口。

专为 AI Agent 与高校科研人员双模场景设计：
- Agent 模式（`--json`）：输出纯净、紧凑、无 ANSI 转义码的 UTF-8 JSON，并使用语义化退出码；
- 人类终端模式：使用 Rich 渲染清晰可读的表格、面板与下一步指引。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import sys
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
import typer

from campus_auth.broker import CampusAuthBroker
from campus_auth.models import CampusAuthError
from campus_auth.registry import resolve_university, search_universities
from scholar_bridge import __version__
from scholar_bridge.core.browser import map_campus_auth_error
from scholar_bridge.core.auth import (
    CAMPUS_PORTAL_PRESETS,
    attach_existing_cdp_browser,
    get_provider_auth_status,
    interactive_portal_login,
    run_environment_doctor,
)
from scholar_bridge.core.cache import LocalCacheDB
from scholar_bridge.core.citations import CitationStyle, format_citation
from scholar_bridge.core.config import load_global_config, save_global_config
from scholar_bridge.core.converter import (
    convert_academic_html_to_markdown,
    extract_markdown_outline,
    sanitize_filename,
)
from scholar_bridge.core.exporters import (
    export_papers_to_bibtex_bundle,
    export_papers_to_csv_matrix,
    export_papers_to_gbt7714_list,
    export_papers_to_ris,
    probe_zotero_desktop,
    push_papers_to_zotero,
    sync_papers_to_obsidian_vault,
)
from scholar_bridge.core.models import (
    DocType,
    ErrorCode,
    ScholarBridgeError,
    SearchQuery,
    SortOrder,
    UnifiedPaper,
    parse_paper_uri,
)
from scholar_bridge.providers.cnki import parse_cnki_detail_html, parse_cnki_search_results_html
from scholar_bridge.providers.registry import (
    get_provider,
    list_registered_providers,
    run_federated_search,
)
from scholar_bridge.providers.wanfang import parse_wanfang_detail_html, parse_wanfang_search_html

app = typer.Typer(
    name="acad",
    help="面向 AI Agent 与高校图书馆校园门户的学术文献检索与全文获取工具 (ScholarBridge)。",
    no_args_is_help=True,
    add_completion=False,
)
auth_app = typer.Typer(
    help="校园图书馆门户 / WebVPN / CARSI / Nature 高校机构权限认证与健康自检命令组。",
    no_args_is_help=True,
)
sync_app = typer.Typer(
    help="与主流文献管理及笔记软件（Zotero 桌面端、Obsidian 双链知识库）实时同步命令组。",
    no_args_is_help=True,
)
app.add_typer(auth_app, name="auth")
app.add_typer(sync_app, name="sync")

console = Console()

# 语义化进程退出码映射，便于 Agent 根据退出码自动化分支决策
EXIT_CODE_MAP: dict[ErrorCode, int] = {
    ErrorCode.AUTH_REQUIRED: 2,
    ErrorCode.HUMAN_VERIFICATION_REQUIRED: 3,
    ErrorCode.RATE_LIMIT_EXCEEDED: 4,
    ErrorCode.NOT_FOUND: 5,
    ErrorCode.FULLTEXT_UNAVAILABLE: 6,
}


def _emit_json(payload: Any) -> None:
    """向标准输出打印紧凑可读的 UTF-8 JSON（禁用 ASCII 转义以节省中文 Token）。"""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _handle_error(err: ScholarBridgeError, as_json: bool) -> None:
    """统一处理业务与护栏异常，输出结构化提示并以对应状态码退出。"""
    exit_code = EXIT_CODE_MAP.get(err.code, 1)
    if as_json:
        _emit_json(err.to_payload())
    else:
        hint_line = f"\n[bold yellow]下一步建议：[/bold yellow]{err.action_hint}" if err.action_hint else ""
        console.print(
            Panel(
                f"[bold red][{err.code.value}][/bold red] {err.message}{hint_line}",
                title="ScholarBridge 提示",
                border_style="red",
            )
        )
    raise typer.Exit(code=exit_code)


def _parse_year_range(year_expr: str | None) -> tuple[int | None, int | None]:
    """解析年份筛选表达式，例如 '2024'、'2022-2026'、'2023-' 或 '-2025'。"""
    if not year_expr or not year_expr.strip():
        return None, None
    raw = year_expr.strip()
    if re.fullmatch(r"\d{4}", raw):
        y = int(raw)
        return y, y
    m = re.fullmatch(r"(\d{4})?\s*[-~至]\s*(\d{4})?", raw)
    if m:
        start = int(m.group(1)) if m.group(1) else None
        end = int(m.group(2)) if m.group(2) else None
        return start, end
    raise ScholarBridgeError(
        ErrorCode.INVALID_URI,
        f"无效的年份区间格式：'{year_expr}'。",
        action_hint="请使用单年份（如 `2025`）或起止区间（如 `2022-2026`、`2023-`）。",
    )


def _parse_doc_types(type_expr: str | None) -> list[DocType]:
    """解析逗号分隔的文献类型参数，例如 'journal,thesis' 或 'phd'。"""
    if not type_expr or not type_expr.strip():
        return []
    alias_map: dict[str, DocType] = {
        "journal": DocType.JOURNAL,
        "thesis": DocType.THESIS,
        "master": DocType.THESIS_MASTER,
        "thesis_master": DocType.THESIS_MASTER,
        "phd": DocType.THESIS_PHD,
        "thesis_phd": DocType.THESIS_PHD,
        "conf": DocType.CONFERENCE,
        "conference": DocType.CONFERENCE,
        "news": DocType.NEWSPAPER,
        "newspaper": DocType.NEWSPAPER,
        "standard": DocType.STANDARD,
        "preprint": DocType.PREPRINT,
    }
    results: list[DocType] = []
    for token in type_expr.split(","):
        key = token.strip().lower()
        if not key:
            continue
        if key not in alias_map:
            valid = ", ".join(sorted(alias_map.keys()))
            raise ScholarBridgeError(
                ErrorCode.INVALID_URI,
                f"不支持的文献类型 '{token}'。",
                action_hint=f"可选文献类型：{valid}。",
            )
        results.append(alias_map[key])
    return results


@app.command("version")
def cmd_version(as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出版本信息")) -> None:
    """显示当前 ScholarBridge (`acad`) 版本信息。"""
    if as_json:
        _emit_json({"ok": True, "name": "scholar-bridge", "command": "acad", "version": __version__})
    else:
        console.print(f"ScholarBridge ([bold cyan]acad[/bold cyan]) v{__version__}")


@app.command("providers")
def cmd_providers(as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出数据源插件列表")) -> None:
    """列出当前已激活的数据源与后续阶段预留的数据源路线图。"""
    items = list_registered_providers()
    if as_json:
        _emit_json({"ok": True, "providers": items})
        return
    table = Table(title="ScholarBridge 学术数据源支持矩阵")
    table.add_column("标识 (ID)", style="cyan", no_wrap=True)
    table.add_column("平台名称与阶段定位", style="white")
    table.add_column("当前状态", style="green")
    for it in items:
        table.add_row(it["id"], it["name"], it["status"])
    console.print(table)


@auth_app.command("login")
def cmd_auth_login(
    school: str | None = typer.Option(
        None,
        "--school",
        "-s",
        help="您的所属高校名称/简称/拼音（全国 800+ 高校通用，如 '清华大学' 或 'thu'）",
    ),
    profile: str = typer.Option("campus", "--profile", "-p", help="认证配置集名称"),
    provider: str = typer.Option("cnki", "--provider", help="自定义门户模式下的目标数据库标识"),
    mode: str = typer.Option(
        "auto",
        "--mode",
        "-m",
        help="接入引导模式：auto（默认对标 gh auth login 选高校认证）| carsi | webvpn",
    ),
    portal_url: str | None = typer.Option(
        None,
        "--portal-url",
        help="可选自定义门户网址（未传时自动按高校目录唤起学校官方认证页）",
    ),
    preset: str | None = typer.Option(
        None,
        "--preset",
        help="可选快捷入口预设：carsi-cnki | carsi-wanfang",
    ),
    wait_seconds: int = typer.Option(240, "--wait", help="等待人工在浏览器窗口完成登录的最长秒数"),
    require_institution: bool = typer.Option(
        False,
        "--require-inst",
        help="是否一直等待直到页面识别出机构名称才自动返回",
    ),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出认证结果"),
) -> None:
    """对标 `gh auth login`：选择高校并唤起学校官方统一身份认证，登录一次即可自动解锁全校中外学术资源。"""
    try:
        # 若用户未指定自定义 --portal-url / --preset，默认委托独立的 CampusAuthBroker 执行 gh 风格高校统一认证！
        if not portal_url and not preset:
            broker = CampusAuthBroker(profile_name=profile)
            existing = broker.load_state()
            cfg = load_global_config()
            default_school = (
                existing.university.name_zh
                if existing.university
                else (cfg.institution_name_zh or "")
            )
            chosen_school = school
            if not chosen_school:
                if as_json or not sys.stdin.isatty():
                    chosen_school = default_school
                else:
                    chosen_school = Prompt.ask(
                        "? 请输入您所在的高校名称（支持全称/简称/拼音，全国 800+ 高校通用）",
                        default=default_school,
                    )
            try:
                univ = resolve_university(chosen_school)
                if not as_json:
                    console.print(
                        Panel(
                            f"[bold green]✓[/bold green] 已匹配高校：[bold cyan]{univ.name_zh}[/bold cyan] ({univ.name_en or univ.pinyin})\n"
                            f"[bold green]✓[/bold green] CARSI 联邦节点：{univ.idp_entity_id or '学校门户直连'}\n"
                            f"[bold green]✓[/bold green] 安全隔离沙盒：已启用（物理阻断教务/财务/邮箱等非学术系统）\n\n"
                            f"[bold yellow]![/bold yellow] 正在唤起 [{univ.name_zh}] 官方统一身份认证窗口，请完成一次登录...\n"
                            f"  （登录成功后请保持该浏览器窗口最小化开启，Agent 即可按需自动解锁全校中外数据库！）",
                            title="高校学术通行证登录 (Powered by CampusAuth)",
                            border_style="cyan",
                        )
                    )
                p_state = asyncio.run(broker.login_university(school_query=univ.name_zh, wait_seconds=wait_seconds))
                # 同步高校信息至全局配置供 Nature / IEEE / Elsevier DOI 解析器共享
                cfg.institution_name_zh = univ.name_zh
                if univ.name_en:
                    cfg.institution_name_en = univ.name_en
                cfg.institution_idp_entity_id = univ.idp_entity_id
                save_global_config(cfg)

                if as_json:
                    _emit_json({"ok": p_state.logged_in, **p_state.model_dump()})
                elif p_state.logged_in:
                    console.print(
                        Panel(
                            f"[bold green]✓ Logged in to {univ.name_zh}![/bold green]\n"
                            f"已解锁本校购买的中外学术资源自动单点登录（知网、万方、Nature、IEEE、Elsevier、Springer、Wiley 等）。",
                            title="认证就绪",
                            border_style="green",
                        )
                    )
                else:
                    console.print(
                        Panel(
                            f"已为您打开 [{univ.name_zh}] 官方认证窗口。请继续在该窗口完成登录，完成后 Agent 即可直接使用。",
                            title="等待完成登录",
                            border_style="yellow",
                        )
                    )
                return
            except CampusAuthError as cerr:
                raise map_campus_auth_error(cerr) from cerr

        if not as_json:
            console.print(
                Panel(
                    "正在启动/连接持久化浏览器窗口进入自定义门户...",
                    title="自定义校园门户认证引导",
                    border_style="cyan",
                )
            )
        effective_portal = portal_url
        if preset and not effective_portal:
            key = preset.strip().lower()
            if key not in CAMPUS_PORTAL_PRESETS:
                valid_presets = ", ".join(sorted(CAMPUS_PORTAL_PRESETS.keys()))
                raise ScholarBridgeError(
                    ErrorCode.INVALID_URI,
                    f"未知的高校预设 '{preset}'。",
                    action_hint=f"当前内置预设：{valid_presets}，或直接使用 `--school <校名>`。",
                )
            effective_portal = CAMPUS_PORTAL_PRESETS[key]

        status = asyncio.run(
            interactive_portal_login(
                profile_name=profile,
                provider=provider,
                mode=mode,
                portal_url=effective_portal,
                wait_seconds=wait_seconds,
                require_institution=require_institution,
            )
        )
        if as_json:
            _emit_json({"ok": status.authenticated, **status.model_dump()})
        else:
            style = "green" if status.authenticated else "yellow"
            console.print(Panel(status.message, title=f"认证状态 [{status.profile}]", border_style=style))
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@auth_app.command("schools")
def cmd_auth_schools(
    query: str = typer.Argument("", help="检索高校中文名、简称或拼音（如 '清华' 或 'nanjing'）"),
    limit: int = typer.Option(15, "--limit", "-n", help="最多返回所数"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出高校列表"),
) -> None:
    """查询全国 800+ 所支持一键单点登录的 CARSI 高校目录。"""
    items = search_universities(query, limit=limit)
    if as_json:
        _emit_json({"ok": True, "count": len(items), "schools": [u.model_dump() for u in items]})
        return
    table = Table(title=f"全国支持高校目录（匹配 '{query or '精选推荐'}'）")
    table.add_column("高校名称", style="bold cyan")
    table.add_column("英文名 / 拼音", style="white")
    table.add_column("CARSI IdP EntityID", style="green")
    for u in items:
        table.add_row(u.name_zh, u.name_en or u.pinyin, u.idp_entity_id)
    console.print(table)


@auth_app.command("attach")
def cmd_auth_attach(
    cdp_port: int | None = typer.Option(
        None,
        "--cdp-port",
        help="现有浏览器开启的本地调试端口号（省略时自动读取默认 Chrome 的 DevToolsActivePort）",
    ),
    profile: str = typer.Option("campus", "--profile", "-p", help="要绑定的认证 Profile 名称"),
    provider: str = typer.Option("cnki", "--provider", help="要检查的数据源标识"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出绑定结果"),
) -> None:
    """挂载用户自己已开启远程调试端口的本地 Chrome / Edge 浏览器。"""
    try:
        status = asyncio.run(attach_existing_cdp_browser(cdp_port=cdp_port, profile_name=profile, provider=provider))
        if as_json:
            _emit_json({"ok": True, **status.model_dump()})
        else:
            console.print(Panel(status.message, title=f"CDP 挂载成功 ({status.cdp_endpoint})", border_style="green"))
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@auth_app.command("status")
def cmd_auth_status(
    profile: str = typer.Option("campus", "--profile", "-p", help="认证 Profile 名称"),
    provider: str = typer.Option("cnki", "--provider", help="目标数据库标识"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出会话状态"),
) -> None:
    """检查当前校园门户浏览器会话是否在线以及识别到的机构权限。"""
    try:
        status = asyncio.run(get_provider_auth_status(profile_name=profile, provider=provider))
        if as_json:
            _emit_json({"ok": True, **status.model_dump()})
        else:
            table = Table(title=f"会话状态 ({profile} / {provider})")
            table.add_column("检查项", style="cyan")
            table.add_column("当前值", style="white")
            table.add_row("认证就绪", "是" if status.authenticated else "否")
            table.add_row("浏览器在线", f"是 ({status.cdp_endpoint})" if status.browser_running else "否")
            table.add_row("接入模式", status.access_mode)
            table.add_row("识别机构", status.institution_name or "（未显示机构名）")
            table.add_row("动态基址", status.active_origin or "-")
            table.add_row("说明", status.message)
            console.print(table)
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@auth_app.command("doctor")
def cmd_auth_doctor(
    profile: str = typer.Option("campus", "--profile", "-p", help="认证 Profile 名称"),
    provider: str = typer.Option("cnki", "--provider", help="目标数据库标识"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出诊断报告"),
) -> None:
    """诊断本地 Chrome/Edge 路径、CDP 连通性、外文机构名称配置、Zotero 在线状态与安全配额。"""
    try:
        report = asyncio.run(run_environment_doctor(profile_name=profile, provider=provider))
        cfg = load_global_config()
        zot_alive = asyncio.run(probe_zotero_desktop())
        report["configured_institution"] = {
            "zh": cfg.institution_name_zh,
            "en": cfg.institution_name_en,
        }
        report["zotero_desktop_running"] = zot_alive
        if as_json:
            _emit_json(report)
            return
        quota = report["download_quota"]
        auth_info = report["auth_status"]
        console.print(
            Panel(
                f"状态主目录：{report['home_dir']}\n"
                f"外文唤起机构：{cfg.institution_name_zh} ({cfg.institution_name_en})\n"
                f"本地浏览器：{report.get('browser_executable', '未检测到')}\n"
                f"浏览器在线：{'在线 (' + auth_info['cdp_endpoint'] + ')' if auth_info['browser_running'] else '离线'}\n"
                f"Zotero 桌面：{'在线 (127.0.0.1:23119 可实时直推)' if zot_alive else '未运行 (将自动生成 .ris/.bib 导入包)'}\n"
                f"当前机构名：{auth_info['institution_name'] or '未登录机构/待唤醒'}\n"
                f"接入路由态：{auth_info['access_mode']} ({auth_info['active_origin'] or '默认直连'})\n"
                f"下载安全阀：近 1 分钟已下 {quota['downloads_last_minute']}/{quota['limit_per_minute']} 篇 | "
                f"近 24 小时已下 {quota['downloads_last_24h']}/{quota['limit_per_24h']} 篇",
                title="ScholarBridge 环境与安全配额诊断 (Doctor)",
                border_style="green" if report["ok"] else "red",
            )
        )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@auth_app.command("set-inst")
def cmd_auth_set_inst(
    zh: str = typer.Option("", "--zh", help="高校中文名称（如 '清华大学'）"),
    en: str = typer.Option("", "--en", help="高校标准英文名称（用于 Nature/Elsevier/IEEE Wayfinder 机构检索）"),
    idp: str | None = typer.Option(
        None,
        "--idp",
        help="高校 CARSI/Shibboleth IdP EntityID（留空时走通用 Wayfinder 搜索，或通过 `campus-auth login` 自动识别）",
    ),
    proxy: str | None = typer.Option(None, "--proxy", help="可选 HTTP 代理地址（用于 Google Scholar，如 http://127.0.0.1:7890）"),
    obsidian_vault: str | None = typer.Option(None, "--obsidian-vault", help="可选默认 Obsidian 文献卡片目录"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出保存后的全局配置"),
) -> None:
    """设置默认高校机构信息（访问 Nature / Elsevier / IEEE / Wiley 付费墙时自动唤起该校统一认证）。"""
    cfg = load_global_config()
    cfg.institution_name_zh = zh.strip()
    cfg.institution_name_en = en.strip()
    if idp is not None:
        cfg.institution_idp_entity_id = idp.strip()
    if proxy is not None:
        cfg.http_proxy = proxy.strip()
    if obsidian_vault is not None:
        cfg.obsidian_vault_dir = obsidian_vault.strip()
    save_global_config(cfg)
    if as_json:
        _emit_json({"ok": True, "config": cfg.model_dump()})
    else:
        console.print(
            Panel(
                f"中文机构名：{cfg.institution_name_zh}\n"
                f"英文机构名：{cfg.institution_name_en}\n"
                f"CARSI IdP：{cfg.institution_idp_entity_id or '（自动按英文校名走 Wayfinder 搜索）'}\n"
                f"国际网络代理：{cfg.http_proxy or '（未设置，遵循系统默认）'}\n"
                f"默认 Obsidian 库：{cfg.obsidian_vault_dir or '（未设置）'}",
                title="高校机构与工具联动配置已更新",
                border_style="green",
            )
        )


@app.command("search")
def cmd_search(
    query: str = typer.Argument(..., help="检索关键词（如 '水文预报 深度学习' 或 '检索增强生成'）"),
    provider: str = typer.Option(
        "cnki",
        "--provider",
        help="数据源标识：cnki | wanfang | cas | ncpssd，支持逗号组合或别名 cn-open / cn-all",
    ),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    doc_type: str | None = typer.Option(
        None,
        "--type",
        "-t",
        help="文献类型过滤：journal（期刊）| thesis（硕博论文）| master | phd | conf | news | preprint",
    ),
    year: str | None = typer.Option(None, "--year", "-y", help="发表年份或区间，例如 2025 或 2023-2026"),
    author: str | None = typer.Option(None, "--author", help="按作者姓名二次过滤"),
    venue: str | None = typer.Option(None, "--venue", help="按期刊名或学位授予高校过滤"),
    core_only: bool = typer.Option(False, "--core-only", help="仅保留核心/权威收录期刊（北大核心/CSSCI/CSCD/EI/SCI/CCF）"),
    sort: SortOrder = typer.Option(SortOrder.RELEVANCE, "--sort", "-s", help="排序：rel（相关度）| cited（被引）| date（最新）| download"),
    limit: int = typer.Option(10, "--limit", "-n", min=1, max=50, help="返回最大条数（建议 Agent 设 5~15 以省 Token）"),
    page: int = typer.Option(1, "--page", min=1, help="结果页码（从 1 开始）"),
    as_json: bool = typer.Option(False, "--json", help="以紧凑 JSON 输出结果（强烈推荐 AI Agent 开启）"),
) -> None:
    """检索学术文献列表（支持单库检索与跨库联邦去重检索，自动写入本地 SQLite 缓存）。"""
    try:
        y_start, y_end = _parse_year_range(year)
        parsed_types = _parse_doc_types(doc_type)
        sq = SearchQuery(
            query=query,
            author=author,
            venue=venue,
            year_start=y_start,
            year_end=y_end,
            doc_types=parsed_types,
            core_only=core_only,
            sort=sort,
            limit=limit,
            page=page,
        )
        fed = asyncio.run(run_federated_search(provider, sq, profile_name=profile))
        items = fed["items"]

        if as_json:
            payload: dict[str, Any] = {
                "ok": True,
                "provider": provider,
                "providers_queried": fed["providers_queried"],
                "query": query,
                "page": page,
                "total_found": fed["total_found"],
                "returned_count": len(items),
                "items": [item.to_compact_dict() for item in items],
            }
            if fed["warnings"]:
                payload["warnings"] = fed["warnings"]
            _emit_json(payload)
            return

        for w in fed["warnings"]:
            console.print(f"[yellow]跳过数据源 [{w['provider']}] ({w['error_code']})：{w['message']}[/yellow]")

        table = Table(
            title=f"[{provider.upper()}] 检索结果：'{query}'（共命中约 {fed['total_found']} 条，去重后展示 {len(items)} 条）"
        )
        table.add_column("URI", style="cyan", no_wrap=True)
        table.add_column("标题", style="bold white", max_width=42)
        table.add_column("作者", style="white", max_width=18)
        table.add_column("来源 / 年份", style="magenta", max_width=24)
        table.add_column("被引", justify="right", style="green")
        table.add_column("级别标签", style="yellow")
        for p in items:
            venue_yr = f"{p.venue} ({p.year or '-'})" if p.venue else str(p.year or "-")
            table.add_row(
                p.uri,
                p.title,
                ", ".join(p.authors[:3]),
                venue_yr,
                str(p.cited_count),
                "/".join(p.quality_tags) or "-",
            )
        console.print(table)
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@app.command("detail")
def cmd_detail(
    uri: str = typer.Argument(..., help="文献全局 URI，例如 cnki:CJFDLAST2025:JSJX202501003"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    refresh: bool = typer.Option(False, "--refresh", help="强制忽略本地缓存重新打开详情页抓取"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出完整元数据"),
) -> None:
    """获取单篇文献完整详情（含完整摘要、机构、基金、DOI、核心级别与全文通道可用性）。"""
    try:
        provider_id, native_id = parse_paper_uri(uri)
        prov = get_provider(provider_id, profile_name=profile)
        paper = asyncio.run(prov.get_detail(native_id, refresh=refresh))

        if as_json:
            _emit_json({"ok": True, "paper": paper.model_dump()})
            return

        tags = " / ".join(paper.quality_tags) if paper.quality_tags else "普通收录"
        ft_channels = []
        if paper.has_html_fulltext:
            ft_channels.append("HTML阅读直提")
        if paper.has_pdf_fulltext:
            ft_channels.append("PDF全文")
        if paper.has_caj_only:
            ft_channels.append("仅CAJ")
        console.print(
            Panel(
                f"[bold]{paper.title}[/bold]\n"
                f"URI：{paper.uri}\n"
                f"作者：{', '.join(paper.authors) or '未知'}\n"
                f"机构：{'; '.join(paper.institutions) or '未知'}\n"
                f"来源：{paper.venue} ({paper.year or '-'}) Vol.{paper.volume or '-'}({paper.issue or '-'}) pp.{paper.pages or '-'}\n"
                f"级别：{tags} | DOI：{paper.doi or '-'}\n"
                f"关键词：{', '.join(paper.keywords) or '-'}\n"
                f"基金：{'; '.join(paper.funds) or '-'}\n"
                f"全文通道：{', '.join(ft_channels) or '未检测到直接按钮'}\n\n"
                f"[bold cyan]摘要：[/bold cyan]\n{paper.abstract or '（暂无摘要）'}",
                title="文献详情",
                border_style="cyan",
            )
        )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@app.command("citations")
def cmd_citations(
    uri: str = typer.Argument(..., help="文献全局 URI"),
    direction: str = typer.Option("both", "--direction", "-d", help="引文方向：both | refs（参考文献）| cited-by（引证文献）"),
    limit: int = typer.Option(15, "--limit", "-n", min=1, max=50, help="每个方向最多提取条数"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出引文图谱"),
) -> None:
    """获取文献的双向引文网络（参考文献与引证文献），支持顺藤摸瓜溯源。"""
    try:
        if direction not in ("both", "refs", "cited-by"):
            raise ScholarBridgeError(
                ErrorCode.INVALID_URI,
                f"无效的引文方向 '{direction}'。",
                action_hint="请使用 `--direction both`、`refs` 或 `cited-by`。",
            )
        provider_id, native_id = parse_paper_uri(uri)
        prov = get_provider(provider_id, profile_name=profile)
        net = asyncio.run(prov.get_citations(native_id, direction=direction, limit=limit))

        if as_json:
            _emit_json(
                {
                    "ok": True,
                    "source_uri": net.source_uri,
                    "source_title": net.source_title,
                    "references": [
                        {"uri": r.uri, "title": r.title, "year": r.year, "raw": r.extra.get("raw_citation", "")}
                        for r in net.references
                    ],
                    "cited_by": [
                        {"uri": c.uri, "title": c.title, "year": c.year, "raw": c.extra.get("raw_citation", "")}
                        for c in net.cited_by
                    ],
                }
            )
            return

        console.print(f"[bold cyan]源文献：[/bold cyan]{net.source_title} ({net.source_uri})")
        if net.references:
            console.print(f"\n[bold]参考文献 (References, {len(net.references)} 条)：[/bold]")
            for idx, r in enumerate(net.references, 1):
                console.print(f"  [{idx}] {r.extra.get('raw_citation') or r.title} ({r.uri})")
        if net.cited_by:
            console.print(f"\n[bold]引证文献 (Cited By, {len(net.cited_by)} 条)：[/bold]")
            for idx, c in enumerate(net.cited_by, 1):
                console.print(f"  [{idx}] {c.extra.get('raw_citation') or c.title} ({c.uri})")
        if not net.references and not net.cited_by:
            console.print("[yellow]当前页面未提取到公开引文条目。[/yellow]")
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@app.command("cite")
def cmd_cite(
    uri: str = typer.Argument(..., help="文献全局 URI"),
    style: CitationStyle = typer.Option("gbt7714", "--style", "-s", help="引文标准：gbt7714（国标默认）| bibtex | apa"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出引文字符串"),
) -> None:
    """一键生成确定性的国标 GB/T 7714-2015、BibTeX 或 APA 标准参考文献条目。"""
    try:
        provider_id, native_id = parse_paper_uri(uri)
        prov = get_provider(provider_id, profile_name=profile)
        citation_text = asyncio.run(prov.export_citation(native_id, style=style))

        if as_json:
            _emit_json({"ok": True, "uri": uri, "style": style, "citation": citation_text})
        else:
            sys.stdout.write(citation_text + "\n")
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@app.command("fetch")
def cmd_fetch(
    uri: str = typer.Argument(..., help="文献全局 URI"),
    prefer_format: str = typer.Option("md", "--format", "-f", help="目标格式：md（默认自动转 Agent 友好 Markdown）| pdf"),
    out_dir: Path = typer.Option(Path("./literature"), "--out", "-o", help="全文文件保存目录"),
    force: bool = typer.Option(False, "--force", help="忽略本地已缓存全文重新拉取（将计入下载配额）"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出全文保存路径与章节行号大纲（推荐 Agent 开启）"),
) -> None:
    """获取文献全文并转为带章节行号大纲的结构化 Markdown（HTML 阅读页直提优先，PDF 转换次选）。"""
    try:
        if prefer_format not in ("md", "pdf"):
            raise ScholarBridgeError(
                ErrorCode.INVALID_URI,
                f"不支持的导出格式 '{prefer_format}'。",
                action_hint="请使用 `--format md` 或 `--format pdf`。",
            )
        provider_id, native_id = parse_paper_uri(uri)
        prov = get_provider(provider_id, profile_name=profile)
        res = asyncio.run(
            prov.fetch_fulltext(
                native_id=native_id,
                output_dir=out_dir,
                prefer_format=prefer_format,
                force_refresh=force,
            )
        )

        if as_json:
            _emit_json({"ok": True, **res.model_dump()})
            return

        outline_preview = "\n".join(
            f"  L{item.line_number}: {'#' * item.level} {item.heading}" for item in res.outline[:15]
        )
        console.print(
            Panel(
                f"标题：{res.title}\n"
                f"提取通道：{res.extraction_mode}\n"
                f"Markdown 路径：{res.markdown_path or '无'}\n"
                f"原始文件路径：{res.raw_file_path or '无'}\n"
                f"全文规模：{res.char_count} 字符 / {res.line_count} 行\n"
                f"说明：{res.notice}\n\n"
                f"[bold cyan]章节行号索引（前 15 节）：[/bold cyan]\n{outline_preview or '  （未提取到多级标题）'}",
                title="全文获取完成",
                border_style="green",
            )
        )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@app.command("ingest-html")
def cmd_ingest_html(
    html_file: Path = typer.Argument(..., help="由内置浏览器或外部抓取保存的学术页面 HTML 文件路径"),
    kind: str = typer.Option(
        "cnki-detail",
        "--kind",
        "-k",
        help="页面类型：cnki-search | cnki-detail | cnki-reader | wanfang-search | wanfang-detail",
    ),
    page_url: str = typer.Option("https://kns.cnki.net/", "--url", help="该 HTML 页面的原始 URL（用于补全相对链接）"),
    uri: str | None = typer.Option(None, "--uri", help="当 kind=cnki-reader 时关联的已缓存文献 URI"),
    out_dir: Path = typer.Option(Path("./literature"), "--out", "-o", help="当 kind=cnki-reader 时 Markdown 输出目录"),
    as_json: bool = typer.Option(True, "--json/--pretty", help="默认以 JSON 输出结构化入库结果与国标引文"),
) -> None:
    """将内置浏览器（如 Antigravity 右侧浏览器）获取的页面 HTML 直接解析入库、打标并生成国标引文或 Markdown。"""
    try:
        if not html_file.exists():
            raise ScholarBridgeError(ErrorCode.NOT_FOUND, f"HTML 文件不存在：{html_file}")
        raw_html = html_file.read_text(encoding="utf-8", errors="replace")
        db = LocalCacheDB()

        if kind in ("cnki-search", "wanfang-search"):
            papers, total = (
                parse_cnki_search_results_html(raw_html, base_page_url=page_url)
                if kind == "cnki-search"
                else parse_wanfang_search_html(raw_html, base_page_url=page_url)
            )
            db.upsert_papers(papers)
            _emit_json(
                {
                    "ok": True,
                    "kind": kind,
                    "total_found": total,
                    "ingested_count": len(papers),
                    "items": [p.to_compact_dict() for p in papers],
                }
            )
            return

        if kind in ("cnki-detail", "wanfang-detail"):
            paper = (
                parse_cnki_detail_html(raw_html, page_url=page_url)
                if kind == "cnki-detail"
                else parse_wanfang_detail_html(raw_html, page_url=page_url)
            )
            db.upsert_paper(paper)
            _emit_json(
                {
                    "ok": True,
                    "kind": kind,
                    "paper": paper.model_dump(),
                    "citation_gbt7714": format_citation(paper, "gbt7714"),
                    "citation_bibtex": format_citation(paper, "bibtex"),
                }
            )
            return

        if kind == "cnki-reader":
            fallback = db.get_paper(uri) if uri else None
            paper = fallback or parse_cnki_detail_html(raw_html, page_url=page_url)
            out_dir.mkdir(parents=True, exist_ok=True)
            md_text = convert_academic_html_to_markdown(raw_html, paper=paper)
            out_path = out_dir / f"{sanitize_filename(paper.title)}.md"
            out_path.write_text(md_text, encoding="utf-8")
            db.save_fulltext_record(paper.uri, "html_reader", str(out_path), None)
            _emit_json(
                {
                    "ok": True,
                    "kind": kind,
                    "uri": paper.uri,
                    "markdown_path": str(out_path.resolve()),
                    "char_count": len(md_text),
                    "line_count": len(md_text.splitlines()),
                    "outline": [o.model_dump() for o in extract_markdown_outline(md_text)],
                }
            )
            return

        raise ScholarBridgeError(
            ErrorCode.INVALID_URI,
            f"不支持的 --kind 类型：'{kind}'。",
            action_hint="可选值：cnki-search | cnki-detail | cnki-reader | wanfang-search | wanfang-detail。",
        )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


async def _resolve_papers_by_uris(uris: list[str], profile: str = "campus") -> list[UnifiedPaper]:
    """根据一组全局 URI 批量读取缓存或在线补全文献完整元数据。"""
    papers: list[UnifiedPaper] = []
    for raw_uri in uris:
        prov_id, native_id = parse_paper_uri(raw_uri)
        prov = get_provider(prov_id, profile_name=profile)
        paper = await prov.get_detail(native_id, refresh=False)
        papers.append(paper)
    return papers


@app.command("export")
def cmd_export(
    uris: list[str] = typer.Argument(..., help="一篇或多篇文献全局 URI（如 openalex:W... cas:... cnki:...）"),
    fmt: str = typer.Option(
        "ris",
        "--format",
        "-f",
        help="导出格式：ris（NoteExpress/EndNote/Zotero/Mendeley，含PDF挂载）| bibtex | gbt7714 | csv（Excel文献综述矩阵）",
    ),
    out_file: Path | None = typer.Option(None, "--out", "-o", help="保存到指定文件路径（省略时直接打印或输出在 JSON 中）"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 输出导出结果与文件路径"),
) -> None:
    """批量导出文献集到主流文献管理软件格式（RIS / BibTeX / 国标 GB/T 7714 编号表 / Excel 综述矩阵 CSV）。"""
    try:
        fmt_key = fmt.strip().lower()
        if fmt_key not in ("ris", "bibtex", "gbt7714", "csv"):
            raise ScholarBridgeError(
                ErrorCode.INVALID_URI,
                f"不支持的批量导出格式 '{fmt}'。",
                action_hint="可选格式：`ris`、`bibtex`、`gbt7714`、`csv`。",
            )
        papers = asyncio.run(_resolve_papers_by_uris(uris, profile=profile))
        db = LocalCacheDB()

        if fmt_key == "ris":
            content = export_papers_to_ris(papers, cache_db=db)
        elif fmt_key == "bibtex":
            content = export_papers_to_bibtex_bundle(papers, cache_db=db)
        elif fmt_key == "csv":
            content = export_papers_to_csv_matrix(papers, cache_db=db)
        else:
            content = export_papers_to_gbt7714_list(papers)

        saved_path: str | None = None
        if out_file is not None:
            resolved_out = out_file.expanduser().resolve()
            resolved_out.parent.mkdir(parents=True, exist_ok=True)
            resolved_out.write_text(content, encoding="utf-8")
            saved_path = str(resolved_out)

        if as_json:
            _emit_json(
                {
                    "ok": True,
                    "format": fmt_key,
                    "count": len(papers),
                    "output_file": saved_path,
                    "content": content if saved_path is None else content[:1200],
                }
            )
        else:
            if saved_path:
                console.print(f"[green]已成功导出 {len(papers)} 篇文献 ({fmt_key.upper()}) 至：{saved_path}[/green]")
            else:
                sys.stdout.write(content)
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@sync_app.command("zotero")
def cmd_sync_zotero(
    uris: list[str] = typer.Argument(..., help="要推送至 Zotero 的一篇或多篇文献 URI"),
    out_dir: Path = typer.Option(Path("./literature"), "--out", "-o", help="RIS/BibTeX 导入备份包输出目录"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出 Zotero 同步结果"),
) -> None:
    """将文献一键实时直推至本地运行中的 Zotero 桌面端（并同步生成兼容 NoteExpress/EndNote 的带附件 .ris/.bib 包）。"""
    try:
        papers = asyncio.run(_resolve_papers_by_uris(uris, profile=profile))
        db = LocalCacheDB()
        res = asyncio.run(push_papers_to_zotero(papers, fallback_dir=out_dir, cache_db=db))
        if as_json:
            _emit_json(res)
        else:
            style = "green" if res["live_pushed_to_zotero"] else "cyan"
            console.print(
                Panel(
                    f"{res['message']}\n"
                    f"RIS 导入包：{res['ris_bundle_path']}\n"
                    f"BibTeX 包：{res['bibtex_bundle_path']}",
                    title="Zotero / NoteExpress / EndNote 文献同步完成",
                    border_style=style,
                )
            )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


@sync_app.command("obsidian")
def cmd_sync_obsidian(
    uris: list[str] = typer.Argument(..., help="要生成 Obsidian 双链文献卡片的一篇或多篇文献 URI"),
    vault_dir: Path | None = typer.Option(None, "--vault", "-v", help="Obsidian 文献笔记目录路径（未传则用全局配置或 ./obsidian_notes）"),
    profile: str = typer.Option("campus", "--profile", "-p", help="使用的校园认证 Profile"),
    as_json: bool = typer.Option(False, "--json", help="以 JSON 格式输出生成的双链卡片与 MOC 索引路径"),
) -> None:
    """将文献同步为 Obsidian / Logseq 双链文献笔记卡片（自动关联本地全文 Markdown/PDF 并更新 MOC 综述总索引）。"""
    try:
        cfg = load_global_config()
        target_vault = vault_dir or (Path(cfg.obsidian_vault_dir) if cfg.obsidian_vault_dir else Path("./obsidian_notes"))
        papers = asyncio.run(_resolve_papers_by_uris(uris, profile=profile))
        db = LocalCacheDB()
        res = sync_papers_to_obsidian_vault(papers, vault_dir=target_vault, cache_db=db)
        if as_json:
            _emit_json(res)
        else:
            notes_str = "\n".join(f"  - {p}" for p in res["note_paths"])
            console.print(
                Panel(
                    f"已同步 {res['synced_count']} 张双链文献卡片至：{res['vault_dir']}\n"
                    f"综述总索引 (MOC)：{res['moc_index_path']}\n"
                    f"笔记卡片清单：\n{notes_str}",
                    title="Obsidian 双链知识库同步完成",
                    border_style="green",
                )
            )
    except ScholarBridgeError as err:
        _handle_error(err, as_json)


def main() -> None:
    """CLI 全局可执行入口（自动配置 Windows 终端 UTF-8 输出防止学术特殊符号编码报错）。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
