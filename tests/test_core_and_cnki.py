"""ScholarBridge 核心公共模块、校园门户安全护栏、知网解析器与 CLI 全链路单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf  # 用于动态生成真实测试 PDF 验证转换流水线
import pytest
from typer.testing import CliRunner

from campus_auth.broker import build_carsi_sso_url
from campus_auth.models import CampusAuthError, CampusAuthErrorCode
from campus_auth.registry import resolve_university
from campus_auth.whitelist import AcademicDomainGuard
from scholar_bridge.cli import app
from scholar_bridge.core.browser import (
    infer_access_mode,
    inspect_html_for_security_gate,
    resolve_portal_url,
)
from scholar_bridge.core.cache import LocalCacheDB, deduplicate_papers
from scholar_bridge.core.citations import format_bibtex, format_gbt7714
from scholar_bridge.core.config import RateLimitConfig
from scholar_bridge.core.converter import (
    convert_academic_html_to_markdown,
    convert_pdf_to_markdown,
    extract_markdown_outline,
)
from scholar_bridge.core.limiter import PoliteRateLimiter
from scholar_bridge.core.models import DocType, ErrorCode, ScholarBridgeError, UnifiedPaper
from scholar_bridge.core.exporters import (
    build_zotero_connector_item,
    export_papers_to_bibtex_bundle,
    export_papers_to_csv_matrix,
    export_papers_to_ris,
    sync_papers_to_obsidian_vault,
)
from scholar_bridge.providers.arxiv import parse_arxiv_atom_xml
from scholar_bridge.providers.cas import parse_chinaxiv_search_html
from scholar_bridge.providers.cnki import (
    parse_cnki_citation_items_html,
    parse_cnki_detail_html,
    parse_cnki_search_results_html,
)
from scholar_bridge.providers.doi_resolver import (
    build_institutional_wayf_url,
    normalize_doi,
    parse_crossref_message,
)
from scholar_bridge.providers.google_scholar import parse_google_scholar_html
from scholar_bridge.providers.ncpssd import parse_ncpssd_json_rows
from scholar_bridge.providers.openalex import parse_openalex_work, reconstruct_openalex_abstract
from scholar_bridge.providers.semantic_scholar import parse_s2_paper
from scholar_bridge.providers.wanfang import parse_wanfang_search_html

runner = CliRunner()


def test_webvpn_url_resolution_and_access_mode() -> None:
    """验证深信服等高校 WebVPN 动态重写路径下的相对链接保持与接入模式推断。"""
    webvpn_search_url = (
        "https://webvpn.tsinghua.edu.cn/https/77726476706e69737468656265737421/"
        "kns8s/defaultresult/index"
    )
    rel_href = "/https/77726476706e69737468656265737421/kcms2/article/abstract?v=abc12345"
    resolved = resolve_portal_url(webvpn_search_url, rel_href)
    assert resolved.startswith("https://webvpn.tsinghua.edu.cn/https/77726476706e")
    assert "v=abc12345" in resolved

    assert infer_access_mode(webvpn_search_url, "清华大学图书馆") == "webvpn"
    assert infer_access_mode("https://kns.cnki.net/kns8s/", "浙江省图书馆") == "public_library"
    assert infer_access_mode("https://kns.cnki.net/kns8s/", "北京大学") == "direct_ip_or_carsi"


def test_security_and_compliance_gates() -> None:
    """验证遇到平台安全验证或校园门户会话超时时立即中止并返回准确错误码（绝不绕过）。"""
    # 1. 触发滑块/验证码安全暂停
    err_captcha = inspect_html_for_security_gate(
        url="https://kns.cnki.net/verify/home?returnUrl=...",
        title="安全验证 - 中国知网",
        visible_text_sample="访问过于频繁，请拖动下方滑块完成拼图",
    )
    assert err_captcha is not None
    assert err_captcha.code == ErrorCode.HUMAN_VERIFICATION_REQUIRED

    # 2. 触发校园统一身份认证超时重定向提示
    err_login = inspect_html_for_security_gate(
        url="https://idas.xx.edu.cn/authserver/login?service=...",
        title="统一身份认证平台",
        visible_text_sample="请输入学工号与密码",
        has_password_input=True,
    )
    assert err_login is not None
    assert err_login.code == ErrorCode.AUTH_REQUIRED

    # 3. 正常知网检索页顺利放行
    ok_res = inspect_html_for_security_gate(
        url="https://kns.cnki.net/kns8s/defaultresult/index",
        title="高级检索 - 中国知网",
        visible_text_sample="学术期刊 学位论文 会议 报纸 共找到 1,280 条结果",
    )
    assert ok_res is None


def test_parse_cnki_search_results_html() -> None:
    """验证知网 KNS8S 检索结果列表解析（含角标清理、硕博分类与权威期刊自动打标）。"""
    sample_html = """
    <html><body>
      <span class="pagerTitleCell">共找到 <em>328</em> 条结果</span>
      <table class="result-table-list">
        <tbody>
          <tr>
            <td><input class="cbItem" type="checkbox" value="CJFDLAST2025!JSJX202502008!1!0" /></td>
            <td class="name">
              <a class="fz14" href="/kcms2/article/abstract?v=xyz987">
                面向复杂推理的大模型多智能体协同框架<span class="mark">网络首发</span>
              </a>
            </td>
            <td class="author"><a>张三</a><a>李四</a><a>王五</a><a>赵六</a></td>
            <td class="source"><a>计算机学报</a></td>
            <td class="date">2025-02-18</td>
            <td class="data">期刊</td>
            <td class="quote"><a>46</a></td>
            <td class="download"><a>1,205</a></td>
            <td class="operat">
              <a class="icon-html" title="HTML阅读" href="/KXReader/Detail?invoice=abc">HTML</a>
              <a class="icon-download" title="下载" href="/bar/dl">DL</a>
            </td>
          </tr>
          <tr>
            <td><input class="cbItem" type="checkbox" value="CDFDLAST2024!102489901.nh!2!0" /></td>
            <td class="name">
              <a class="fz14" href="/kcms2/article/abstract?v=phd555">知识增强检索生成关键技术研究</a>
            </td>
            <td class="author"><a>陈七</a></td>
            <td class="source"><a>浙江大学</a></td>
            <td class="date">2024-06-01</td>
            <td class="data">博士</td>
            <td class="quote">12</td>
            <td class="download">530</td>
            <td class="operat"><a class="icon-download" href="/phd/dl"></a></td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """
    base_url = "https://webvpn.zju.edu.cn/https/token123/kns8s/defaultresult/index"
    papers, total = parse_cnki_search_results_html(sample_html, base_page_url=base_url)

    assert total == 328
    assert len(papers) == 2

    p1 = papers[0]
    assert p1.uri == "cnki:CJFDLAST2025:JSJX202502008"
    assert p1.title == "面向复杂推理的大模型多智能体协同框架"
    assert p1.authors == ["张三", "李四", "王五", "赵六"]
    assert p1.venue == "计算机学报"
    assert p1.year == 2025
    assert p1.doc_type == DocType.JOURNAL
    assert p1.cited_count == 46
    assert p1.download_count == 1205
    assert p1.has_html_fulltext is True
    assert "CCF-T1中文" in p1.quality_tags
    assert "北大核心" in p1.quality_tags
    assert p1.url.startswith("https://webvpn.zju.edu.cn/kcms2/")

    p2 = papers[1]
    assert p2.doc_type == DocType.THESIS_PHD
    assert p2.degree_level == "博士"
    assert p2.venue == "浙江大学"


def test_parse_cnki_detail_and_citations_and_gbt7714() -> None:
    """验证知网 KCMS2 详情页、引文列表解析及国标 GB/T 7714-2015 引文格式化。"""
    detail_html = """
    <html><body>
      <input id="paramdbcode" value="CJFD" />
      <input id="paramfilename" value="RJXB202501002" />
      <div class="wx-tit">
        <h1>检索增强生成综述与前沿展望<span>网络首发</span></h1>
        <div class="tag-box"><span>北大核心</span><span>CSCD</span><span>EI</span></div>
      </div>
      <h3 class="author"><a>刘一1</a><a>陈二2</a><a>张三1</a><a>李四2</a></h3>
      <h3 class="author"><a>1. 清华大学计算机科学与技术系</a><a>2. 中国科学院计算技术研究所</a></h3>
      <span id="ChDivSummary">本文系统梳理了检索增强生成（RAG）在学术与工业界的最新演进脉络。</span>
      <p class="keywords"><a>检索增强生成;</a><a>大语言模型;</a><a>知识图谱</a></p>
      <p class="funds"><a>国家自然科学基金(62472001);</a></p>
      <div class="row"><span class="rowtit">DOI：</span><p>10.13328/j.cnki.jos.007123</p></div>
      <div class="row"><span class="rowtit">页码：</span><p>25-48</p></div>
      <div class="sourinfo">
        <p class="title"><a>软件学报</a></p>
        <p>2025, 36(01) ISSN: 1000-9825</p>
      </div>
      <div id="DownLoadParts">
        <a id="onlineRead" href="/KXReader/Detail?id=111">HTML阅读</a>
        <a id="pdfDown" href="/dl/pdf?id=111">PDF下载</a>
      </div>
      <div id="refpart">
        <ul>
          <li>[1] Lewis P, et al. <a href="/kcms2/article/abstract?filename=REF001">Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks</a>. 2020.</li>
        </ul>
      </div>
      <div id="citedpart">
        <ul>
          <li>[1] 王明. <a href="/kcms2/article/abstract?dbname=CJFD2025&filename=CITE002">领域知识库构建方法研究</a>[J]. 计算机科学, 2025.</li>
        </ul>
      </div>
    </body></html>
    """
    paper = parse_cnki_detail_html(detail_html, page_url="https://kns.cnki.net/kcms2/article/abstract?v=1")
    assert paper.uri == "cnki:CJFD:RJXB202501002"
    assert paper.title == "检索增强生成综述与前沿展望"
    assert paper.authors == ["刘一", "陈二", "张三", "李四"]
    assert len(paper.institutions) == 2
    assert paper.venue == "软件学报"
    assert paper.year == 2025
    assert paper.volume == "36"
    assert paper.issue == "01"
    assert paper.pages == "25-48"
    assert paper.doi == "10.13328/j.cnki.jos.007123"
    assert "CCF-T1中文" in paper.quality_tags
    assert "CSCD" in paper.quality_tags
    assert paper.has_html_fulltext is True
    assert paper.has_pdf_fulltext is True

    # 验证国标 GB/T 7714-2015（4 位中文作者自动保留前 3 位并加 ', 等'）
    gbt = format_gbt7714(paper)
    assert gbt == (
        "刘一, 陈二, 张三, 等. 检索增强生成综述与前沿展望[J]. "
        "软件学报, 2025, 36(01): 25-48. DOI:10.13328/j.cnki.jos.007123."
    )

    bib = format_bibtex(paper)
    assert "@article{" in bib
    assert "journal = {软件学报}" in bib
    assert "pages = {25-48}" in bib

    refs, cited = parse_cnki_citation_items_html(detail_html, "https://kns.cnki.net/kcms2/article/abstract")
    assert len(refs) == 1
    assert refs[0].year == 2020
    assert len(cited) == 1
    assert cited[0].uri == "cnki:CJFD2025:CITE002"


def test_html_and_pdf_to_markdown_with_outline(tmp_path: Path) -> None:
    """验证学术 HTML 阅读页（含公式与表格）及真实 PDF 转 Markdown 与行号大纲生成。"""
    paper = UnifiedPaper(
        uri="cnki:CJFD2025:TEST001",
        provider="cnki",
        native_id="CJFD2025:TEST001",
        title="混合检索架构实验分析",
        authors=["张伟", "李娜"],
        venue="计算机研究与发展",
        year=2025,
        abstract="本文提出了一种融合稠密向量与稀疏关键词的混合检索模型。",
        quality_tags=["CCF-T1中文", "北大核心"],
    )

    reader_html = """
    <html><body>
      <nav>顶部工具栏噪点</nav>
      <div class="content-main">
        <h2>1 引言</h2>
        <p>在知识密集型任务中，检索得分定义为 <span data-latex="S(q, d) = \\alpha S_{dense} + (1-\\alpha) S_{bm25}"></span>。</p>
        <h2>2 实验结果对比</h2>
        <table>
          <tr><th>模型名称</th><th>Recall@5</th><th>MRR@10</th></tr>
          <tr><td>BM25 基线</td><td>68.4%</td><td>51.2%</td></tr>
          <tr><td>本文混合模型</td><td>84.9%</td><td>72.6%</td></tr>
        </table>
        <figcaption>表1 不同检索模型在中文学术问答集上的准确率对比</figcaption>
      </div>
    </body></html>
    """
    md_from_html = convert_academic_html_to_markdown(reader_html, paper=paper)
    assert "$S(q, d) = \\alpha S_{dense} + (1-\\alpha) S_{bm25}$" in md_from_html
    assert "| 模型名称 | Recall@5 | MRR@10 |" in md_from_html
    assert "| 本文混合模型 | 84.9% | 72.6% |" in md_from_html
    assert "顶部工具栏噪点" not in md_from_html

    outline = extract_markdown_outline(md_from_html)
    headings = [item.heading for item in outline]
    assert "摘要" in headings
    assert "1 引言" in headings
    assert "2 实验结果对比" in headings
    assert all(item.line_number >= 1 for item in outline)

    # 动态创建真实 PDF 并测试 PyMuPDF4LLM 转换通道
    pdf_file = tmp_path / "sample_paper.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "1 Introduction\n\nThis is a real PDF test paragraph for ScholarBridge.", fontsize=12)
    doc.save(str(pdf_file))
    doc.close()

    md_from_pdf = convert_pdf_to_markdown(pdf_file, paper=paper)
    assert "This is a real PDF test paragraph for ScholarBridge." in md_from_pdf
    assert 'extraction_mode: "pdf_converted"' in md_from_pdf


def test_cache_dedup_and_rate_limiter_quota_breaker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 SQLite 本地缓存、跨库去重以及全文下载配额硬性熔断保护。"""
    monkeypatch.setenv("SCHOLAR_BRIDGE_HOME", str(tmp_path))
    db = LocalCacheDB()
    cfg = RateLimitConfig(
        min_request_interval_sec=0.5,
        max_request_interval_sec=1.0,
        max_downloads_per_minute=2,
        max_downloads_per_day=5,
    )
    limiter = PoliteRateLimiter(cache_db=db, config=cfg)

    # 记录 2 次下载后，第 3 次应立即触发每分钟配额熔断
    limiter.check_download_quota("cnki")
    limiter.record_download("cnki")
    limiter.check_download_quota("cnki")
    limiter.record_download("cnki")

    with pytest.raises(ScholarBridgeError) as exc_info:
        limiter.check_download_quota("cnki")
    assert exc_info.value.code == ErrorCode.RATE_LIMIT_EXCEEDED

    # 验证跨库文献去重（优先保留具备全文可用性与完整摘要的记录）
    dup_a = UnifiedPaper(
        uri="wanfang:WF001",
        provider="wanfang",
        native_id="WF001",
        title="大模型智能体综述",
        authors=["王磊"],
        year=2025,
        has_html_fulltext=False,
    )
    dup_b = UnifiedPaper(
        uri="cnki:CJFD:CN001",
        provider="cnki",
        native_id="CJFD:CN001",
        title="大模型智能体综述！",
        authors=["王磊"],
        year=2025,
        abstract="详细摘要内容",
        has_html_fulltext=True,
    )
    deduped = deduplicate_papers([dup_a, dup_b])
    assert len(deduped) == 1
    assert deduped[0].uri == "cnki:CJFD:CN001"


