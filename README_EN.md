<div align="center">

# Geng-Tongxue (geng-tongxue 耿同学skill)

**Academic Integrity, Paper Fraud Detection & Reproducibility Audit CLI & MCP + AI Agent Skill (`SKILL.md`, inspired by Xiaohongshu Geng-Tongxue paper data audit) | 800+ University CARSI SSO Bridge (CNKI, Wanfang, Nature, Elsevier, Springer, Wiley, IEEE, OpenAlex)**

[![CI](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml/badge.svg)](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg)](https://www.python.org/)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-SKILL.md-10b981.svg)](./SKILL.md)

[简体中文](./README.md) | English

</div>

---

## Overview

**`geng-tongxue`** combines three cohesive modules into a single open-source Python package and AI Agent Skill (`SKILL.md`) for pre-submission self-checks, peer review assistance, and reproducibility auditing:

1. **`campus-auth`**: Local browser-based institutional SSO session manager supporting 800+ CARSI / Shibboleth universities. Users authenticate once in their own local Chrome/Edge browser; the session is then reused seamlessly across authorized domestic & international scholarly publishers (`CNKI`, `Wanfang`, `Nature`, `Elsevier`, `SpringerLink`, `Wiley`, `IEEE`), protected by `AcademicDomainGuard` (which strictly blocks non-academic campus portals such as grading, finance, email, and campus cards) with zero password storage and zero CAPTCHA bypass.
2. **`scholar-bridge` (`acad` / `acad-mcp`)**: Unified CLI & MCP server spanning 10 academic databases (`CNKI`, `Wanfang`, `ChinaXiv`, `NCPSSD`, `OpenAlex`, `Nature`, `Google Scholar`, `arXiv`, `Semantic Scholar`, `DOI`) with Markdown conversion, `GB/T 7714-2015` / BibTeX / RIS export, and Zotero / Obsidian sync.
3. **`geng-audit` + `SKILL.md`**: Automated paper reproducibility and consistency screener covering OpenAlex 4-tier triage (`Tier-S` open data/code, `Tier-A1` core empirical works), Markdown table mathematical inequality checks (`RMSE >= MAE`, `MSE >= MAE²`, `F1 <= 2PR/(P+R)`, `R²` monotonicity, `Min/Mean/Max`), `.xlsx` spreadsheet forensics (residual shift/scale/random formulas, constant-offset column pairs, terminal-digit chi-square tests), embedded PDF image SHA-256 & 64-bit dHash screening, high-DPI page rendering, a 12-dimension verification checklist, and an 8-category false-positive defense library.

## Quick Install

```bash
git clone https://github.com/pingshengyanyuren-a11y/geng-tongxue.git
cd geng-tongxue
uv sync --extra dev
# or
pip install -e .
```

See the full Chinese documentation in [README.md](./README.md) and [SKILL.md](./SKILL.md).

## License

Released under the [MIT License](./LICENSE).
