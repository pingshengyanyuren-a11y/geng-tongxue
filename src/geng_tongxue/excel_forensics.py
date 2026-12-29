"""Excel (.xlsx) 与源数据表科研一致性自动化取证模块。

检测项：
1. 残留计算公式检测（=A2+0.2 平移加减、=A2*1.15 比例缩放、RAND/RANDBETWEEN 等）；
2. 跨列恒定偏移 / 精确线性相关检测（即使已“粘贴为数值”，仍可通过列差标准差与皮尔逊系数检出）；
3. 末位有效数字均匀性卡方检验（自动跳过唯一值 <8 的离散参数/设计网格列以防误报）。
"""

from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

import numpy as np
import openpyxl
from scipy import stats

# 常见可疑平移/缩放/随机公式正则
RE_SHIFT_FORMULA = re.compile(r"^=\s*[A-Z]{1,3}\d+\s*[+-]\s*\d+(\.\d+)?\s*$", re.IGNORECASE)
RE_SCALE_FORMULA = re.compile(r"^=\s*[A-Z]{1,3}\d+\s*[*/]\s*\d+(\.\d+)?(\s*[+-]\s*\d+(\.\d+)?)?\s*$", re.IGNORECASE)
RE_RAND_FORMULA = re.compile(r"\b(RAND|RANDBETWEEN)\s*\(", re.IGNORECASE)


def check_last_digit_uniformity(values: list[float], min_n: int = 30, min_unique: int = 8) -> dict[str, Any]:
    """对一组连续数值的末位数字进行 0-9 均匀分布卡方检验（自动跳过离散设计因子列以防误报）。"""
    finite_vals = [v for v in values if math.isfinite(v)]
    if len(set(finite_vals)) < min_unique:
        return {"tested": False, "n": len(finite_vals), "reason": f"唯一值过少 (<{min_unique}，疑似离散参数/设计网格)"}
    digits = []
    for v in finite_vals:
        s = str(v)
        if "e" in s.lower():
            continue
        dchars = [c for c in s if c.isdigit()]
        if dchars:
            digits.append(int(dchars[-1]))
    if len(digits) < min_n:
        return {"tested": False, "n": len(digits), "reason": f"样本量不足 (<{min_n})"}
    counts = Counter(digits)
    obs = np.array([counts.get(d, 0) for d in range(10)], dtype=float)
    exp = np.full(10, len(digits) / 10.0)
    chi2, p_val = stats.chisquare(obs, f_exp=exp)
    return {
        "tested": True,
        "n": len(digits),
        "counts": {str(d): int(counts.get(d, 0)) for d in range(10)},
        "chi2": round(float(chi2), 4),
        "p_value": round(float(p_val), 6),
        "flag_suspicious": bool(p_val < 0.005),
    }


def check_column_shift_or_scale(col_a: np.ndarray, col_b: np.ndarray, min_n: int = 10) -> dict[str, Any] | None:
    """检测两列纯数值之间是否存在恒定平移 (B = A + c) 或严格线性变换 (B = k*A + c)。"""
    mask = np.isfinite(col_a) & np.isfinite(col_b)
    a = col_a[mask]
    b = col_b[mask]
    if len(a) < min_n or np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return None
    diff = b - a
    if np.std(diff) < 1e-9:
        return {
            "type": "constant_shift",
            "shift": round(float(np.mean(diff)), 8),
            "n": int(len(a)),
        }
    corr = float(np.corrcoef(a, b)[0, 1])
    if abs(corr) > 0.999999:
        slope, intercept = np.polyfit(a, b, 1)
        resid_max = float(np.max(np.abs(b - (slope * a + intercept))))
        if resid_max < 1e-6:
            return {
                "type": "exact_linear_transform",
                "slope": round(float(slope), 8),
                "intercept": round(float(intercept), 8),
                "max_residual": resid_max,
                "n": int(len(a)),
            }
    return None


