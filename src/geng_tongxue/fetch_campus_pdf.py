"""基于已激活的高校 CampusAuth 浏览器会话，稳健抓取国际出版商订阅 PDF（兼容内嵌 PDF 预览页如 ScienceDirect / Wiley / IEEE / SpringerLink / ASCE / SAGE）。

严格复用 `campus_auth.broker.CampusAuthBroker` 与 `scholar_bridge.providers.doi_resolver`，
补充“点击 View PDF 后在浏览器新标签页内嵌打开 PDF（非 attachment 下载事件）”的页面上下文字节抓取逻辑，
并通过 Playwright `page.expect_popup()` 按父页严格隔离弹窗，支持单已登录 Chrome 多标签页安全真并发。
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import sys

import pymupdf4llm

from campus_auth.broker import CampusAuthBroker
from campus_auth.whitelist import AcademicDomainGuard
from scholar_bridge.providers.doi_resolver import (
    PUBLISHER_PDF_BUTTON_SELECTORS,
    normalize_doi,
    try_activate_institutional_access,
)

# 扩展国际出版商 PDF 按钮选择器（补充 ASCE Library / AIP Publishing / Taylor & Francis / Oxford / SAGE）
EXTRA_PDF_SELECTORS: tuple[str, ...] = (
    "a[href*='/doi/pdf/']",
    "a[href*='article-pdf']",
    "a.al-link.pdf",
    "a.article-pdfLink",
    "a[data-article-url*='pdf']",
    "a[title*='PDF']",
    "button[title*='PDF']",
)


async def fetch_pdf_by_doi(
    doi_raw: str,
    out_pdf: Path,
    resource_hint: str = "",
    profile_name: str = "campus",
) -> Path:
    """使用已登录的高校持久化 Chrome 会话按 DOI 抓取订阅全文 PDF 并自动转为 Markdown。"""
    doi = normalize_doi(doi_raw)
    target_url = f"https://doi.org/{doi}"
    AcademicDomainGuard.assert_permitted(target_url)

    all_selectors = tuple(PUBLISHER_PDF_BUTTON_SELECTORS) + EXTRA_PDF_SELECTORS
    broker = CampusAuthBroker(profile_name=profile_name)
    async with broker.connect_session(auto_launch=False) as (_, context, state):
        if resource_hint:
            try:
                await broker.ensure_resource_unlocked(context, resource_hint)
            except Exception:
                pass

        page = await context.new_page()
        pdf_page = page
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
            await asyncio.sleep(3.0)

            # 查找 PDF 按钮；若未见则尝试自动触发当前已绑定高校的 CARSI / SAML 单点登录
            matched_btn = None
            for sel in all_selectors:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    matched_btn = loc
                    break

            if matched_btn is None:
                idp = state.university.idp_entity_id if state.university else ""
                inst_en = state.university.name_en if state.university else ""
                inst_zh = state.university.name_zh if state.university else ""
                await try_activate_institutional_access(
                    page,
                    inst_en=inst_en,
                    inst_zh=inst_zh,
                    idp_entity_id=idp,
                )
                await asyncio.sleep(3.0)
                for sel in all_selectors:
                    loc = page.locator(sel).first
                    if await loc.count() > 0 and await loc.is_visible():
                        matched_btn = loc
                        break

            # 兜底：若 ASCE Library 已完成页面加载，直接尝试 /doi/pdf/<doi>
            if matched_btn is None and "ascelibrary.org" in page.url.lower():
                direct_asce = f"https://ascelibrary.org/doi/pdf/{doi}"
                await page.goto(direct_asce, wait_until="domcontentloaded", timeout=35000)
                await asyncio.sleep(3.0)
                pdf_page = page
            elif matched_btn is None:
                raise RuntimeError(f"未在落地页 ({page.url}) 检测到可用的 PDF 下载按钮。")
            else:
                # 精准绑定当前 page 的弹窗事件（按 opener 严格隔离），支持同一已登录 Chrome 内多标签页安全真并发
                try:
                    async with page.expect_popup(timeout=8000) as popup_info:
                        await matched_btn.click()
                    pdf_page = await popup_info.value
                    try:
                        await pdf_page.wait_for_load_state("domcontentloaded", timeout=25000)
                    except Exception:
                        pass
                    await asyncio.sleep(2.0)
                except Exception:
                    # 若点击按钮未打开新弹窗而是在当前页原地导航，则继续沿用当前 page
                    await asyncio.sleep(4.0)
                    pdf_page = page

            # Wiley 按钮常跳到 ReadCube HTML 壳页 /doi/epdf/，改为直接抓取 /doi/pdfdirect/ 原始 PDF 流
            fetch_url = pdf_page.url
            if "/doi/epdf/" in fetch_url:
                fetch_url = fetch_url.replace("/doi/epdf/", "/doi/pdfdirect/")
                await pdf_page.goto(fetch_url, wait_until="domcontentloaded", timeout=35000)
                await asyncio.sleep(2.0)

            # IEEE Xplore 按钮跳转到 /stamp/stamp.jsp 壳页，真实 PDF 流在内嵌 iframe (/stampPDF/getPDF.jsp)
            if "ieeexplore.ieee.org" in fetch_url:
                if "/document/" in fetch_url:
                    arnum = fetch_url.rstrip("/").split("/")[-1].split("?")[0]
                    await pdf_page.goto(
                        f"https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber={arnum}",
                        wait_until="domcontentloaded",
                        timeout=35000,
                    )
                    await asyncio.sleep(3.0)
                    fetch_url = pdf_page.url
                if "/stamp/stamp.jsp" in fetch_url:
                    iframe_src = await pdf_page.evaluate(
                        """() => {
                            const f = document.querySelector('iframe[src*="getPDF"], iframe[src*="pdf"], iframe');
                            return f ? f.src : '';
                        }"""
                    )
                    if iframe_src:
                        fetch_url = iframe_src
                    else:
                        fetch_url = fetch_url.replace("/stamp/stamp.jsp", "/stampPDF/getPDF.jsp")

            # SpringerLink 按钮直链 /content/pdf/10.xxxx.pdf 时确保使用绝对 URL
            if "link.springer.com" in fetch_url and "/article/" in fetch_url and matched_btn is not None:
                href = await matched_btn.get_attribute("href")
                if href and ".pdf" in href:
                    fetch_url = href if href.startswith("http") else f"https://link.springer.com{href}"

            # 走浏览器原生网络栈抓取完整 PDF 字节（自动复用已登录校园机构 Cookie 与 TLS 会话）
            b64 = await pdf_page.evaluate(
                """async (targetUrl) => {
                    const r = await fetch(targetUrl);
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    const buf = await r.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    const chunk = 0x8000;
                    for (let i = 0; i < bytes.length; i += chunk) {
                        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                    }
                    return btoa(bin);
                }""",
                fetch_url,
            )
            raw = base64.b64decode(b64)
            if not raw.startswith(b"%PDF"):
                raise RuntimeError(f"抓取结果并非有效 PDF（页面={pdf_page.url}，头部={raw[:40]!r}）。")

            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            out_pdf.write_bytes(raw)
            md_text = pymupdf4llm.to_markdown(str(out_pdf))
            out_pdf.with_suffix(".md").write_text(md_text, encoding="utf-8")
            print(f"OK_FETCHED_PDF={out_pdf} bytes={len(raw)} md_chars={len(md_text)}")
            return out_pdf
        finally:
            if pdf_page is not page:
                try:
                    await pdf_page.close()
                except Exception:
                    pass
            try:
                await page.close()
            except Exception:
                pass


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("用法: python -m geng_tongxue.fetch_campus_pdf <DOI> <OUT_PDF> [resource_hint] [profile_name]")
        raise SystemExit(1)
    asyncio.run(
        fetch_pdf_by_doi(
            sys.argv[1],
            Path(sys.argv[2]),
            sys.argv[3] if len(sys.argv) > 3 else "",
            sys.argv[4] if len(sys.argv) > 4 else "campus",
        )
    )
