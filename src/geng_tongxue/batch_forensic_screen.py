"""全量自动化科研一致性初筛 + 跨论文图片查重引擎。

对指定目录下所有论文 PDF + Markdown 执行：
1. 表格/正文自动化 L1 硬约束筛查：
   - 按列/按行检测 RMSE < MAE（违反柯西-施瓦茨不等式）
   - 检测 MSE < MAE²（违反 Jensen 不等式）
   - 检测同表内逐位相同的重复模型指标行
   - 检测同子表内 R² 与误差指标的单调性冲突
   - 检测分类/分割指标 F1 > 2PR/(P+R) 调和平均上界、IoU > Accuracy / F1 / Recall
   - 检测 Min/Fastest > Mean、Mean > Max/Slowest 以及 Absolute error 负值
   - 自动提取 Data Availability 声明与公开代码/数据链接（GitHub/Zenodo/Figshare/Mendeley）
2. 跨论文与同论文内图片查重：
   - SHA-256 精确哈希 + 64-bit dHash 感知哈希（过滤 <180px 小图标、纯色底纹与出版社固定徽标）。
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import sys
from typing import Any

import pymupdf
from PIL import Image


def compute_dhash(img: Image.Image, hash_size: int = 8) -> int:
    """计算 64 位差异感知哈希（dHash），抗压缩、抗轻微缩放。"""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.get_flattened_data()) if hasattr(gray, "get_flattened_data") else list(gray.getdata())
    bits = 0
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return bits


def hamming_dist(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def parse_float(tok: str) -> float | None:
    s = tok.strip().replace("**", "").replace("*", "").replace("%", "").replace(",", "")
    s = s.replace("−", "-").replace("–", "-")
    try:
        return float(s)
    except ValueError:
        return None


def scan_markdown_tables(md_path: Path) -> dict[str, Any]:
    """扫描 Markdown 中的表格行，自动筛查回归/分类/统计硬约束疑点及数据可用性。"""
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()

    flags: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        if lines[i].strip().startswith("|") and i + 1 < len(lines) and "---" in lines[i + 1]:
            header_cells = [c.strip().lower() for c in lines[i].strip().strip("|").split("|")]
            j = i + 2
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                rows.append((j + 1, cells))
                j += 1

            # 检查按列排列的 RMSE / MSE / MAE / R2（跳过列数错位行）
            rmse_cols = [idx for idx, h in enumerate(header_cells) if "rmse" in h and "%" not in h and "s_rmse" not in h]
            mse_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\bmse\b", h) and "rmse" not in h and "%" not in h]
            mae_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\bmae\b", h) and "%" not in h and "s_mae" not in h]
            r2_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"r\s*(?:<sup>)?2|r²", h) and "%" not in h and "s_r" not in h]
            num_cols = len(header_cells)

            if rmse_cols and mae_cols:
                for ln, cells in rows:
                    if len(cells) != num_cols:
                        continue
                    for rc, mc in zip(rmse_cols, mae_cols):
                        rv, mv = parse_float(cells[rc]), parse_float(cells[mc])
                        if rv is not None and mv is not None and rv > 0 and mv > 0 and rv < mv - 1e-6:
                            flags.append(
                                {
                                    "type": "RMSE_LT_MAE_COL",
                                    "line": ln,
                                    "rmse": rv,
                                    "mae": mv,
                                    "row_preview": " | ".join(cells[:6]),
                                }
                            )

            if mse_cols and mae_cols:
                for ln, cells in rows:
                    if len(cells) != num_cols:
                        continue
                    for sc, mc in zip(mse_cols, mae_cols):
                        sv, mv = parse_float(cells[sc]), parse_float(cells[mc])
                        if sv is not None and mv is not None and sv > 0 and mv > 0 and sv < mv * mv - 1e-4:
                            flags.append(
                                {
                                    "type": "MSE_LT_MAE_SQ",
                                    "line": ln,
                                    "mse": sv,
                                    "mae": mv,
                                    "mae_sq": round(mv * mv, 4),
                                    "row_preview": " | ".join(cells[:6]),
                                }
                            )

            # 检测同表内完全相同的数值行（例如两个不同模型指标逐位复制粘贴）
            seen_num_sigs: dict[tuple[float, ...], tuple[int, str]] = {}
            for ln, cells in rows:
                nums = tuple(v for v in (parse_float(c) for c in cells[1:]) if v is not None)
                if len(nums) >= 3:
                    lbl = cells[0].strip() if cells else ""
                    if nums in seen_num_sigs and lbl and lbl != seen_num_sigs[nums][1]:
                        flags.append(
                            {
                                "type": "DUPLICATE_MODEL_ROW",
                                "line": ln,
                                "model_a": seen_num_sigs[nums][1],
                                "line_a": seen_num_sigs[nums][0],
                                "model_b": lbl,
                                "values": list(nums),
                            }
                        )
                    else:
                        seen_num_sigs[nums] = (ln, lbl)

            # 检测同一子表内 R^2 与 RMSE/MSE 单调性冲突（同测试集更高误差不可能对应更高 R^2）
            err_col = rmse_cols[0] if rmse_cols else (mse_cols[0] if mse_cols else None)
            if r2_cols and err_col is not None and len(r2_cols) == 1:
                rc_idx = r2_cols[0]
                block: list[tuple[int, str, float, float]] = []

                def _check_block(blk: list[tuple[int, str, float, float]]) -> None:
                    for a_i in range(len(blk)):
                        for b_i in range(a_i + 1, len(blk)):
                            lna, ma, r2a, ea = blk[a_i]
                            lnb, mb, r2b, eb = blk[b_i]
                            if (ea > eb + 1e-3 and r2a > r2b + 5e-4) or (eb > ea + 1e-3 and r2b > r2a + 5e-4):
                                flags.append(
                                    {
                                        "type": "R2_ERR_MONOTONICITY_CONFLICT",
                                        "line_a": lna,
                                        "model_a": ma,
                                        "r2_a": r2a,
                                        "err_a": ea,
                                        "line_b": lnb,
                                        "model_b": mb,
                                        "r2_b": r2b,
                                        "err_b": eb,
                                    }
                                )

                for ln, cells in rows:
                    if len(cells) != num_cols:
                        _check_block(block)
                        block = []
                        continue
                    r2v, ev = parse_float(cells[rc_idx]), parse_float(cells[err_col])
                    if r2v is None or ev is None or not (0.0 < r2v <= 1.0):
                        _check_block(block)
                        block = []
                        continue
                    block.append((ln, cells[0].strip(), r2v, ev))
                _check_block(block)

            # 检查按行排列的 RMSE / MAE（一行 RMSE，下一行 MAE）
            for r_idx in range(len(rows) - 1):
                ln1, c1 = rows[r_idx]
                ln2, c2 = rows[r_idx + 1]
                k1 = (c1[0] if c1 else "").lower()
                k2 = (c2[0] if c2 else "").lower()
                if "rmse" in k1 and "%" not in k1 and "mae" in k2 and "%" not in k2:
                    for col_i in range(1, min(len(c1), len(c2))):
                        rv, mv = parse_float(c1[col_i]), parse_float(c2[col_i])
                        if rv is not None and mv is not None and rv > 0 and mv > 0 and rv < mv - 1e-6:
                            flags.append(
                                {
                                    "type": "RMSE_LT_MAE_ROW",
                                    "line": ln1,
                                    "col_idx": col_i,
                                    "rmse": rv,
                                    "mae": mv,
                                }
                            )

            # 检查按列排列的 IOU / Accuracy / Precision / Recall / F1
            iou_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\b(m?iou)\b", h)]
            acc_cols = [idx for idx, h in enumerate(header_cells) if "accuracy" in h or re.search(r"\b(acc|mpa)\b", h)]
            prec_cols = [idx for idx, h in enumerate(header_cells) if "precision" in h or re.search(r"\bp\b", h)]
            rec_cols = [idx for idx, h in enumerate(header_cells) if "recall" in h or re.search(r"\br\b", h)]
            f1_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\bf1\b|f1[_ -]?score", h)]

            if iou_cols and acc_cols:
                for ln, cells in rows:
                    ic, ac = iou_cols[0], acc_cols[0]
                    if ic < len(cells) and ac < len(cells):
                        iv, av = parse_float(cells[ic]), parse_float(cells[ac])
                        if iv is not None and av is not None:
                            if (iv <= 1.0 and av <= 1.0) or (iv > 1.0 and av > 1.0):
                                if iv > av + 1e-4:
                                    flags.append(
                                        {
                                            "type": "IOU_GT_ACC",
                                            "line": ln,
                                            "iou": iv,
                                            "acc": av,
                                            "row_preview": " | ".join(cells[:6]),
                                        }
                                    )
            if prec_cols and rec_cols and f1_cols:
                for ln, cells in rows:
                    pc, rc, fc = prec_cols[0], rec_cols[0], f1_cols[0]
                    if max(pc, rc, fc) < len(cells):
                        pv, rv, fv = parse_float(cells[pc]), parse_float(cells[rc]), parse_float(cells[fc])
                        if pv is not None and rv is not None and fv is not None and pv > 0 and rv > 0:
                            scale = 100.0 if max(pv, rv, fv) > 1.5 else 1.0
                            p0, r0, f0 = pv / scale, rv / scale, fv / scale
                            if 0 < p0 <= 1 and 0 < r0 <= 1 and 0 < f0 <= 1:
                                harm = 2.0 * p0 * r0 / (p0 + r0)
                                if f0 > harm + 5e-4:
                                    flags.append(
                                        {
                                            "type": "F1_GT_HARMONIC_UPPER",
                                            "line": ln,
                                            "p": pv,
                                            "r": rv,
                                            "f1": fv,
                                            "harmonic_upper": round(harm * scale, 5),
                                            "row_preview": " | ".join(cells[:6]),
                                        }
                                    )
            if iou_cols and (f1_cols or rec_cols):
                for ln, cells in rows:
                    ic = iou_cols[0]
                    ref_c = f1_cols[0] if f1_cols else rec_cols[0]
                    if max(ic, ref_c) < len(cells):
                        iv, rv = parse_float(cells[ic]), parse_float(cells[ref_c])
                        if iv is not None and rv is not None:
                            if (iv <= 1.0 and rv <= 1.0) or (iv > 1.0 and rv > 1.0):
                                if iv > rv + 1e-4:
                                    flags.append(
                                        {
                                            "type": "IOU_GT_F1_OR_RECALL",
                                            "line": ln,
                                            "iou": iv,
                                            "ref_val": rv,
                                            "row_preview": " | ".join(cells[:6]),
                                        }
                                    )

            # 检查 Min/Fastest > Mean/Average 或 Mean > Max/Slowest
            min_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\b(min|minimum|fastest|best)\b", h) and "minute" not in h]
            mean_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\b(mean|average|avg)\b", h)]
            max_cols = [idx for idx, h in enumerate(header_cells) if re.search(r"\b(max|maximum|slowest|worst)\b", h)]
            if min_cols and mean_cols:
                for ln, cells in rows:
                    c1, c2 = min_cols[0], mean_cols[0]
                    if max(c1, c2) < len(cells) and len(cells) == num_cols:
                        v1, v2 = parse_float(cells[c1]), parse_float(cells[c2])
                        if v1 is not None and v2 is not None and "best" not in header_cells[c1] and v1 > v2 + 1e-4:
                            flags.append(
                                {
                                    "type": "MIN_GT_MEAN",
                                    "line": ln,
                                    "min_val": v1,
                                    "mean_val": v2,
                                    "row_preview": " | ".join(cells[:6]),
                                }
                            )
            if mean_cols and max_cols:
                for ln, cells in rows:
                    c1, c2 = mean_cols[0], max_cols[0]
                    if max(c1, c2) < len(cells) and len(cells) == num_cols:
                        v1, v2 = parse_float(cells[c1]), parse_float(cells[c2])
                        if v1 is not None and v2 is not None and "worst" not in header_cells[c2] and v1 > v2 + 1e-4:
                            flags.append(
                                {
                                    "type": "MEAN_GT_MAX",
                                    "line": ln,
                                    "mean_val": v1,
                                    "max_val": v2,
                                    "row_preview": " | ".join(cells[:6]),
                                }
                            )

            # 检查 Absolute error 列出现负值
            abs_err_cols = [idx for idx, h in enumerate(header_cells) if "absolute error" in h or "abs error" in h]
            if abs_err_cols:
                for ln, cells in rows:
                    ac = abs_err_cols[0]
                    if ac < len(cells) and len(cells) == num_cols:
                        av = parse_float(cells[ac])
                        if av is not None and av < -1e-9:
                            flags.append(
                                {
                                    "type": "NEGATIVE_ABSOLUTE_ERROR",
                                    "line": ln,
                                    "val": av,
                                    "row_preview": " | ".join(cells[:6]),
                                }
                            )
            i = j
        else:
            i += 1

    # 数据/代码链接检查
    low = text.lower()
    repos = sorted(set(re.findall(r"https?://(?:github\.com|zenodo\.org|figshare\.com|data\.mendeley\.com)/[^\s\)\]>\"']+", text, re.IGNORECASE)))
    da_match = re.search(r"(data availability[^\n]{0,40}\n+[^\n]{0,260})", text, re.IGNORECASE)
    da_snippet = da_match.group(1).replace("\n", " ").strip()[:240] if da_match else ""

    return {
        "file": md_path.name,
        "lines": len(lines),
        "table_l1_flags": flags,
        "repos": repos[:10],
        "data_availability": da_snippet,
        "mentions_lecture_or_corrigendum": ("in this lecture" in low) or ("corrigendum" in low),
    }


def scan_cross_paper_images(pdf_paths: list[Path]) -> dict[str, list[dict[str, Any]]]:
    """跨论文与同论文内图片 SHA-256 与感知哈希查重（过滤小尺寸图标与出版社固定徽标）。"""
    records: list[dict[str, Any]] = []
    for pdf in pdf_paths:
        try:
            doc = pymupdf.open(pdf)
        except Exception:
            continue
        seen_xrefs: set[int] = set()
        try:
            for pno in range(len(doc)):
                for img_info in doc[pno].get_images(full=True):
                    xref = img_info[0]
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)
                    try:
                        base = doc.extract_image(xref)
                        w, h = base.get("width", 0), base.get("height", 0)
                        raw = base.get("image", b"")
                        # 过滤小图标及常见出版商固定尺寸徽标
                        if w < 180 or h < 180 or len(raw) < 8000:
                            continue
                        if (w, h) in {(248, 271), (355, 234), (500, 175), (236, 298)} and pno in (0, len(doc) - 1):
                            continue
                        pil = Image.open(io.BytesIO(raw))
                        small_img = pil.convert("L").resize((16, 16))
                        small = list(small_img.get_flattened_data()) if hasattr(small_img, "get_flattened_data") else list(small_img.getdata())
                        mean_v = sum(small) / len(small)
                        var_v = sum((x - mean_v) ** 2 for x in small) / len(small)
                        if var_v < 80:
                            continue
                        records.append(
                            {
                                "pdf": pdf.name,
                                "page": pno + 1,
                                "w": w,
                                "h": h,
                                "sha256": hashlib.sha256(raw).hexdigest()[:16],
                                "dhash": compute_dhash(pil),
                            }
                        )
                    except Exception:
                        continue
        finally:
            doc.close()

    matches: list[dict[str, Any]] = []
    within_matches: list[dict[str, Any]] = []
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            a, b = records[i], records[j]
            exact = a["sha256"] == b["sha256"]
            dist = 0 if exact else hamming_dist(a["dhash"], b["dhash"])
            if a["pdf"] == b["pdf"]:
                if (exact or dist <= 4) and not (a["page"] == 1 and b["page"] == 1):
                    within_matches.append(
                        {
                            "exact_sha256": exact,
                            "dhash_dist": dist,
                            "pdf": a["pdf"],
                            "page_a": a["page"],
                            "size_a": f"{a['w']}x{a['h']}",
                            "page_b": b["page"],
                            "size_b": f"{b['w']}x{b['h']}",
                        }
                    )
                continue
            if (exact or dist <= 8) and not (a["page"] == 1 and b["page"] == 1):
                matches.append(
                    {
                        "exact_sha256": exact,
                        "dhash_dist": dist,
                        "pdf_a": a["pdf"],
                        "page_a": a["page"],
                        "size_a": f"{a['w']}x{a['h']}",
                        "pdf_b": b["pdf"],
                        "page_b": b["page"],
                        "size_b": f"{b['w']}x{b['h']}",
                    }
                )
    return {"cross_paper": matches, "within_paper": within_matches}


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: python -m geng_tongxue.batch_forensic_screen <TARGET_DIR>")
        raise SystemExit(1)
    target_dir = Path(sys.argv[1]).expanduser().resolve()
    pdfs = sorted(target_dir.glob("*.pdf"))
    mds = sorted(
        p for p in target_dir.glob("*.md")
        if not p.name.startswith(("codex_", "redteam_", "bibliography", "FINAL_", "HANDOFF", "prompt_"))
        and not p.name.endswith("_AUDIT_REPORT.md")
    )
    md_results = [scan_markdown_tables(m) for m in mds]
    img_res = scan_cross_paper_images(pdfs)
    img_matches = img_res["cross_paper"]
    within_matches = img_res["within_paper"]

    report = {
        "target_dir": str(target_dir.name),
        "scanned_pdfs": len(pdfs),
        "scanned_mds": len(mds),
        "paper_table_screens": md_results,
        "cross_paper_image_matches": img_matches,
        "within_paper_image_matches": within_matches,
    }
    out = target_dir / "batch_forensic_screen_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"SCANNED_PDFS={len(pdfs)} | SCANNED_MDS={len(mds)} | CROSS_IMG={len(img_matches)} | WITHIN_IMG={len(within_matches)}")
    for r in md_results:
        if r["table_l1_flags"]:
            print(f"  [FLAG x{len(r['table_l1_flags'])}] {r['file']}:")
            for fl in r["table_l1_flags"][:6]:
                print("    ", fl)


if __name__ == "__main__":
    main()
