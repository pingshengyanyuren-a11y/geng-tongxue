"""给定 Nature / Springer Open Access DOI，自动抓取页面公开的 Source Data (.xlsx) 并运行 Excel 取证审计。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

import httpx

from geng_tongxue.excel_forensics import audit_xlsx

XLSX_RE = re.compile(r"https://static-content\.springer\.com/esm/[^\s\"'<>]+\.xlsx", re.IGNORECASE)


def fetch_and_audit_nature_sourcedata(doi_raw: str, out_dir: Path) -> list[dict[str, Any]]:
    """抓取指定 Nature/Springer 论文公开页面上的 Source Data (.xlsx) 并自动运行取证检查。"""
    doi = doi_raw.replace("https://doi.org/", "").strip()
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        page = client.get(f"https://doi.org/{doi}")
        page.raise_for_status()
        urls = sorted(set(XLSX_RE.findall(page.text)))
        print(f"DOI={doi} FOUND_XLSX={len(urls)}")
        for u in urls[:10]:
            fname = u.rsplit("/", 1)[-1]
            r = client.get(u)
            r.raise_for_status()
            p = out_dir / fname
            p.write_bytes(r.content)
            rep = audit_xlsx(p)
            (out_dir / f"{fname}.audit.json").write_text(
                json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"  AUDITED {fname} ({len(r.content)} bytes): {rep['summary']}")
            results.append(rep)
    return results


def main() -> None:
    if len(sys.argv) < 3:
        print("用法: python -m geng_tongxue.fetch_nature_sourcedata <DOI> <OUT_DIR>")
        raise SystemExit(1)
    fetch_and_audit_nature_sourcedata(sys.argv[1], Path(sys.argv[2]))


if __name__ == "__main__":
    main()