def test_cli_json_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 acad CLI 核心子命令在 --json 模式下的机器可读输出与缓存引文导出。"""
    monkeypatch.setenv("SCHOLAR_BRIDGE_HOME", str(tmp_path))

    res_ver = runner.invoke(app, ["version", "--json"])
    assert res_ver.exit_code == 0
    assert json.loads(res_ver.stdout)["command"] == "acad"

    res_prov = runner.invoke(app, ["providers", "--json"])
    assert res_prov.exit_code == 0
    prov_data = json.loads(res_prov.stdout)
    assert prov_data["ok"] is True
    assert any(p["id"] == "cnki" for p in prov_data["providers"])

    # 预置一篇带有完整摘要的缓存文献，测试 `acad cite --json` 与 `acad detail --json` 零网络秒回
    db = LocalCacheDB()
    db.upsert_paper(
        UnifiedPaper(
            uri="cnki:CMFD2025:10250001.nh",
            provider="cnki",
            native_id="CMFD2025:10250001.nh",
            title="基于校园知识图谱的智能问答系统研究",
            authors=["赵敏"],
            venue="复旦大学",
            year=2025,
            doc_type=DocType.THESIS_MASTER,
            abstract="针对高校图书馆智能咨询场景设计了知识图谱问答系统。",
        )
    )

    res_cite = runner.invoke(app, ["cite", "cnki:CMFD2025:10250001.nh", "--style", "gbt7714", "--json"])
    assert res_cite.exit_code == 0
    cite_payload = json.loads(res_cite.stdout)
    assert cite_payload["ok"] is True
    assert cite_payload["citation"] == "赵敏. 基于校园知识图谱的智能问答系统研究[D]. 复旦大学, 2025."


def test_2026_cnki_detail_and_domestic_phase2_parsers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证新版知网详情页 DOM 以及中科院 ChinaXiv、国家哲社科、万方解析器。"""
    monkeypatch.setenv("SCHOLAR_BRIDGE_HOME", str(tmp_path))

    # 1. 2026 新版知网详情页实测结构（.top-tip 页码、ul.operate-btn > li.btn-html > a、#nxgp-kcms-data-ref-*）
    cnki_2026_html = """
    <html><body>
      <div class="doc-top"><div class="top-first"><div class="top-tip">
        <a class="publication-name">水利学报</a>
        <a>2026 ,57 (03)</a>
        <span>: 72-75+86</span>
      </div></div></div>
      <div class="brief"><div class="wx-tit">
        <h1>基于物理约束深度学习的流域洪水预报方法</h1>
        <h3 class="author" id="authorpart"><span><a>王建国</a><a>李明</a></span></h3>
        <h3 class="author"><span><a>示例大学土木水利学院</a></span></h3>
      </div></div>
      <div class="row abstract-row"><span id="ChDivSummary" class="abstract-text">提出了融合物理机制的流域洪水预报大模型。</span></div>
      <ul class="operate-btn">
        <div class="extend-btns"><li class="btn-html"><a href="https://bar.cnki.net/bar/download/order?id=h1">HTML阅读</a></li></div>
        <div class="download-btns"><li class="btn-dlpdf"><a id="pdfDown" href="https://bar.cnki.net/bar/download/order?id=p1">PDF下载</a></li></div>
      </ul>
      <div id="refpartdiv">
        <div id="nxgp-kcms-data-ref-references-journal"><ul class="ebBd">
          <li>[1] 张三. <a class="document-title" href="/kcms2/article/abstract?filename=SLXB202401">新安江模型综述</a> 2024.</li>
        </ul></div>
      </div>
    </body></html>
    """
    html_file = tmp_path / "cnki_2026.html"
    html_file.write_text(cnki_2026_html, encoding="utf-8")
    ingest_res = runner.invoke(
        app,
        ["ingest-html", str(html_file), "--kind", "cnki-detail", "--url", "https://kns.cnki.net/kcms2/article/abstract?v=demo01"],
    )
    assert ingest_res.exit_code == 0
    ingested = json.loads(ingest_res.stdout)
    assert ingested["paper"]["venue"] == "水利学报"
    assert ingested["paper"]["pages"] == "72-75+86"
    assert ingested["paper"]["has_html_fulltext"] is True
    assert "水利顶刊" in ingested["paper"]["quality_tags"]
    assert "72-75+86" in ingested["citation_gbt7714"]

    # 2. 中科院 ChinaXiv 列表解析
    cas_html = """
    <ul><li>
      <div class="flex hd"><div class="flex_item"><em><a href="/abs/202611.00304">1. ChinaXiv:202611.00304</a></em></div>
      <a href="/user/download.htm?uuid=abc123">下载全文</a></div>
      <h3><a href="/abs/202611.00304">流域水文大模型预印本研究</a></h3>
      <p><span><font class="label">提交时间：</font> 2026-11-23</span>
         <span><font class="label">合作期刊:</font> <a>《水科学进展》</a></span></p>
      <div class="name"><a>周涛</a><a>吴越</a></div>
      <p><font class="label">摘要：</font> 针对复杂流域构建了水文基础预训练模型。</p>
    </li></ul>
    """
    cas_papers = parse_chinaxiv_search_html(cas_html)
    assert len(cas_papers) == 1
    assert cas_papers[0].uri == "cas:202611.00304"
    assert cas_papers[0].has_pdf_fulltext is True
    assert "北大核心" in cas_papers[0].quality_tags

    # 3. 国家哲社科文献中心 JSON 解析
    ncpssd_papers = parse_ncpssd_json_rows(
        [
            {
                "id": "PRP999",
                "title": "数字水网治理现代化研究",
                "creator": "林海[1];郑洁[2]",
                "institutions": "[1]清华大学公共管理学院;[2]南京大学",
                "cbw_name": "管理世界",
                "years": "2026",
                "beginpage": "12",
                "endpage": "25",
                "remark": "探讨了国家水网数字化治理体系。",
                "subject": "数字治理;智慧水利",
                "pdfurl": "https://ftprp.ncpssd.cn/pdf/test.pdf",
            }
        ]
    )
    assert len(ncpssd_papers) == 1
    assert ncpssd_papers[0].authors == ["林海", "郑洁"]
    assert "CSSCI" in ncpssd_papers[0].quality_tags
    assert ncpssd_papers[0].pages == "12-25"

    # 4. 万方数据列表解析
    wf_html = """
    <div class="search-num">找到相关记录 <span>156</span> 条</div>
    <div class="normal-list">
      <div class="title-area"><span class="essay-type">[学位论文]</span>
        <a class="title" href="https://d.wanfangdata.com.cn/thesis/D03512345">河口海岸水动力数值模拟研究</a>
      </div>
      <div class="author-area"><a>孙浩</a></div>
      <div class="degree-unit">清华大学</div>
      <div class="source-area">2025</div>
      <div class="abstract-area">摘要：开展了河口三维水动力高精度模拟。</div>
      <a class="download-btn">下载全文</a>
    </div>
    """
    wf_papers, wf_total = parse_wanfang_search_html(wf_html, "https://s.wanfangdata.com.cn/paper?q=水动力")
    assert wf_total == 156
    assert len(wf_papers) == 1
    assert wf_papers[0].uri == "wanfang:thesis_D03512345"
    assert wf_papers[0].doc_type == DocType.THESIS


