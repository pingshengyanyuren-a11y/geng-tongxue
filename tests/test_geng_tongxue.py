"""耿同学核心核查引擎（geng_tongxue）单元测试。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import openpyxl
import pymupdf

from geng_tongxue.batch_forensic_screen import scan_markdown_tables
from geng_tongxue.cli import build_parser, score_paper_triage
from geng_tongxue.dump_scholar_tables import dump_dir
from geng_tongxue.excel_forensics import audit_xlsx


def test_batch_forensic_table_checks_and_dump(tmp_path: Path) -> None:
    """验证自动化表格 L1 筛查（RMSE<MAE、MSE<MAE^2、F1越界、重复行、Min>Mean）与表格汇总。"""
    md = tmp_path / "synthetic_paper.md"
    md.write_text(
        """
# Synthetic Validation Table

Table 1 Performance Comparison

| Model | RMSE | MAE | MSE | R2 | Precision | Recall | F1 | Min | Mean | Max |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1.20 | 0.90 | 1.44 | 0.85 | 0.80 | 0.80 | 0.80 | 0.10 | 0.50 | 0.90 |
| BadRMSE | 0.80 | 0.95 | 0.64 | 0.88 | 0.80 | 0.80 | 0.80 | 0.10 | 0.50 | 0.90 |
| BadMSE | 2.00 | 1.50 | 2.00 | 0.70 | 0.80 | 0.80 | 0.80 | 0.10 | 0.50 | 0.90 |
| BadF1 | 1.30 | 1.00 | 1.69 | 0.82 | 0.70 | 0.80 | 0.82 | 0.60 | 0.50 | 0.90 |
| CopyCat | 1.20 | 0.90 | 1.44 | 0.85 | 0.80 | 0.80 | 0.80 | 0.10 | 0.50 | 0.90 |

## Data Availability
Code is publicly available at https://github.com/example/demo-repo.
""",
        encoding="utf-8",
    )

    res = scan_markdown_tables(md)
    flag_types = {fl["type"] for fl in res["table_l1_flags"]}
    assert "RMSE_LT_MAE_COL" in flag_types
    assert "MSE_LT_MAE_SQ" in flag_types
    assert "F1_GT_HARMONIC_UPPER" in flag_types
    assert "MIN_GT_MEAN" in flag_types
    assert "DUPLICATE_MODEL_ROW" in flag_types
    assert any("github.com/example/demo-repo" in u for u in res["repos"])

    dumped = dump_dir(tmp_path)
    assert dumped.exists()
    text = dumped.read_text(encoding="utf-8")
    assert "Table 1 Performance Comparison" in text
    assert "BadF1" in text


def test_excel_forensics_shift_formula_and_pasted_scale(tmp_path: Path) -> None:
    """验证 Excel 残留平移公式与纯数值线性变换列自动检出。"""
    xlsx_path = tmp_path / "source_data.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ExpData"
    ws.append(["GroupA", "GroupB_ShiftFormula", "GroupC_PastedLinear"])
    rng = np.random.default_rng(42)
    base = np.round(rng.normal(50.0, 8.0, size=35), 3)
    for idx, v in enumerate(base, start=2):
        ws[f"A{idx}"] = float(v)
        ws[f"B{idx}"] = f"=A{idx}+0.2"
        ws[f"C{idx}"] = float(round(v * 1.15 + 3.0, 6))
    wb.save(xlsx_path)

    res = audit_xlsx(xlsx_path)
    assert res["summary"]["suspicious_shift_formulas"] == 35
    assert res["summary"]["exact_linear_or_shift_pairs"] >= 1


def test_triage_scoring_tiers() -> None:
    """验证 S/A1/B 四层选文打分器逻辑。"""
    s_hit = score_paper_triage(
        title="Open benchmark with GitHub code and Source Data xlsx",
        abstract="Source data spreadsheet and github.com scripts available; evaluated via RMSE and F1-score.",
        venue="Nature Communications",
        work_type="article",
        pos=1,
        is_corr=True,
        year=2025,
        cited=30,
        if_est=14.7,
        h_idx=400,
    )
    assert s_hit["priority_tier"].startswith("S级")
    assert s_hit["has_open_data_signal"] is True

    rev_hit = score_paper_triage(
        title="A survey of recent advances",
        abstract="Qualitative review of literature.",
        venue="General Journal",
        work_type="review",
        pos=1,
        is_corr=False,
        year=2024,
        cited=5,
        if_est=2.0,
        h_idx=30,
    )
    assert rev_hit["priority_tier"].startswith("B级")


def test_cli_render_pages(tmp_path: Path) -> None:
    """验证 geng-audit render-pages 子命令渲染原版 PDF 高清 PNG。"""
    pdf_path = tmp_path / "mini.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Geng-Tongxue Synthetic Test Page 1")
    doc.save(pdf_path)
    doc.close()

    parser = build_parser()
    args = parser.parse_args(["render-pages", str(pdf_path), "1", "--out", str(tmp_path / "renders"), "--dpi", "100"])
    args.func(args)
    assert (tmp_path / "renders" / "mini_p1.png").exists()