def audit_xlsx(path: str | Path) -> dict[str, Any]:
    """全面扫描单个 .xlsx 工作簿，返回结构化取证报告。"""
    p = Path(path)
    wb_formula = openpyxl.load_workbook(p, data_only=False)
    wb_val = openpyxl.load_workbook(p, data_only=True)

    report: dict[str, Any] = {
        "file": str(p.name),
        "sheets": [],
        "summary": {
            "total_formulas": 0,
            "suspicious_shift_formulas": 0,
            "suspicious_scale_formulas": 0,
            "suspicious_rand_formulas": 0,
            "exact_linear_or_shift_pairs": 0,
            "suspicious_last_digit_cols": 0,
        },
    }

    try:
        for sheet_name in wb_formula.sheetnames:
            ws_f = wb_formula[sheet_name]
            ws_v = wb_val[sheet_name]

            formulas: list[dict[str, Any]] = []
            numeric_cols: dict[int, list[tuple[int, float]]] = {}

            for row in ws_f.iter_rows():
                for cell in row:
                    val_f = cell.value
                    val_v = ws_v[cell.coordinate].value
                    if isinstance(val_f, str) and val_f.startswith("="):
                        cat = "general_formula"
                        if RE_RAND_FORMULA.search(val_f):
                            cat = "rand_formula"
                            report["summary"]["suspicious_rand_formulas"] += 1
                        elif RE_SHIFT_FORMULA.match(val_f):
                            cat = "constant_shift_formula"
                            report["summary"]["suspicious_shift_formulas"] += 1
                        elif RE_SCALE_FORMULA.match(val_f):
                            cat = "linear_scale_formula"
                            report["summary"]["suspicious_scale_formulas"] += 1
                        report["summary"]["total_formulas"] += 1
                        formulas.append(
                            {
                                "cell": cell.coordinate,
                                "formula": val_f,
                                "cached_value": val_v,
                                "category": cat,
                            }
                        )

                    if isinstance(val_v, (int, float)) and not isinstance(val_v, bool):
                        numeric_cols.setdefault(cell.column, []).append((cell.row, float(val_v)))

            # 检测纯数值列之间的精确平移或线性缩放
            col_ids = sorted(numeric_cols.keys())
            pair_findings: list[dict[str, Any]] = []
            for i in range(len(col_ids)):
                for j in range(i + 1, len(col_ids)):
                    c1, c2 = col_ids[i], col_ids[j]
                    d1 = dict(numeric_cols[c1])
                    d2 = dict(numeric_cols[c2])
                    common_rows = sorted(set(d1.keys()) & set(d2.keys()))
                    if len(common_rows) < 10:
                        continue
                    arr1 = np.array([d1[r] for r in common_rows], dtype=float)
                    arr2 = np.array([d2[r] for r in common_rows], dtype=float)
                    hit = check_column_shift_or_scale(arr1, arr2)
                    if hit:
                        hit["col_a"] = openpyxl.utils.get_column_letter(c1)
                        hit["col_b"] = openpyxl.utils.get_column_letter(c2)
                        pair_findings.append(hit)
                        report["summary"]["exact_linear_or_shift_pairs"] += 1

            # 末位数字分布检验
            digit_checks: list[dict[str, Any]] = []
            for c in col_ids:
                vals = [v for _, v in numeric_cols[c]]
                chk = check_last_digit_uniformity(vals)
                if chk.get("tested"):
                    chk["col"] = openpyxl.utils.get_column_letter(c)
                    digit_checks.append(chk)
                    if chk.get("flag_suspicious"):
                        report["summary"]["suspicious_last_digit_cols"] += 1

            report["sheets"].append(
                {
                    "name": sheet_name,
                    "formula_count": len(formulas),
                    "suspicious_formulas": [f for f in formulas if f["category"] != "general_formula"][:50],
                    "all_formulas_sample": formulas[:20],
                    "exact_pair_findings": pair_findings,
                    "last_digit_checks": digit_checks,
                }
            )
    finally:
        wb_formula.close()
        wb_val.close()

    return report


def _run_self_test() -> None:
    """内置自检：构造含恒定偏移公式与粘贴数值平移列的合成工作簿，验证检出率。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir) / "_selftest_sample.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "ExpData"
        ws.append(["GroupA", "GroupB_FormulaShift", "GroupC_PastedScale"])
        rng = np.random.default_rng(42)
        base = np.round(rng.normal(50.0, 8.0, size=40), 3)
        for idx, v in enumerate(base, start=2):
            ws[f"A{idx}"] = float(v)
            ws[f"B{idx}"] = f"=A{idx}+0.2"
            ws[f"C{idx}"] = float(round(v * 1.15 + 3.0, 6))
        wb.save(tmp_path)

        res = audit_xlsx(tmp_path)
        assert res["summary"]["suspicious_shift_formulas"] == 40, res["summary"]
        assert res["summary"]["exact_linear_or_shift_pairs"] >= 1, res["summary"]
        print("SELF_TEST_PASSED:", json.dumps(res["summary"], ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        _run_self_test()
    elif len(sys.argv) == 2:
        print(json.dumps(audit_xlsx(sys.argv[1]), ensure_ascii=False, indent=2))
    else:
        print("用法: python -m geng_tongxue.excel_forensics <file.xlsx | --selftest>")
