"""耿同学论文核查通用调度 CLI（`geng-audit`，全国 800+ 高校通用，内置 S/A1 精准狙击打分器）。

提供 7 个开箱即用子命令：
1. discover        : 按任意高校（或全网）在 OpenAlex 消歧目标学者拆分 Author ID 并预览代表作；
2. inventory       : 拉取目标学者核心署名论文清单 + 自动还原摘要嗅探公开数据/Excel/代码 + 期刊档次识别 + S/A1/A2/B 四级精准打分排序 + Zenodo/Figshare/GitHub 摸底；
3. fetch-doi       : 复用本机已登录的 campus-auth 会话/Cookie 穿透下载全校订阅外文 PDF 并转 Markdown（支持多 Chrome Profile 自动路由 + 单 Chrome 多标签页真并发）；
4. fetch-nature-sd : 自动抓取 Nature / Springer 公开 Source Data (.xlsx) 并即刻跑 Excel 取证审计；
5. screen          : 一键补齐目录下 PDF->Markdown，并执行自动化表间硬约束、跨篇图像哈希与 Excel 残留公式初筛；
6. dump-tables     : 一键将全目录论文所有 Table 与 Data Availability 浓缩至单文件；
7. render-pages    : 用 PyMuPDF 高清渲染指定 PDF 页码为 PNG，供公式字形、矢量图与图像人工视觉核查。
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Iterator

import httpx

from geng_tongxue.batch_forensic_screen import scan_cross_paper_images, scan_markdown_tables
from geng_tongxue.dump_scholar_tables import dump_dir
from geng_tongxue.excel_forensics import audit_xlsx
from geng_tongxue.fetch_campus_pdf import fetch_pdf_by_doi
from geng_tongxue.fetch_nature_sourcedata import fetch_and_audit_nature_sourcedata

CDP_LOCK_DIR = Path.home() / ".scholar-bridge"

# 精确匹配的旗舰综合顶刊（避免子串误匹配会议或普通刊）
TOP_VENUE_EXACT: set[str] = {
    "nature",
    "science",
    "cell",
    "the lancet",
    "jama",
    "bmj",
    "engineering",
    "measurement",
    "landslides",
    "geomorphology",
}

# 全学科均衡高影响力顶刊 / 权威一区期刊关键词白名单（覆盖综合顶刊、生命医学、CS/AI、物理化学、工程材料、地球环境及中文核心顶刊）
TOP_VENUE_KEYWORDS: tuple[str, ...] = (
    "nature ",
    "science advances",
    "science translational medicine",
    "new england journal of medicine",
    "science of the total environment",
    "pnas",
    "proceedings of the national academy",
    "physical review letters",
    "journal of the american chemical society",
    "angewandte chemie",
    "advanced materials",
    "journal of machine learning research",
    "neural information processing systems",
    "international conference on machine learning",
    "international conference on learning representations",
    "computer vision and pattern recognition",
    "ieee transactions",
    "acm transactions",
    "water resources research",
    "journal of hydrology",
    "journal of fluid mechanics",
    "geophysical research letters",
    "water research",
    "environmental science & technology",
    "environmental modelling & software",
    "automation in construction",
    "computer-aided civil and infrastructure engineering",
    "engineering structures",
    "engineering fracture mechanics",
    "construction and building materials",
    "cement and concrete composites",
    "cement and concrete research",
    "journal of building engineering",
    "structural health monitoring",
    "mechanical systems and signal processing",
    "computers & fluids",
    "computers and geotechnics",
    "computer methods in applied mechanics and engineering",
    "rock mechanics and rock engineering",
    "ocean engineering",
    "coastal engineering",
    "applied energy",
    "renewable energy",
    "journal of cleaner production",
    "earth-science reviews",
    "hydrology and earth system sciences",
    "advances in water resources",
    "journal of geophysical research",
    "journal of environmental management",
    "powder technology",
    "case studies in construction materials",
    "remote sensing of environment",
    "physics of fluids",
    "计算机学报",
    "软件学报",
    "自动化学报",
    "机械工程学报",
    "力学学报",
    "土木工程学报",
    "岩土工程学报",
    "水利学报",
    "水科学进展",
    "中国科学",
)

# S 级：公开原始数据 / Excel / 源码 / 官方附表信号（最高价值靶点）
OPEN_DATA_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"github\.com|gitlab\.com", "GitHub源码"),
    (r"zenodo\.org|figshare\.com|datadryad|data\.mendeley|osf\.io|hydroshare", "公开数据仓库"),
    (r"source data|supplementary (?:data|table|material|file|excel)|supporting information", "官方补充数据/附表"),
    (r"\b(?:xlsx|csv|excel|spreadsheet)\b", "Excel/CSV原表"),
    (r"(?:data|code|dataset|scripts?)\s+(?:are|is)\s+(?:publicly\s+)?available|open[- ]source\s+(?:code|data|dataset)", "声明开源数据/代码"),
)

# A 级：高危可复算数据表 / 模型 / 实验特征信号
HIGH_RISK_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:rmse|mae|mse|mape|r2|r\^2|nash[- ]sutcliffe|nse|kge)\b", "回归误差指标"),
    (r"\b(?:machine learning|deep learning|neural network|lstm|bilstm|transformer|patchtst|random forest|xgboost|svm|svr|elm|cnn|yolo|u-net|segmentation|object detection)\b", "ML/DL/CV模型"),
    (r"\b(?:precision|recall|f1[- ]?score|iou|miou|map|confusion matrix|accuracy|auroc)\b", "分类/检测指标"),
    (r"\b(?:orthogonal|l9|l16|l25|anova|box[- ]?behnken|plackett[- ]?burman|response surface|taguchi)\b", "正交/响应面/ANOVA"),
    (r"\b(?:mix proportion|water[- ]?(?:to[- ]?)?(?:cement|binder)|compressive strength|flexural strength|fracture|rheolog|viscosity|fluidity|xrf|sem|tem|microstructure|western blot)\b", "材料/实验/显微表征"),
    (r"\b(?:genetic algorithm|particle swarm|pso|grey wolf|gwo|inversion|back[- ]?analysis|optimization|multi[- ]?objective|pareto)\b", "优化反演算法"),
    (r"\b(?:ahp|fuzzy|dematel|topsis|vikor|entropy weight|evaluation matrix|risk assessment)\b", "综合评价矩阵"),
    (r"\b(?:regression|empirical formula|constitutive|damage model|leaching|seepage|permeability|porosity)\b", "公式/本构/拟合模型"),
)


def _cdp_lock_path(profile_name: str = "campus") -> Path:
    safe = "".join(c for c in profile_name if c.isalnum() or c in ("-", "_")) or "campus"
    return CDP_LOCK_DIR / f"cdp_fetch_{safe}.lock"


def _resolve_active_profile(out_pdf: Path, explicit_profile: str = "") -> str:
    """优先使用显式 --profile；否则探测输出目录（及父目录）的 .campus_profile，若该独立 Chrome 在线则自动路由。"""
    if explicit_profile.strip():
        return explicit_profile.strip()
    candidate = ""
    for folder in (out_pdf.parent, out_pdf.parent.parent):
        marker = folder / ".campus_profile"
        if marker.exists():
            txt = marker.read_text(encoding="utf-8", errors="ignore").strip()
            if txt:
                candidate = txt
                break
    if not candidate or candidate == "campus":
        return "campus"
    try:
        from campus_auth.broker import CampusAuthBroker, is_cdp_port_alive

        broker = CampusAuthBroker(profile_name=candidate)
        st = broker.load_state()
        if st.logged_in and asyncio.run(is_cdp_port_alive(st.cdp_port)):
            return candidate
    except Exception:
        pass
    return "campus"


@contextmanager
def acquire_cdp_lock(
    profile_name: str = "campus",
    timeout_sec: float = 180.0,
    stale_sec: float = 300.0,
) -> Iterator[None]:
    """按 Profile 隔离的跨进程文件锁。"""
    lock_path = _cdp_lock_path(profile_name)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + timeout_sec
    fd: int | None = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.write(fd, f"pid={os.getpid()} profile={profile_name} ts={time.time():.1f}\n".encode("utf-8"))
            break
        except FileExistsError:
            try:
                mtime = lock_path.stat().st_mtime
                if time.time() - mtime > stale_sec:
                    lock_path.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.time() > deadline:
                raise TimeoutError(f"等待共享浏览器会话锁超时 ({timeout_sec}s)：{lock_path}")
            time.sleep(1.5)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        lock_path.unlink(missing_ok=True)


def _reconstruct_abstract(inv_idx: dict[str, list[int]] | None) -> str:
    """将 OpenAlex 的 abstract_inverted_index 还原为可读摘要纯文本。"""
    if not inv_idx or not isinstance(inv_idx, dict):
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        for pos in positions:
            pairs.append((pos, word))
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs)


def _fetch_source_metrics(client: httpx.Client, source_ids: set[str]) -> dict[str, tuple[float, int]]:
    """批量从 OpenAlex 拉取期刊 2yr_mean_citedness（近似影响因子 IF）与 h_index。"""
    metrics: dict[str, tuple[float, int]] = {}
    ids = [sid for sid in sorted(source_ids) if sid]
    for i in range(0, len(ids), 40):
        chunk = ids[i : i + 40]
        try:
            r = client.get(
                "https://api.openalex.org/sources",
                params={"filter": f"ids.openalex:{'|'.join(chunk)}", "per-page": 50},
            )
            if r.status_code != 200:
                continue
            for s in r.json().get("results", []):
                sid = (s.get("id") or "").split("/")[-1]
                st = s.get("summary_stats") or {}
                if_est = float(st.get("2yr_mean_citedness") or 0.0)
                h_idx = int(st.get("h_index") or 0)
                metrics[sid] = (round(if_est, 2), h_idx)
        except Exception:
            continue
    return metrics


def score_paper_triage(
    title: str,
    abstract: str,
    venue: str,
    work_type: str,
    pos: int,
    is_corr: bool,
    year: int,
    cited: int,
    if_est: float,
    h_idx: int,
) -> dict[str, Any]:
    """四层精准选文打分器：S级(有原始数据/代码) > A1级(一作+好刊+高危表) > A2级(通讯/高引好刊) > B级(黑盒/低收益)。"""
    blob = f"{title}\n{abstract}"
    v_low = (venue or "").lower()
    t_low = (title or "").lower()

    open_hits = [label for pat, label in OPEN_DATA_PATTERNS if re.search(pat, blob, re.IGNORECASE)]
    risk_hits = [label for pat, label in HIGH_RISK_PATTERNS if re.search(pat, blob, re.IGNORECASE)]

    is_review = (work_type == "review") or bool(
        re.search(r"\b(?:review|survey|bibliometric|editorial|corrigendum|erratum)\b", t_low)
    )
    is_conf = (
        (work_type == "proceedings-article")
        or ("conference" in v_low)
        or ("proceedings" in v_low and "national academy" not in v_low)
    )
    is_top_venue = (not is_conf) and (
        (v_low in TOP_VENUE_EXACT)
        or any(kw in v_low for kw in TOP_VENUE_KEYWORDS)
        or if_est >= 5.0
        or h_idx >= 150
    )
    is_good_venue = (not is_conf) and (is_top_venue or if_est >= 3.0 or h_idx >= 80)

    if is_top_venue:
        venue_tier = "顶刊/一区核心"
    elif is_good_venue:
        venue_tier = "核心好刊"
    elif venue:
        venue_tier = "普通/会议"
    else:
        venue_tier = "未知来源"

    score = 0
    if open_hits:
        score += 100 + 10 * min(len(open_hits), 3)
    if pos == 1:
        score += 50
    elif is_corr:
        score += 28
    elif pos == 2:
        score += 12

    if is_top_venue:
        score += 35
    elif is_good_venue:
        score += 18

    score += min(len(risk_hits) * 14, 42)
    if year >= 2020:
        score += 10
    elif year >= 2017:
        score += 5
    if cited >= 50:
        score += 12
    elif cited >= 15:
        score += 6

    if is_review:
        score -= 70
    if work_type in ("paratext", "erratum", "letter", "editorial"):
        score -= 90

    if open_hits and not is_review:
        tier = "S级-有原数据/代码"
    elif (not is_review) and pos == 1 and is_good_venue and (risk_hits or cited >= 10 or year >= 2020):
        tier = "A1级-一作好刊主攻"
    elif (not is_review) and (pos == 1 or is_corr) and is_good_venue and risk_hits:
        tier = "A2级-通讯好刊高危"
    elif is_review:
        tier = "B级-综述/非实证(跳过)"
    else:
        tier = "B级-常规/无明显原数据信号"

    return {
        "priority_tier": tier,
        "priority_score": score,
        "venue_tier": venue_tier,
        "if_est": if_est,
        "has_open_data_signal": bool(open_hits),
        "open_data_signals": "; ".join(open_hits),
        "high_risk_signals": "; ".join(risk_hits),
        "is_review_or_meta": is_review,
    }


def resolve_institution_id(client: httpx.Client, inst_query: str) -> tuple[str, str]:
    """将英文校名或 OpenAlex Institution ID 解析为标准 (inst_id, display_name)。"""
    raw = (inst_query or "").strip()
    if not raw:
        return "", ""
    if raw.upper().startswith("I") and raw[1:].isdigit():
        return raw.upper(), raw

    resp = client.get(
        "https://api.openalex.org/institutions",
        params={"search": raw, "per-page": 5},
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])
    if not results:
        raise RuntimeError(f"未能在 OpenAlex 匹配到机构：{raw}，请改用标准英文校名或直接传 OpenAlex ID。")
    top = results[0]
    inst_id = (top.get("id") or "").split("/")[-1]
    inst_name = top.get("display_name") or raw
    return inst_id, inst_name


def check_open_repos(client: httpx.Client, query_en: str) -> dict[str, list[dict[str, Any]]]:
    """排查目标学者在 Zenodo / Figshare / GitHub 的公开数据与源码仓库。"""
    out: dict[str, list[dict[str, Any]]] = {"zenodo": [], "figshare": [], "github": []}
    if not query_en.strip():
        return out
    try:
        r = client.get("https://zenodo.org/api/records", params={"q": f'"{query_en}"', "size": 15})
        if r.status_code == 200:
            for h in r.json().get("hits", {}).get("hits", []):
                creators = [c.get("name", "") for c in (h.get("metadata") or {}).get("creators", [])]
                out["zenodo"].append(
                    {"id": h.get("id"), "title": (h.get("metadata") or {}).get("title"), "creators": creators[:5]}
                )
    except Exception:
        pass
    try:
        r = client.post(
            "https://api.figshare.com/v2/articles/search",
            json={"search_for": f'"{query_en}"', "page_size": 15},
        )
        if r.status_code == 200:
            for h in r.json():
                out["figshare"].append(
                    {"id": h.get("id"), "title": h.get("title"), "url": h.get("url_public_html")}
                )
    except Exception:
        pass
    try:
        r = client.get(
            "https://api.github.com/search/repositories",
            params={"q": f'"{query_en}"', "per_page": 10},
        )
        if r.status_code == 200:
            for h in r.json().get("items", []):
                out["github"].append({"name": h.get("full_name"), "desc": h.get("description")})
    except Exception:
        pass
    return out


def cmd_discover(args: argparse.Namespace) -> None:
    """按任意高校或全网检索目标学者的 OpenAlex 拆分 Author ID 与 Top-3 代表作。"""
    with httpx.Client(timeout=30.0) as client:
        inst_id, inst_name = resolve_institution_id(client, args.inst)
        params: dict[str, Any] = {"search": args.query, "per-page": args.limit}
        if inst_id:
            params["filter"] = f"affiliations.institution.id:{inst_id}"

        resp = client.get("https://api.openalex.org/authors", params=params)
        resp.raise_for_status()
        results = resp.json().get("results", [])

        scope = f"{inst_name} ({inst_id})" if inst_id else "全球机构"
        print(f"\n=== OpenAlex 学者消歧: {args.query} | 范围={scope} | 命中 {len(results)} 条 ===")
        for a in results:
            aid = (a.get("id") or "").split("/")[-1]
            topics = [t.get("display_name", "") for t in (a.get("topics") or [])[:3]]
            affs = [
                (af.get("institution") or {}).get("display_name", "")
                for af in (a.get("affiliations") or [])[:3]
                if af.get("institution")
            ]
            print(
                f"  {aid} | {a.get('display_name')} | works={a.get('works_count')} | "
                f"cited={a.get('cited_by_count')} | orcid={a.get('orcid')}"
            )
            print(f"     topics={topics} | affs={affs}")
            wr = client.get(
                "https://api.openalex.org/works",
                params={"filter": f"authorships.author.id:{aid}", "sort": "cited_by_count:desc", "per-page": 3},
            ).json()
            for w in wr.get("results", []):
                co = [(au.get("author") or {}).get("display_name", "") for au in (w.get("authorships") or [])[:5]]
                print(
                    f"       * [{w.get('publication_year')}] (c={w.get('cited_by_count')}) "
                    f"{(w.get('title') or '')[:85]} | co={co}"
                )


def cmd_inventory(args: argparse.Namespace) -> None:
    """全量拉取任意高校学者论文，自动执行 S/A1/A2/B 精准分层打分排序。"""
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    author_ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    raw_queries = [x.strip() for x in args.raw_queries.split(",") if x.strip()]
    aliases = [x.strip().lower() for x in args.aliases.split(",") if x.strip()]
    if args.en_name and args.en_name.lower() not in aliases:
        aliases.append(args.en_name.lower())
    if args.name and args.name.lower() not in aliases:
        aliases.append(args.name.lower())
    dom_lows = [k.strip().lower() for k in args.domain_kw.split(",") if k.strip()]
    exc_lows = [k.strip().lower() for k in args.exclude_kw.split(",") if k.strip()]

    with httpx.Client(timeout=30.0) as client:
        inst_id, inst_name = resolve_institution_id(client, args.inst)
        inst_kw = (args.inst_kw or inst_name or "").strip().lower()

        filter_list = [f"authorships.author.id:{aid}" for aid in author_ids]
        for rq in raw_queries:
            if inst_id:
                filter_list.append(f"institutions.id:{inst_id},raw_author_name.search:{rq}")
            else:
                filter_list.append(f"raw_author_name.search:{rq}")

        if not filter_list:
            raise RuntimeError("请至少提供 --ids 或 --raw-queries 之一。")

        def is_target(name: str, raw_name: str, aid: str) -> bool:
            if aid and aid in author_ids:
                return True
            low_n = name.lower().strip()
            low_r = raw_name.lower().strip()
            return any(al == low_n or al == low_r or al in low_r for al in aliases)

        seen: set[str] = set()
        all_works = 0
        raw_items: list[dict[str, Any]] = []
        source_ids: set[str] = set()

        for flt in filter_list:
            page = 1
            while True:
                resp = client.get(
                    "https://api.openalex.org/works",
                    params={"filter": flt, "per-page": 100, "page": page},
                )
                resp.raise_for_status()
                results = resp.json().get("results", [])
                if not results:
                    break
                for w in results:
                    wid = (w.get("id") or "").split("/")[-1]
                    if not wid or wid in seen:
                        continue
                    seen.add(wid)
                    all_works += 1

                    authorships = w.get("authorships") or []
                    pos = None
                    is_corr = False
                    t_inst = ""
                    inst_matched = not bool(inst_id or inst_kw)
                    coauthors = []
                    for idx, au in enumerate(authorships, start=1):
                        aobj = au.get("author") or {}
                        aname = aobj.get("display_name") or ""
                        rname = au.get("raw_author_name") or ""
                        aaid = (aobj.get("id") or "").split("/")[-1]
                        insts_raw = au.get("institutions") or []
                        insts = [i.get("display_name") or "" for i in insts_raw]
                        inst_ids = [(i.get("id") or "").split("/")[-1] for i in insts_raw]
                        coauthors.append(aname or rname)
                        if (inst_id and inst_id in inst_ids) or (inst_kw and any(inst_kw in s.lower() for s in insts)):
                            inst_matched = True
                        if is_target(aname, rname, aaid) and pos is None:
                            pos = idx
                            is_corr = bool(au.get("is_corresponding"))
                            t_inst = "; ".join(insts)

                    if pos is None or not inst_matched:
                        continue
                    title = (w.get("title") or "").replace("\n", " ").strip()
                    low_title = title.lower()
                    if exc_lows and any(ek in low_title for ek in exc_lows):
                        continue
                    if dom_lows and not any(kw in low_title for kw in dom_lows):
                        continue

                    keep = (pos == 1) if args.first_only else (args.all_positions or pos in (1, 2) or is_corr)
                    if not keep:
                        continue

                    pl = w.get("primary_location") or {}
                    src = pl.get("source") or {}
                    sid = (src.get("id") or "").split("/")[-1]
                    if sid:
                        source_ids.add(sid)
                    oa = w.get("open_access") or {}
                    role_tags = []
                    if pos == 1:
                        role_tags.append("一作")
                    elif pos == 2:
                        role_tags.append("二作")
                    else:
                        role_tags.append(f"第{pos}作")
                    if is_corr:
                        role_tags.append("通讯")

                    raw_items.append(
                        {
                            "openalex_id": wid,
                            "source_id": sid,
                            "work_type": w.get("type") or "article",
                            "year": w.get("publication_year") or 0,
                            "role": "+".join(role_tags),
                            "position": pos,
                            "is_corresponding": is_corr,
                            "total_authors": len(authorships),
                            "venue": src.get("display_name") or "",
                            "publisher": src.get("host_organization_name") or "",
                            "is_oa": bool(oa.get("is_oa")),
                            "oa_status": oa.get("oa_status") or "",
                            "oa_url": oa.get("oa_url") or "",
                            "cited_by_count": w.get("cited_by_count") or 0,
                            "doi": w.get("doi") or "",
                            "institutions": t_inst,
                            "coauthors": "; ".join(coauthors[:6]),
                            "title": title,
                            "_abstract": _reconstruct_abstract(w.get("abstract_inverted_index")),
                        }
                    )
                if len(results) < 100:
                    break
                page += 1

        src_metrics = _fetch_source_metrics(client, source_ids)
        rows: list[dict[str, Any]] = []
        for it in raw_items:
            if_est, h_idx = src_metrics.get(it["source_id"], (0.0, 0))
            triage = score_paper_triage(
                title=it["title"],
                abstract=it.pop("_abstract"),
                venue=it["venue"],
                work_type=it["work_type"],
                pos=it["position"],
                is_corr=it["is_corresponding"],
                year=it["year"],
                cited=it["cited_by_count"],
                if_est=if_est,
                h_idx=h_idx,
            )
            it.update(triage)
            rows.append(it)

        rows.sort(key=lambda r: (-r["priority_score"], r["position"] != 1, -r["year"], -r["cited_by_count"]))

        csv_path = out_dir / "bibliography_filtered.csv"
        if rows:
            with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)

        repos = check_open_repos(client, args.en_name or args.name)
        (out_dir / "open_repos_check.json").write_text(json.dumps(repos, ensure_ascii=False, indent=2), encoding="utf-8")

        s_cnt = sum(1 for r in rows if r["priority_tier"].startswith("S级"))
        a1_cnt = sum(1 for r in rows if r["priority_tier"].startswith("A1级"))
        a2_cnt = sum(1 for r in rows if r["priority_tier"].startswith("A2级"))
        first_cnt = sum(1 for r in rows if r["position"] == 1)

        md_lines = [
            f"# {args.name or args.en_name}（{inst_name or '不限机构'}）核心署名分层核查清单",
            "",
            f"- 绑定 OpenAlex Author IDs：`{', '.join(author_ids) or 'raw_author_name 检索'}`",
            f"- 扫描总文献：**{all_works}** 篇 → 核心署名命中：**{len(rows)}** 篇（**一作 {first_cnt} 篇**；OA {sum(1 for r in rows if r['is_oa'])} / 订阅 {sum(1 for r in rows if not r['is_oa'])}）",
            f"- **分层排序**：**S级（有原始数据/Excel/代码信号）= {s_cnt} 篇** ｜ **A1级（一作+好期刊主攻）= {a1_cnt} 篇** ｜ **A2级（通讯+好期刊高危）= {a2_cnt} 篇**",
            f"- 公开仓库摸底：Zenodo={len(repos['zenodo'])} / Figshare={len(repos['figshare'])} / GitHub={len(repos['github'])}",
            "",
            "| # | 分级 (分) | 年份 | 身份 | 期刊档次 (IF≈) | 期刊 | 命中信号（原始数据 / 可复算特征） | 标题 | DOI |",
            "|---|---|---:|---|---|---|---|---|---|",
        ]
        for i, r in enumerate(rows, start=1):
            link = r["doi"] or f"https://openalex.org/{r['openalex_id']}"
            sigs = " | ".join(x for x in (r["open_data_signals"], r["high_risk_signals"]) if x) or "-"
            md_lines.append(
                f"| {i} | **{r['priority_tier']}** ({r['priority_score']}) | {r['year']} | {r['role']} ({r['position']}/{r['total_authors']}) | "
                f"{r['venue_tier']} ({r['if_est']}) | {r['venue']} | {sigs} | {r['title']} | {link} |"
            )
        (out_dir / "bibliography_filtered.md").write_text("\n".join(md_lines), encoding="utf-8")
        print(
            f"OK_INVENTORY | out={out_dir} | scanned={all_works} | selected={len(rows)} (一作={first_cnt}) | "
            f"S级原数据={s_cnt} | A1级一作好刊={a1_cnt} | A2级通讯好刊={a2_cnt} | "
            f"repos=Z:{len(repos['zenodo'])}/F:{len(repos['figshare'])}/G:{len(repos['github'])}"
        )


def cmd_fetch_doi(args: argparse.Namespace) -> None:
    """复用已登录校园通行证穿透下载订阅外文 PDF 并自动转为 Markdown（支持多标签页真并发 + 多 Profile 路由）。"""
    out_pdf = Path(args.out_pdf).expanduser().resolve()
    profile_name = _resolve_active_profile(out_pdf, args.profile)
    asyncio.run(fetch_pdf_by_doi(args.doi, out_pdf, args.resource_hint, profile_name=profile_name))


def cmd_fetch_nature_sd(args: argparse.Namespace) -> None:
    """抓取 Nature/Springer 公开 Source Data (.xlsx) 并即刻运行 Excel 取证审计。"""
    fetch_and_audit_nature_sourcedata(args.doi, Path(args.out).expanduser().resolve())


def cmd_screen(args: argparse.Namespace) -> None:
    """一键补齐缺失 PDF->MD 转换，并执行全目录表格 L1 初筛、图像查重与 Excel 取证核查。"""
    import pymupdf4llm

    target_dir = Path(args.target_dir).expanduser().resolve()
    if not target_dir.exists():
        raise FileNotFoundError(f"目标目录不存在：{target_dir}")

    pdfs = sorted(target_dir.glob("*.pdf"))
    converted = 0
    for pdf in pdfs:
        md_path = pdf.with_suffix(".md")
        if not md_path.exists() or args.reconvert:
            try:
                md_text = pymupdf4llm.to_markdown(str(pdf))
                md_path.write_text(md_text, encoding="utf-8")
                converted += 1
            except Exception as exc:
                print(f"[WARN] PDF 转 Markdown 失败: {pdf.name} -> {exc}")
    print(f"[STEP 1/3] PDF 扫描={len(pdfs)} 篇，新转 Markdown={converted} 篇")

    mds = sorted(
        p
        for p in target_dir.glob("*.md")
        if not p.name.startswith(("codex_", "redteam_", "bibliography", "FINAL_", "HANDOFF"))
        and not p.name.endswith("_AUDIT_REPORT.md")
    )
    md_results = [scan_markdown_tables(m) for m in mds]
    img_res = scan_cross_paper_images(pdfs)

    xlsx_files = sorted(target_dir.rglob("*.xlsx"))
    xlsx_reports: list[dict[str, Any]] = []
    for xf in xlsx_files:
        try:
            xlsx_reports.append(audit_xlsx(xf))
        except Exception as exc:
            xlsx_reports.append({"file": str(xf.name), "error": str(exc)})

    report = {
        "target_dir": str(target_dir.name),
        "scanned_pdfs": len(pdfs),
        "scanned_mds": len(mds),
        "scanned_xlsx": len(xlsx_files),
        "paper_table_screens": md_results,
        "cross_paper_image_matches": img_res["cross_paper"],
        "within_paper_image_matches": img_res["within_paper"],
        "excel_forensics": xlsx_reports,
    }
    out_json = target_dir / "batch_forensic_screen_report.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    flagged_mds = [r for r in md_results if r["table_l1_flags"]]
    print(
        f"[STEP 2/3] 表间与图像初筛完成 | MDs={len(mds)} | 表格标红篇数={len(flagged_mds)} | "
        f"跨篇相似图={len(img_res['cross_paper'])} | 同篇相似图={len(img_res['within_paper'])}"
    )
    for r in flagged_mds:
        print(f"  [FLAG x{len(r['table_l1_flags'])}] {r['file']}:")
        for fl in r["table_l1_flags"][:5]:
            print("    ", fl)
    print(f"[STEP 3/3] Excel 核查扫描={len(xlsx_files)} 份 | 汇总已写入: {out_json}")
    for xr in xlsx_reports:
        print("  [XLSX]", xr.get("file"), xr.get("summary") or xr.get("error"))


def cmd_dump_tables(args: argparse.Namespace) -> None:
    """一键汇总全目录论文表格与数据可用性声明。"""
    dump_dir(Path(args.target_dir).expanduser().resolve(), args.out_name)


def cmd_render_pages(args: argparse.Namespace) -> None:
    """使用 PyMuPDF 将指定 PDF 页码渲染为高清 PNG，供公式字形、图表与图像复用视觉核查。"""
    import pymupdf

    pdf_path = Path(args.pdf).expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 文件不存在：{pdf_path}")
    out_dir = Path(args.out).expanduser().resolve() if args.out else (pdf_path.parent / "verify_renders")
    out_dir.mkdir(parents=True, exist_ok=True)

    pages = [int(x.strip()) for x in args.pages.split(",") if x.strip()]
    doc = pymupdf.open(pdf_path)
    rendered = []
    try:
        for pno in pages:
            if 1 <= pno <= len(doc):
                pix = doc[pno - 1].get_pixmap(dpi=args.dpi)
                out_png = out_dir / f"{pdf_path.stem}_p{pno}.png"
                pix.save(str(out_png))
                rendered.append(str(out_png))
            else:
                print(f"[WARN] 页码 {pno} 超出总页数 {len(doc)}，已跳过。")
    finally:
        doc.close()
    print(f"OK_RENDERED={len(rendered)} dpi={args.dpi}")
    for r in rendered:
        print(" ", r)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="geng-audit",
        description="耿同学论文核查跨高校通用调度工具 v2.0（S/A1 精准分层 + 高校全库抓取 + 自动化取证初筛）",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_disc = sub.add_parser("discover", help="在 OpenAlex 消歧目标学者拆分 Author ID")
    p_disc.add_argument("query", help="学者英文姓名（如 'Jane Doe'）")
    p_disc.add_argument("--inst", default="", help="机构英文名或 OpenAlex ID（省略则搜全球）")
    p_disc.add_argument("--limit", type=int, default=20, help="最多返回候选 ID 数")
    p_disc.set_defaults(func=cmd_discover)

    p_inv = sub.add_parser("inventory", help="拉取学者核心署名清单并按 S/A1/A2/B 分层打分排序")
    p_inv.add_argument("--name", default="", help="学者中文名")
    p_inv.add_argument("--en-name", default="", help="学者英文名")
    p_inv.add_argument("--ids", default="", help="逗号分隔的 OpenAlex Author ID")
    p_inv.add_argument("--raw-queries", default="", help="逗号分隔的 raw_author_name 补充查询")
    p_inv.add_argument("--inst", default="", help="机构英文名或 OpenAlex ID（省略则不限机构）")
    p_inv.add_argument("--inst-kw", default="", help="机构名称匹配关键词（可选）")
    p_inv.add_argument("--aliases", default="", help="逗号分隔的姓名别名")
    p_inv.add_argument("--domain-kw", default="", help="逗号分隔的标题领域关键词过滤（可选）")
    p_inv.add_argument("--exclude-kw", default="", help="逗号分隔的排除关键词（可选）")
    p_inv.add_argument("--first-only", action="store_true", help="仅保留第一作者论文")
    p_inv.add_argument("--all-positions", action="store_true", help="保留全部位次（默认保留一作/二作/通讯）")
    p_inv.add_argument("--out", required=True, help="输出目录路径")
    p_inv.set_defaults(func=cmd_inventory)

    p_doi = sub.add_parser("fetch-doi", help="复用已登录校园通行证下载订阅 DOI PDF 并转 MD（支持多标签页并发与多 Profile 路由）")
    p_doi.add_argument("doi", help="目标论文 DOI")
    p_doi.add_argument("out_pdf", help="输出 PDF 路径")
    p_doi.add_argument("resource_hint", nargs="?", default="", help="可选出版社提示：elsevier/wiley/springer/ieee/nature")
    p_doi.add_argument("--profile", "-p", default="", help="可选专属 Chrome Profile（留空自动读取 .campus_profile）")
    p_doi.set_defaults(func=cmd_fetch_doi)

    p_nsd = sub.add_parser("fetch-nature-sd", help="自动抓取 Nature/Springer 公开 Source Data (.xlsx) 并执行 Excel 取证审计")
    p_nsd.add_argument("doi", help="目标 Nature/Springer DOI")
    p_nsd.add_argument("--out", required=True, help="输出目录路径")
    p_nsd.set_defaults(func=cmd_fetch_nature_sd)

    p_scr = sub.add_parser("screen", help="一键补齐 PDF->MD 并执行全目录表格/图像/Excel 自动化初筛")
    p_scr.add_argument("target_dir", help="存放待核查论文 PDF/MD/XLSX 的目录")
    p_scr.add_argument("--reconvert", action="store_true", help="强制重新转换已存在的 Markdown")
    p_scr.set_defaults(func=cmd_screen)

    p_dump = sub.add_parser("dump-tables", help="一键汇总全目录论文表格与数据可用性声明")
    p_dump.add_argument("target_dir", help="目标论文目录")
    p_dump.add_argument("--out-name", default="all_tables_dump.txt", help="输出文件名")
    p_dump.set_defaults(func=cmd_dump_tables)

    p_ren = sub.add_parser("render-pages", help="将指定 PDF 页码渲染为高清 PNG 供视觉核查")
    p_ren.add_argument("pdf", help="目标 PDF 路径")
    p_ren.add_argument("pages", help="逗号分隔的 1-indexed 页码（如 '7,12,17'）")
    p_ren.add_argument("--out", default="", help="输出目录（默认同级 verify_renders）")
    p_ren.add_argument("--dpi", type=int, default=180, help="渲染分辨率 DPI（默认 180）")
    p_ren.set_defaults(func=cmd_render_pages)

    return ap


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
