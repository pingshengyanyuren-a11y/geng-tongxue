<div align="center">

# Geng-Tongxue (geng-tongxue 耿同学skill)

**Academic Integrity, Paper Fraud Detection & Reproducibility Audit CLI & MCP + AI Agent Skill (`SKILL.md`, inspired by the viral Xiaohongshu "Geng-Tongxue" paper data-audit workflow) | 800+ University CARSI SSO Bridge (CNKI, Wanfang, Nature, Elsevier, Springer, Wiley, IEEE, OpenAlex)**

[![CI](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml/badge.svg)](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg)](https://www.python.org/)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-SKILL.md-10b981.svg)](./SKILL.md)

[简体中文](./README.md) · **English**

</div>

---

## 10-Second Quick Install (Copy to Your AI Agent)

Paste directly into **Claude Code**, **Codex**, **Cursor**, **Antigravity**, or **OpenCode**:

```text
Please install the skill from https://github.com/pingshengyanyuren-a11y/geng-tongxue and set up the campus-auth, acad, and geng-audit CLI tools.
```

Or install via `npx skills`:

```bash
npx skills add https://github.com/pingshengyanyuren-a11y/geng-tongxue
```

Using web-only **ChatGPT / Claude / DeepSeek / Kimi** with zero installation? Copy the standalone prompt in [prompts/standalone-web-ai-prompt.md](./prompts/standalone-web-ai-prompt.md) directly alongside your PDF and `.xlsx` files.

---

## Mathematical & Methodological Foundations

Unlike prompt-only checkers that frequently false-alarm on benign decimal rounding or PDF parsing artifacts, **`geng-tongxue`** enforces deterministic mathematical and statistical invariants:

- **Regression & Time-Series Bounds**: Cauchy-Schwarz ($\text{RMSE} \ge \text{MAE}$), Jensen ($\text{MSE} \ge \text{MAE}^2$), $\text{RMSE}^2 = \text{MSE}$, and cross-model target standard deviation envelope intersection ($\sigma_y = \text{RMSE}/\sqrt{1-R^2}$).
- **Classification & Segmentation Bounds**: Concave harmonic-mean upper bound ($F_1 \le 2PR/(P+R)$ across single-class, micro-, and macro-averages) and single-class IoU bounds.
- **Full Half-ULP Closed-Interval Rounding**: Every printed number $x$ to $d$ decimals is expanded to $[x - 0.5\times 10^{-d},\; x + 0.5\times 10^{-d}]$ with common-witness checks before flagging an **L1** contradiction.
- **Statistical & Spreadsheet Forensics**: GRIM/GRIMMER principles (Brown & Heathers, 2017), correlation matrix positive semi-definiteness (PSD), confidence-interval nesting, `.xlsx` residual shift/scale/random formulas, constant-offset column pairs ($\sigma_\Delta < 10^{-9}$), and terminal-digit chi-square screening.
- **Visual & Offline Verification**: Embedded PDF image SHA-256 + 64-bit dHash screening, high-DPI page renders (`geng-audit render-pages`), an 8-category false-positive defense library, and standalone offline `verify_*.py` scripts (`exit code = 0`).

---

## Runnable Synthetic Smoke Test

```bash
git clone https://github.com/pingshengyanyuren-a11y/geng-tongxue.git
cd geng-tongxue
pip install -e .

# Run automated screening and offline closed-interval assertions on the bundled synthetic demo
geng-audit screen ./examples/demo_audit
python examples/verify_demo.py
```

See [examples/sample_audit_report.md](./examples/sample_audit_report.md) and the full Chinese documentation in [README.md](./README.md) and [SKILL.md](./SKILL.md).

## Disclaimer & License

Designed strictly for pre-submission self-checks, peer-review assistance, and scientific reproducibility research. An **L1** flag denotes an objective mathematical, statistical, or visual discrepancy under explicit closed-interval bounds—never a judgment of author intent. Released under the [MIT License](./LICENSE).