def test_phase3_international_providers_and_english_gbt7714() -> None:
    """验证 OpenAlex 倒排摘要还原、国际顶刊 SCI/CCF 打标、S2 与 Crossref/DOI 解析及英文 GB/T 7714 格式。"""
    inv_idx = {
        "Deep": [0],
        "learning": [1],
        "improves": [2],
        "rainfall-runoff": [3],
        "modeling": [4],
        "significantly.": [5],
    }
    assert reconstruct_openalex_abstract(inv_idx) == "Deep learning improves rainfall-runoff modeling significantly."

    oa_work = {
        "id": "https://openalex.org/W4390012345",
        "display_name": "Physics-Informed Deep Learning for Global Streamflow Forecasting",
        "doi": "https://doi.org/10.1029/2024WR037890",
        "publication_year": 2025,
        "publication_date": "2025-04-12",
        "type": "article",
        "cited_by_count": 142,
        "authorships": [
            {"author": {"display_name": "Frederik Kratzert"}, "institutions": [{"display_name": "Google Research"}]},
            {"author": {"display_name": "Daniel Klotz"}, "institutions": []},
            {"author": {"display_name": "Sepp Hochreiter"}, "institutions": []},
            {"author": {"display_name": "Grey Nearing"}, "institutions": []},
        ],
        "primary_location": {
            "source": {"display_name": "Water Resources Research", "issn_l": "0043-1397"},
            "landing_page_url": "https://agupubs.onlinelibrary.wiley.com/doi/10.1029/2024WR037890",
        },
        "biblio": {"volume": "61", "issue": "4", "first_page": "1", "last_page": "22"},
        "open_access": {"is_oa": True},
        "best_oa_location": {"pdf_url": "https://arxiv.org/pdf/2401.00001.pdf"},
        "abstract_inverted_index": inv_idx,
    }
    oa_paper = parse_openalex_work(oa_work)
    assert oa_paper.uri == "openalex:W4390012345"
    assert oa_paper.doi == "10.1029/2024WR037890"
    assert "水利国际顶刊" in oa_paper.quality_tags
    assert "SCI-1区Top" in oa_paper.quality_tags
    assert "高被引论文" in oa_paper.quality_tags
    assert oa_paper.has_pdf_fulltext is True

    # 验证 >3 位英文作者在 GB/T 7714-2015 中自动使用 ', et al.'
    en_gbt = format_gbt7714(oa_paper)
    assert ", et al." in en_gbt
    assert "Water Resources Research, 2025, 61(4): 1-22." in en_gbt

    # 验证 Semantic Scholar 与 Crossref DOI 解析
    s2_p = parse_s2_paper(
        {
            "paperId": "abcdef123456",
            "title": "Attention Is All You Need",
            "authors": [{"name": "Ashish Vaswani"}],
            "venue": "Neural Information Processing Systems",
            "year": 2017,
            "citationCount": 120000,
            "influentialCitationCount": 18500,
            "externalIds": {"ArXiv": "1706.03762"},
            "publicationTypes": ["Conference"],
        }
    )
    assert "CCF-A" in s2_p.quality_tags
    assert s2_p.has_pdf_fulltext is True

    assert normalize_doi("https://doi.org/10.1016/j.jhydrol.2025.132001") == "10.1016/j.jhydrol.2025.132001"
    cr_p = parse_crossref_message(
        {
            "title": ["Hybrid LSTM-Transformer for Flood Prediction"],
            "author": [{"given": "Wei", "family": "Zhang"}],
            "container-title": ["Journal of Hydrology"],
            "issued": {"date-parts": [[2025]]},
            "volume": "630",
            "page": "132001",
            "abstract": "<jats:p>A hybrid flood prediction model.</jats:p>",
        },
        doi="10.1016/j.jhydrol.2025.132001",
    )
    assert "SCI-1区Top" in cr_p.quality_tags
    assert cr_p.abstract == "A hybrid flood prediction model."


