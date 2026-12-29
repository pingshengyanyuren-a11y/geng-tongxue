"""通用论文表格与数据可用性提取工具（一键浓缩全目录所有 Table 与 Data Availability）。"""

from __future__ import annotations

from pathlib import Path
import re
import sys


def dump_dir(target_dir: Path, out_name: str = "all_tables_dump.txt") -> Path:
    """扫描目录下全部论文 Markdown，汇总数据可用性声明与完整表格。"""
    mds = sorted(
        p for p in target_dir.glob("*.md")
        if not p.name.startswith(("codex_", "redteam_", "bibliography_", "FINAL_", "HANDOFF", "prompt_"))
        and not p.name.endswith("_AUDIT_REPORT.md")
    )
    out_lines: list[str] = []
    for md in mds:
        lines = md.read_text(encoding="utf-8", errors="ignore").splitlines()
        out_lines.append(f"\n==================== {md.name} ({len(lines)} lines) ====================")
        # 提取 Data Availability / Supplementary / 外部链接
        for idx, line in enumerate(lines):
            if re.search(r"(data availability|supplementary|github\.com|zenodo|figshare|mendeley)", line, re.IGNORECASE) and not line.strip().startswith("- ["):
                snip = " | ".join(x.strip() for x in lines[idx : min(len(lines), idx + 3)] if x.strip())
                out_lines.append(f"  [DATA L{idx + 1}] {snip[:280]}")
        # 提取全部表格及其标题
        in_tbl = False
        for idx, line in enumerate(lines):
            s = line.strip()
            if re.match(r"^(\*\*|#+ )?(Table|TABLE|表)\s*\d+", s):
                out_lines.append(f"  [CAP L{idx + 1}] {s[:180]}")
            if s.startswith("|"):
                if not in_tbl:
                    in_tbl = True
                    out_lines.append(f"  --- tbl L{idx + 1} ---")
                out_lines.append(f"    L{idx + 1}: {s[:200]}")
            else:
                in_tbl = False
    out_path = target_dir / out_name
    out_path.write_text("\n".join(out_lines), encoding="utf-8")
    print(f"DUMPED {len(mds)} mds -> {out_path} ({out_path.stat().st_size} bytes)")
    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python -m geng_tongxue.dump_scholar_tables <TARGET_DIR> [out_name]")
        raise SystemExit(1)
    dump_dir(Path(sys.argv[1]).expanduser().resolve(), sys.argv[2] if len(sys.argv) > 2 else "all_tables_dump.txt")
