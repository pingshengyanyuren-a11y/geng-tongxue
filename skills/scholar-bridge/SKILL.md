---
name: scholar-bridge
description: 原生面向全国 800+ 高校图书馆校园门户（支持任意 CARSI/Shibboleth 高校统一认证）的中外全域学术文献检索、引文溯源、全文转结构化 Markdown 及主流文献管理软件（Zotero / NoteExpress / EndNote / Obsidian / Excel 综述矩阵）联动工具（acad CLI）。覆盖中国知网（cnki）、万方（wanfang）、中科院 ChinaXiv（cas）、国家哲社科（ncpssd）、Nature 全系列（nature）、Google Scholar（gscholar）、OpenAlex（openalex）、arXiv（arxiv）、Semantic Scholar（s2）及校园订阅 DOI 全文解析（doi）。
---

# ScholarBridge (`acad`) 中外学术检索与文献管理工具联动规范

本技能通过命令行工具 `acad` 为 AI Agent 提供从**中外文献检索 → 高校机构权限自动唤起全文转 Markdown → 章节行号分段精读 → 一键同步 Zotero / NoteExpress / EndNote / Obsidian** 的完整科研工作流。

## 一、中外十大平台与聚合去重矩阵（`--provider`）

- **国内学术库**：`cnki`（中国知网）、`wanfang`（万方数据）、`cas`（中科院 ChinaXiv 免登录免费 PDF）、`ncpssd`（国家哲社科中心免登录免费 PDF）。
- **国际学术库**：
  - `nature`：**Nature 主刊及全系列子刊专属引擎**（OA 文章秒下；订阅文章自动通过 CARSI SAML / `wayf.springernature.com` 唤起本校统一身份认证解锁机构官方 PDF）。
  - `gscholar`：**Google Scholar（谷歌学术）**（持久化浏览器礼貌检索 + 右侧免费 `[PDF]` 直提；遇 reCAPTCHA 立即安全挂起交由人工确认）。
  - `openalex`：**国际全域首选**（2.5 亿+ SCI/顶会元数据、双向引文网络、免费 OA PDF）。
  - `arxiv`：arXiv 官方 Atom API 免代理直连。
  - `s2`：Semantic Scholar（含高影响力引用计数）。
  - `doi`：全球 DOI 解析器（免费 OA 直下优先 → 遇 Nature / IEEE / Elsevier / Springer / Wiley 付费墙自动唤起本校机构权限下载订阅 PDF）。
- **一键多源去重别名**：`cn-open` (`cas,ncpssd`)、`cn-all`、`en-all` (`openalex,arxiv,s2`)、`all`（中外全域聚合去重）。

---

## 二、核心科研命令速查（Agent 调用建议加 `--json`）

### 1. 高校机构认证与环境配置
```bash
# 查看当前外文唤起机构、Zotero 在线状态与下载安全配额
acad auth doctor --json

# 一次登录您的高校统一身份认证（全国 800+ CARSI 高校通用）
campus-auth login --school "<你的高校全称>"

# 可选：手动设置默认机构中英文名、代理或 Obsidian 目录
acad auth set-inst --zh "<高校中文名>" --en "<University English Name>" --json
```

### 2. 检索、引文追踪与全文按章节行号（`outline`）精读
```bash
acad search "flood forecasting" --provider nature --year 2022-2026 --sort cited --limit 5 --json
acad search "deep learning" --provider openalex --limit 8 --json
acad citations "nature:10.1038/s41586-024-07145-1" --direction both --limit 8 --json
acad fetch "nature:10.1038/s41586-024-07145-1" --format md --out "./literature" --json
```
> **省 Token 精读建议**：根据 `acad fetch --json` 返回的 `outline` 行号数组，按 `StartLine` / `EndLine` 精准读取核心章节。

### 3. 联动主流文献管理与双链笔记工具
```bash
# A. 一键实时直推至本地 Zotero 桌面客户端（并生成带本地 PDF 自动挂载的 .ris / .bib 包）
acad sync zotero "nature:10.1038/s41586-024-07145-1" --out "./literature" --json

# B. 一键同步至 Obsidian / Logseq 双链知识库（自动更新 00_文献综述总索引_MOC.md）
acad sync obsidian "nature:10.1038/s41586-024-07145-1" --vault "./obsidian_notes" --json

# C. 批量导出至 NoteExpress / EndNote (.ris)、LaTeX (.bib)、国标参考文献 (gbt7714) 或 Excel 综述矩阵 (.csv)
acad export "nature:10.1038/s41586-024-07145-1" --format ris --out "./literature/refs.ris" --json
acad export "nature:10.1038/s41586-024-07145-1" --format csv --out "./literature/literature_matrix.csv" --json
acad export "nature:10.1038/s41586-024-07145-1" --format gbt7714 --out "./literature/gbt7714_refs.txt" --json
```