def test_nature_wayf_gscholar_arxiv_and_reference_managers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 Nature 高校机构认证 URL、Google Scholar 解析与验证码门禁、arXiv 解析及 Zotero/NoteExpress/Obsidian 联动。"""
    monkeypatch.setenv("SCHOLAR_BRIDGE_HOME", str(tmp_path))

    # 1. Nature / Elsevier 官方高校机构 Wayfinder 路由构造
    nature_wayf = build_institutional_wayf_url("https://www.nature.com/articles/s41586-024-07145-1")
    assert nature_wayf is not None
    assert nature_wayf.startswith("https://wayf.springernature.com/?redirect_uri=")
    sd_wayf = build_institutional_wayf_url("https://www.sciencedirect.com/science/article/pii/S0022169424001234")
    assert sd_wayf is not None
    assert "activate/shibboleth" in sd_wayf

    # 2. Google Scholar reCAPTCHA 0 毫秒安全暂停门禁与结果 DOM 解析
    gs_gate = inspect_html_for_security_gate(
        url="https://scholar.google.com/sorry/index?continue=...",
        title="请证明您不是机器人",
        visible_text_sample="Our systems have detected unusual traffic from your computer network.",
    )
    assert gs_gate is not None
    assert gs_gate.code == ErrorCode.HUMAN_VERIFICATION_REQUIRED

    gs_html = """
    <div id="gs_ab_md"><div class="gs_ab_mdw">找到约 14,500 条结果</div></div>
    <div class="gs_r gs_or gs_scl" data-cid="GSCID001">
      <div class="gs_or_ggsm"><a href="https://arxiv.org/pdf/2403.0001.pdf">[PDF] arxiv.org</a></div>
      <div class="gs_ri">
        <h3 class="gs_rt"><span class="gs_ctc">[PDF]</span><a href="https://www.nature.com/articles/s41586-024-07145-1">Global prediction of extreme floods</a></h3>
        <div class="gs_a">G Nearing, D Cohen - Nature, 2024 - nature.com</div>
        <div class="gs_rs">Accurate flood forecasting in ungauged basins using encoder-decoder LSTMs.</div>
        <div class="gs_fl"><a>被引用次数：733</a></div>
      </div>
    </div>
    """
    gs_papers, gs_total = parse_google_scholar_html(gs_html)
    assert gs_total == 14500
    assert len(gs_papers) == 1
    assert gs_papers[0].cited_count == 733
    assert gs_papers[0].has_pdf_fulltext is True
    assert "Nature正刊" in gs_papers[0].quality_tags

    # 3. arXiv Atom XML 解析
    arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <opensearch:totalResults>42</opensearch:totalResults>
      <entry>
        <id>http://arxiv.org/abs/2501.12345v2</id>
        <published>2025-01-20T00:00:00Z</published>
        <title>Foundation Models for Hydrology</title>
        <summary>A foundation model trained on global river discharge.</summary>
        <author><name>Alice Smith</name></author>
        <arxiv:primary_category term="cs.LG"/>
      </entry>
    </feed>"""
    ax_papers, ax_total = parse_arxiv_atom_xml(arxiv_xml)
    assert ax_total == 42
    assert ax_papers[0].uri == "arxiv:2501.12345"
    assert ax_papers[0].pdf_download_url == "https://arxiv.org/pdf/2501.12345.pdf"

    # 4. Zotero / NoteExpress / EndNote RIS（含本地 PDF L1 附件自动挂载）、CSV 综述矩阵与 Obsidian 双链卡片同步
    db = LocalCacheDB()
    dummy_pdf = tmp_path / "nature_flood.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4 dummy")
    p_sample = gs_papers[0].model_copy(update={"doi": "10.1038/s41586-024-07145-1", "pages": "559-563", "volume": "627"})
    db.upsert_paper(p_sample)
    db.save_fulltext_record(p_sample.uri, "pdf_converted", None, str(dummy_pdf))

    ris_txt = export_papers_to_ris([p_sample], cache_db=db)
    assert "TY  - JOUR" in ris_txt
    assert "SP  - 559" in ris_txt
    assert "EP  - 563" in ris_txt
    assert "L1  - file:///" in ris_txt  # 本地 PDF 自动挂载至 NoteExpress / EndNote / Zotero

    bib_txt = export_papers_to_bibtex_bundle([p_sample], cache_db=db)
    assert "file = {:" in bib_txt

    csv_txt = export_papers_to_csv_matrix([p_sample], cache_db=db)
    assert csv_txt.startswith("\ufeff")
    assert "Global prediction of extreme floods" in csv_txt

    zot_item = build_zotero_connector_item(p_sample)
    assert zot_item["itemType"] == "journalArticle"
    assert zot_item["creators"][0]["lastName"] == "Nearing"

    obs_vault = tmp_path / "obsidian_vault"
    obs_res = sync_papers_to_obsidian_vault([p_sample], vault_dir=obs_vault, cache_db=db)
    assert obs_res["synced_count"] == 1
    assert Path(obs_res["moc_index_path"]).exists()
    assert "[[" in Path(obs_res["moc_index_path"]).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_standalone_campus_auth_whitelist_sso_and_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证独立 campus_auth 包的零反向耦合、教务/财务/邮箱域名物理阻断、7 大库 CARSI 公式及 MCP Server 工具。"""
    monkeypatch.setenv("SCHOLAR_BRIDGE_HOME", str(tmp_path))

    # 1. 静态架构校验：确保独立登录包 src/campus_auth 对 scholar_bridge 零导入耦合
    campus_pkg_dir = Path(__file__).resolve().parent.parent / "src" / "campus_auth"
    for py_file in campus_pkg_dir.glob("*.py"):
        src_text = py_file.read_text(encoding="utf-8")
        assert "from scholar_bridge" not in src_text
        assert "import scholar_bridge" not in src_text

    # 2. 学术白名单沙盒：放行中外学术库与认证网关，硬性阻断教务/财务/邮箱等敏感系统
    AcademicDomainGuard.assert_permitted("https://kns.cnki.net/kns8s/")
    AcademicDomainGuard.assert_permitted("https://www.nature.com/articles/s41586-024-07145-1")
    AcademicDomainGuard.assert_permitted("https://idp.tsinghua.edu.cn/idp/shibboleth")
    AcademicDomainGuard.assert_permitted("https://authserver.tsinghua.edu.cn/authserver/login")

    for forbidden_url in (
        "https://jwxt.tsinghua.edu.cn/student/grades",
        "https://cw.tsinghua.edu.cn/payment",
        "https://mail.tsinghua.edu.cn/inbox",
        "https://ecard.tsinghua.edu.cn/",
        "https://www.taobao.com/",
    ):
        with pytest.raises(CampusAuthError) as exc_info:
            AcademicDomainGuard.assert_permitted(forbidden_url)
        assert exc_info.value.code == CampusAuthErrorCode.SECURITY_DOMAIN_BLOCKED

    # 3. 高校简称匹配与 7 大中外核心库 0 秒一步 CARSI SAML URL 公式验证
    thu = resolve_university("thu", allow_network_sync=False)
    assert thu.name_zh == "清华大学"
    assert thu.idp_entity_id == "https://idp.tsinghua.edu.cn/idp/shibboleth"

    for res_key, expected_host in (
        ("cnki", "fsso.cnki.net/Shibboleth.sso/Login"),
        ("wanfang", "shibboleth.wanfangdata.com.cn/Shibboleth.sso/Login"),
        ("nature", "sp.nature.com/saml/login"),
        ("springer", "sp.springer.com/saml/login"),
        ("ieee", "ieeexplore.ieee.org/servlet/wayf.jsp"),
        ("elsevier", "auth.elsevier.com/ShibAuth/institutionLogin"),
        ("wiley", "onlinelibrary.wiley.com/action/ssostart"),
    ):
        sso = build_carsi_sso_url(res_key, thu.idp_entity_id)
        assert expected_host in sso

    # 4. 验证 MCP Server 核心工具正常加载与调用
    from scholar_bridge.mcp_server import campus_auth_status, find_universities

    schools_json = json.loads(find_universities("清华", limit=3))
    assert schools_json["ok"] is True
    assert schools_json["schools"][0]["name_zh"] == "清华大学"

    status_json = json.loads(await campus_auth_status(profile="campus"))
    assert status_json["ok"] is True
    assert "academic_whitelist_enforced" in status_json["security_sandbox"]




