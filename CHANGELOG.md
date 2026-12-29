# Changelog

## [2.0.0] - 2026-12-29

### Added
- **高校全库学术通行证（`campus-auth`）**：对标 `gh auth login`，支持自动同步全国 800+ CARSI 高校目录，一次登录本地持久化 Chrome 复用会话 Cookie 自动按需静默解锁知网、万方、Nature、SpringerLink、Elsevier、Wiley、IEEE；内置 `AcademicDomainGuard` 学术域名白名单沙盒。
- **中外全域学术文献引擎（`acad` / `acad-mcp`）**：集成 10 大中外数据源与 4 组联邦去重别名，支持 HTML/PDF 转带大纲 Markdown、国标 `GB/T 7714-2015` / BibTeX / RIS 导出及 Zotero / Obsidian 联动。
- **耿同学核查与自动化取证引擎（`geng-audit`）**：内置 OpenAlex 作者消歧、S/A1/A2/B 四级精准选文打分器、校园多标签页真并发 DOI PDF 抓取、Nature Source Data `.xlsx` 抓取取证、表格硬约束批量扫描、Excel 残留公式/恒定平移/末位数字卡方检验、跨篇图像 SHA-256/dHash 查重及高清 PDF 原页渲染。
- **完整中文 AI Agent Skill（`SKILL.md` + `references/`）**：包含六步 SOP、高校全库抓取并发避坑手册、十二维零预设核查清单、独立红队双模式交叉审核协议、八大高频误报排雷库与终版总报告模板。
