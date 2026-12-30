<div align="center">

# 耿同学skill (`geng-tongxue` / `/geng-tongxue`) — 学术打假、科研诚信与高校全库论文核查工作流

**灵感源自小红书等平台热议的“耿同学”论文原始数据核查法｜全国 800+ 高校 CARSI 一次登录多站 Cookie 复用（知网/万方/Nature/Elsevier/Springer/Wiley/IEEE）+ 十二维数据取证 + 独立红队闭区间反证 AI Agent Skill & CLI/MCP**

*Geng-Tongxue (`geng-tongxue`): Open-Source Academic Integrity, Paper Fraud Screening & Reproducibility Audit CLI + AI Agent Skill (`/geng-tongxue`, `SKILL.md`) with 800+ University CARSI SSO Bridge (`CNKI` / `Wanfang` / `Nature` / `Elsevier` / `Springer` / `Wiley` / `IEEE` / `OpenAlex`).*

[![CI](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml/badge.svg)](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg)](https://www.python.org/)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-SKILL.md-10b981.svg)](./SKILL.md)
[![CARSI 800+ Universities](https://img.shields.io/badge/CARSI-800%2B_高校通用-orange.svg)](./references/cli-acquisition-playbook.md)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](./CONTRIBUTING.md)

简体中文 | [English](./README_EN.md)

</div>

---

## 适用场景 / Use Cases

- **论文打假验证与投稿前科研诚信自查（Paper Integrity Audit & Pre-Submission Self-Check）**：复刻小红书热议的“耿同学”原始 Excel 拆公式与跨表复算思路，升级为全学科十二维自动化排雷——一键扫描 PDF 表格数学硬约束（`RMSE/MAE/MSE/R²/F1/IoU`）、原始 Excel 补充数据（Source Data `.xlsx`）残留公式与恒定平移列、内嵌图表跨篇查重，既适合科研人员投稿前自检，也适合审稿人与可复现性核验。
- **高校全库中外文献一键检索与抓取（Campus SSO Literature Bridge）**：支持全国 800+ CARSI 联盟高校一次登录，复用本地 Chrome 会话 Cookie 静默访问中国知网（CNKI）、万方、Nature、Elsevier ScienceDirect、SpringerLink、Wiley、IEEE Xplore 等中外数据库，支持 `acad-mcp` 直接接入大模型。
- **AI Agent 斜杠命令一键触发（`/geng-tongxue` Skill）**：兼容 Claude Code / Codex / Cursor / Antigravity，安装后直接输入 `/geng-tongxue` 即可启动完整的十二维核查 SOP + 八大高频误报排雷库 + 满幅闭区间容差离线验证脚本规范。

---

## 核心亮点

**`geng-tongxue`** 是一套面向科研人员投稿前自查、同行评审辅助与学术可复现性验证的开源工具链，将三层基础设施无缝整合在一个自包含仓库中：

1. **高校全库学术通行证（`campus-auth`）—— 一次登录，中外多站 Cookie 自动复用**
   - 对标 `gh auth login`，支持自动同步并匹配**全国 800+ 所 CARSI 联盟高校**（输入校名、简称或拼音即可）；
   - 用户只需在本地弹出的原生 Chrome/Edge 窗口中完成**一次学校官方统一身份认证**，后续即通过本地持久化浏览器上下文（CDP 毫秒级复用会话 Cookie）与官方 CARSI / Shibboleth SAML 握手，**自动按需静默解锁本校已购中外数据库**：
     - **国内库**：中国知网（CNKI）、万方数据、中科院 ChinaXiv、国家哲社科中心
     - **国际库**：Nature 主刊及全系列子刊、Elsevier ScienceDirect、SpringerLink、Wiley、IEEE Xplore、SAGE、ASCE 等
   - **安全与合规硬护栏**：内置 `AcademicDomainGuard` 学术域名白名单沙盒，**物理阻断教务（`jwxt.*`）、成绩（`grade.*`）、财务（`cw.*`）、校园邮箱（`mail.*`）、一卡通（`ecard.*`）等校内隐私系统**；零密码存储、零验证码绕过。

2. **中外全域文献检索与文献管理联动引擎（`acad` / `acad-mcp`）**
   - 覆盖 10 大中外数据源与 4 组联邦去重别名（`cn-open` / `cn-all` / `en-all` / `all`），支持 HTML 在线全文直提、PDF 自动转带行号大纲 Markdown、国标 `GB/T 7714-2015` / BibTeX / RIS 导出以及 Zotero / Obsidian 联动；
   - 支持**单已登录 Chrome 多标签页安全真并发**（基于 Playwright `expect_popup()` 按父页严格隔离）与**多独立 Chrome 持久化集群**（`.campus_profile` 自动路由）；
   - 遵循**知网优先下载 + 万方仅拉题录**实战策略，避免消耗高校万方下载配额。

3. **耿同学十二维数据核查与独立红队交叉反证（`geng-audit` + `SKILL.md`）**
   - **四级精准选文漏斗**：下载前自动按 OpenAlex 摘要与开源仓库（Zenodo / Figshare / GitHub）打分排序——**S 级（公开 Excel/Source Data/代码） > A1 级（一作核心可复算表） > A2 级（通讯核心） > B 级（纯综述/无数据黑盒秒跳过）**；
   - **开箱即用的自动化初筛引擎（`geng-audit screen`）**：
     - 表格硬约束自动标红：`RMSE < MAE`、`MSE < MAE²`、同表重复模型行、`R²` 与误差单调性冲突、`F1 > 2PR/(P+R)`、`IoU > Acc/F1/Recall`、`Min > Mean`、`Mean > Max`、负绝对误差；
     - Excel (`.xlsx`) 取证：检出残留平移/缩放/随机公式（`=A2+0.2` / `=A2*1.15` / `RAND`）、“粘贴为数值”后的恒定平移列（`std < 1e-9`）与近完全线性相关列（`|r| > 0.999999`）、末位有效数字均匀性卡方检验；
     - 跨篇与同篇图像查重：PDF 内嵌原图 SHA-256 + 64-bit dHash，自动过滤小图标、纯色底纹与出版社固定徽标；
   - **防误报铁律与离线断言**：强制回归原版 PDF（`geng-audit render-pages` 高清原页核验）、放满末位半单位闭区间 $[x - 0.5\times 10^{-d},\; x + 0.5\times 10^{-d}]$、对照**八大高频误报排雷库**做独立红队反证，并输出可 10 秒离线复跑的 `verify_*.py` 断言脚本。

---

## 全栈工作流架构

```mermaid
flowchart LR
    A["Step 1: campus-auth<br/>一次登录全国800+高校<br/>复用Cookie解锁中外全库"] --> B["Step 2: geng-audit / acad<br/>OpenAlex S/A1精准选文<br/>知网+国际付费墙PDF落盘"]
    B --> C["Step 3: geng-audit screen<br/>表格不等式 + Excel取证<br/>+ 跨篇图像SHA256/dHash"]
    C --> D["Step 4: 十二维零预设深挖<br/>正交表/ANOVA/物理量纲<br/>矢量图反抽/SEM去标尺配准"]
    D --> E["Step 5: 独立红队交叉反证<br/>满幅闭区间 + 八大误报排雷"]
    E --> F["Step 6: 标准化终版总报告<br/>& 离线可复跑 verify_*.py"]
```

---

## 快速安装

推荐使用 `uv` 或 `pip` 一键安装全部 4 个命令行工具（`campus-auth`、`acad`、`acad-mcp`、`geng-audit`）：

```bash
git clone https://github.com/pingshengyanyuren-a11y/geng-tongxue.git
cd geng-tongxue

# 使用 uv 安装（推荐）
uv sync --extra dev
# 或注册为全局 CLI
uv tool install -e .

# 或使用 pip 安装
pip install -e .
```

---

## 快速上手（5 分钟跑通全流程）

### 1. 一次登录高校统一认证，解锁全校中外数据库

```bash
# 搜索并确认您的高校（支持全国 800+ 所 CARSI 高校）
campus-auth schools "清华"

# 弹出学校官方统一认证页面完成一次登录（登录后保持 Chrome 最小化开启）
campus-auth login --school "清华大学"

# 查看通行证状态与已解锁资源
campus-auth status

# 按需一键静默解锁国内与国际各大数据库（自动复用校园主 SSO 会话 Cookie）
campus-auth unlock cnki
campus-auth unlock elsevier
campus-auth unlock springer
campus-auth unlock wiley
campus-auth unlock ieee
campus-auth unlock nature
```

### 2. S/A1 精准分层拉单与中外全文/Source Data 获取

```bash
# 1) OpenAlex 学者消歧（核对 ORCID 与代表作，严防同名污染）
geng-audit discover "Jane Doe" --inst "Tsinghua University"

# 2) 全量拉单 + S/A1/A2/B 四级打分排序 + Zenodo/Figshare/GitHub 开源摸底
geng-audit inventory \
  --name "示例作者" --en-name "Jane Doe" --ids "A5012345678" \
  --inst "Tsinghua University" --out "./audit_workspace/demo"

# 3) 抓取 Nature/Springer 公开 Source Data (.xlsx) 并即刻跑 Excel 取证审计
geng-audit fetch-nature-sd "10.1038/s41586-xxx" --out "./audit_workspace/demo/sourcedata"

# 4) 复用校园通行证抓取订阅外文 DOI 原版 PDF 并自动转 Markdown
geng-audit fetch-doi "10.1016/j.example.2025.00001" "./audit_workspace/demo/paper_01.pdf" "elsevier"

# 5) 中文核心期刊（知网原版 PDF 下载首选）
acad search "深度学习" --provider cnki --type journal --core-only --limit 10 --json
acad fetch "cnki:<native_id>" --format pdf --out "./audit_workspace/demo/cn" --json
```

### 3. 全目录自动化初筛与高清原页核验

```bash
# 一键补齐 PDF->MD + 表格硬约束标红 + 同篇/跨篇图像哈希查重 + Excel 公式/平移/末位卡方取证
geng-audit screen "./audit_workspace/demo"

# 一键汇总全目录所有论文表格与 Data Availability 声明
geng-audit dump-tables "./audit_workspace/demo"

# 将指定 PDF 页码渲染为高清 PNG，供公式字形、矢量图与图像人工视觉复核
geng-audit render-pages "./audit_workspace/demo/paper_01.pdf" "4,8,12" --dpi 200
```

---

## 作为 AI Agent Skill 使用

本仓库遵循标准 `SKILL.md` 渐进式披露规范，可直接导入 **Claude Code**、**Codex**、**Cursor**、**Antigravity** 等支持 Agent Skill 的工具：

```bash
# 安装主核查工作流 Skill
cp -r geng-tongxue ~/.agents/skills/geng-tongxue

# 可选：单独安装配套 ScholarBridge 学术检索 Skill
cp -r geng-tongxue/skills/scholar-bridge ~/.agents/skills/scholar-bridge
```

安装后在支持斜杠命令（Slash Command）的 Agent 中直接输入 `/geng-tongxue`，或在对话中调用：
```text
/geng-tongxue 核查 ./audit_workspace/my_paper.pdf 和补充数据 source_data.xlsx，输出带闭区间容差校验的离线断言脚本和核查报告
```

---

## 仓库目录结构

```text
geng-tongxue/
├── SKILL.md                                    # 耿同学核查工作流 Agent Skill 主入口（六步 SOP）
├── references/
│   ├── cli-acquisition-playbook.md             # 800+高校全库 Cookie 复用、知网/万方配额与多 Chrome 并发手册
│   ├── audit-checklist-12d.md                  # 十二维零预设论文数据与一致性深挖清单
│   ├── redteam-falsification-and-prompt.md     # 独立红队双模式交叉审核协议、八大误报排雷库与 Prompt 模板
│   └── report-template.md                      # 终版核查总报告统一标准模板
├── skills/scholar-bridge/SKILL.md              # 配套 ScholarBridge (`acad`) 学术文献检索 Skill
├── src/
│   ├── campus_auth/                            # 独立高校学术通行证（CARSI SAML + 学术域名安全沙盒）
│   ├── scholar_bridge/                         # 十大中外学术数据源 CLI + MCP Server（acad / acad-mcp）
│   └── geng_tongxue/                           # 耿同学核查与自动化取证引擎（geng-audit）
└── tests/
    ├── test_geng_tongxue.py                    # 核查引擎、表格/Excel取证与选文打分单元测试
    └── test_core_and_cnki.py                   # 校园通行证白名单、CARSI SAML、知网/万方/国际库解析测试
```

---

## 安全、隐私与客观边界声明

- **个人会话仅留本地**：`campus-auth` 仅在用户本机浏览器持久化登录会话（位于 `~/.scholar-bridge`），本仓库不包含任何个人 Cookie、学号、密码或已下载文献。使用时切勿将本机 `browser_profile` 或私有 PDF 上传至公开仓库。
- **严格合规护栏**：不存储任何明文密码，不绕过任何验证码/滑块/门禁机制；仅访问用户所在机构合法订购的学术资源及公开元数据接口，内置白名单物理拦截校内教务、财务、邮箱等非学术系统。
- **客观中立边界**：**L1** 仅代表公开出版记录在满幅闭区间容差下客观存在的数学、统计、物理或图像不一致，不对任何个人主观动机作无证据定性。

---

## 贡献与开源协议

欢迎提交 Issue 或 Pull Request 完善更多高校适配、学科数学不变量与边界用例，详见 [CONTRIBUTING.md](./CONTRIBUTING.md)。

本项目基于 [MIT License](./LICENSE) 开源。
