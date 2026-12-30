<div align="center">

# 耿同学skill geng-tongxue — 小红书 耿同学 学术打假 科研诚信 论文核查与高校全库工作流

**灵感源自小红书与 B 站热议的 耿同学 论文原始数据核查法｜全国 800+ 高校 CARSI 一次登录多站 Cookie 复用（知网 万方 Nature Elsevier Springer Wiley IEEE）+ 十二维确定性取证 + 独立红队闭区间反证 AI Agent Skill & CLI MCP**

*Geng-Tongxue (geng-tongxue): Open-Source Academic Integrity, Paper Fraud Screening & Reproducibility Audit CLI & MCP + AI Agent Skill (`SKILL.md`) with 800+ University CARSI SSO Bridge (CNKI, Wanfang, Nature, Elsevier, Springer, Wiley, IEEE, OpenAlex).*

[![CI](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml/badge.svg)](https://github.com/pingshengyanyuren-a11y/geng-tongxue/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg)](https://www.python.org/)
[![Agent Skill](https://img.shields.io/badge/Agent_Skill-SKILL.md-10b981.svg)](./SKILL.md)
[![CARSI 800+ Universities](https://img.shields.io/badge/CARSI-800%2B_高校通用-orange.svg)](./references/cli-acquisition-playbook.md)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](./CONTRIBUTING.md)

**简体中文** · [English](./README_EN.md)

[一句话安装](#-10-秒上手直接复制给你的-ai) · [复制给 AI 的提示词](#-复制即用四大高频场景给-ai-的提示词) · [方法论与依据](#-方法论与数学依据为什么不是-ai-瞎猜) · [核心差异](#-为什么选本项目与同类耿同学-skill-对比) · [实跑 Demo](#-实跑冒烟测试与报告示例) · [高校全库解锁](#-全国-800-高校一次登录多站复用) · [局限与免责声明](#️-局限性安全边界与免责声明)

</div>

---

## ⚡ 10 秒上手：直接复制给你的 AI

### 方式 1：对 AI 编程助手说一句话自动安装（Claude Code · Codex · Cursor · Antigravity · OpenCode）

直接复制下面这句话发给你的 AI，它会自动拉取技能并配好工具：

```text
请帮我安装 https://github.com/pingshengyanyuren-a11y/geng-tongxue 这个技能，并按 README 配置好 campus-auth、acad 和 geng-audit 命令。
```

### 方式 2：一行通用技能安装器

```bash
npx skills add https://github.com/pingshengyanyuren-a11y/geng-tongxue
```

### 方式 3：不会命令行？只用网页版 ChatGPT · Claude · DeepSeek · Kimi

无需安装任何环境，直接点开 **[免安装网页版 AI 专用提示词](./prompts/standalone-web-ai-prompt.md)** 一键整段复制，连同论文 PDF（及补充 `.xlsx`）发给支持 Python 代码解释器的网页大模型即可直接核查。

---

## 📋 复制即用：四大高频场景给 AI 的提示词

安装好技能后，按你的实际需求直接复制下面对应提示词发给 AI：

### 场景 1：投稿前单篇论文自查 / 审稿人复核（PDF + 补充 Excel）
```text
请使用 geng-tongxue 技能，对我目录 ./audit_workspace/my_paper 下的论文原版 PDF 和补充 Excel 源数据执行完整十二维核查：
1. 先跑 geng-audit screen 和 dump-tables 做表格硬约束、Excel 残留公式/恒定平移和图片哈希初筛；
2. 对所有可疑数值严格按半单位闭区间 [x - 0.5×10^-d, x + 0.5×10^-d] 重算，对照八大误报排雷库剔除四舍五入与抽取畸变；
3. 输出核查报告（区分 L1 客观矛盾、L2 方法缺口、L3 排版笔误）以及可在本机离线跑通 EXIT_CODE=0 的 verify_paper.py 断言脚本。
```

### 场景 2：一次登录高校全库，按 S/A1 漏斗批量筛选并排查高价值文献
```text
请使用 geng-tongxue 技能，按六步 SOP 核查目标课题/学者：
1. 先检查 campus-auth status（如未登录请引导我执行 campus-auth login --school "<你的高校全称>"）；
2. 用 geng-audit discover 与 inventory 在 OpenAlex 消歧并生成 S/A1/A2/B 优先级清单，优先抓取带公开 Excel/Source Data/GitHub 代码的 S 级论文及一作核心 A1 级论文；
3. 中文核心期刊优先用 acad 从知网下载原版 PDF（万方仅用于拉题录目录，不消耗万方下载次数）；
4. 全部落盘后执行 geng-audit screen 自动化初筛并汇总结果。
```

### 场景 3：独立红队双盲复核与误报排雷（专治大模型乱喊“造假”）
```text
请你作为独立红队数学仲裁官，严格按 geng-tongxue 的 references/redteam-falsification-and-prompt.md 协议，重新审核 ./audit_workspace/demo 里的原版 PDF：
1. 严禁轻信 Markdown 转换文本，对疑难公式与表格用 geng-audit render-pages 渲染高清原页核验；
2. 逐条尝试用隐藏小数共同见证、常见单位换算和合理替代口径推翻已有疑点，能解释的一律写入“已排除误报”；
3. 仅将通过满幅闭区间反证的矛盾定为 L1，并交付可离线复跑通过的 verify_redteam.py。
```

### 场景 4：仅用 Nature / Springer 公开 Source Data 做“经典耿同学式”源数据审计
```text
请运行 geng-audit fetch-nature-sd "<目标论文DOI>" --out "./audit_workspace/sd_check"，自动下载页面公开的 Source Data (.xlsx)，检测是否存在残留平移/缩放/随机公式、粘贴为数值后的恒定偏移列及末位有效数字分布异常，并输出核查摘要。
```

---

## 📐 方法论与数学依据（为什么不是 AI 瞎猜？）

市面上不少纯 Prompt 工具容易把正常的四舍五入、PDF 文本错位或不同口径误判为“造假”。本项目所有核心规则均建立在**公开可验证的数学定理、国际统计学取证文献与行业规范**之上：

| 核查模块 | 数学 / 统计学 / 协议依据 | 核心作用与防误报保障 |
| :--- | :--- | :--- |
| **回归与时序指标硬约束** | **柯西-施瓦茨不等式**（$\text{RMSE} \ge \text{MAE}$）、**Jensen 不等式**（$\text{MSE} \ge \text{MAE}^2$）、平方恒等式 $\text{RMSE}^2 = \text{MSE}$、同测试集方差不变量 $\sigma_y = \text{RMSE}/\sqrt{1-R^2}$ | 无需作者原始数据，仅靠表格自身即可证伪数学上绝不可能共存的指标组合 |
| **分类 / 分割 / 检测上界** | **调和平均凹函数 Jensen 上界**（对单类、微平均、宏平均及逐图平均无条件成立 $F_1 \le \frac{2PR}{P+R}$）、单类 $\text{IoU} \le \min(P, R, F_1, \text{OA})$ | 区分“无条件全局上界”与“可能存在整数混淆矩阵反例的局部异常”，避免宏平均误判 |
| **满幅闭区间舍入容差** | **十进制末位半单位闭区间误差传播**（印刷至 $10^{-d}$ 位展开为 $[x - 0.5\times 10^{-d},\; x + 0.5\times 10^{-d}]$）+ 隐藏小数共同见证（Common Witness）检验 | 从根源消灭“按四舍五入表值手算差 0.01 就喊造假”的低级误报 |
| **统计与实验设计检验** | **GRIM / GRIMMER 粒度检验**（Brown & Heathers, 2017）、**Gram 矩阵半正定性定理**（相关矩阵 $\lambda_{\min} \ge 0$）、置信区间嵌套单调性（$99\% \supseteq 95\% \supseteq 90\%$）、ANOVA 平方和闭合与正交表两两正交性 | 检出非正定相关阵、反向嵌套置信区间、正交表印错/算错及秩缺陷 |
| **Excel 源数据取证** | **残留公式 AST 正则检测**（平移/缩放/`RAND`）、**线性相关与列差零方差检验**（$\sigma_{\Delta} < 10^{-9}$ 或 $|r| > 0.999999$）、**末位有效数字均匀性卡方检验**（自动跳过唯一值 `< 8` 的离散设计列） | 即使数据已被“粘贴为数值”，依然能抓出恒定平移或严格线性变换列 |
| **图像完整性初筛** | **SHA-256 精确哈希 + 64-bit 差异感知哈希（dHash）** + 强制原版 PDF 高清渲染页视觉复核 | 过滤小图标、白底图与出版商固定徽标，快速锁定同篇/跨篇疑似复用图版 |
| **客观分级与伦理边界** | 参考 **COPE（国际出版伦理委员会）** 与 **PubPeer** 公开学术质疑实践：严格区分 **L1 客观矛盾**、**L2 方法缺口**、**L3 排版笔误** | 只陈述公开 PDF 可证伪的客观事实与证据边界，绝不代替机构作主观造假定性 |
| **全国高校全库接入** | **CARSI 联邦认证标准 SAML 2.0 / Shibboleth 协议** + `AcademicDomainGuard` 域名隔离沙盒 | 用户仅需在本机浏览器完成一次正规校园统一认证，物理阻断教务/财务/邮箱等隐私系统 |

> 完整 12 维清单详见 [references/audit-checklist-12d.md](./references/audit-checklist-12d.md)，八大高频误报排雷库详见 [references/redteam-falsification-and-prompt.md](./references/redteam-falsification-and-prompt.md)。

---

## 🏆 为什么选本项目？与同类“耿同学 Skill”对比

| 能力维度 | 常见单文件 Prompt 版 Skill | 本项目 **`geng-tongxue`**（全栈工程 + Skill） |
| :--- | :---: | :---: |
| **全国 800+ 高校 CARSI 一次登录多站复用**（知网 / 万方 / Nature / Elsevier / Springer / Wiley / IEEE） | ❌ 需手动逐篇下 PDF | ✅ 内置 **`campus-auth`** + 学术白名单安全沙盒 |
| **十大中外学术库 CLI & MCP 服务器**（含国标引文 / Zotero / Obsidian 联动） | ❌ 无 | ✅ 内置 **`acad`** + **`acad-mcp`** |
| **S/A1 四级精准选文漏斗**（先抓公开 Excel/代码，秒跳过无数据综述） | ❌ 无 | ✅ 内置 OpenAlex 摘要嗅探 + Zenodo/Figshare/GitHub 摸底 |
| **确定性 Python 自动化取证初筛**（表格硬约束 + Excel 公式/平移 + 跨篇图哈希） | ❌ 靠大模型肉眼猜 | ✅ 内置 **`geng-audit screen`** + 15/15 绿灯单元测试 |
| **防误报机制**（原版 PDF 渲染 + 满幅闭区间 + 八大误报排雷库） | ⚠️ 容易误报四舍五入 | ✅ 强制闭区间反证 + 显式列出“已排除误报” |
| **可复现证据交付**（10 秒离线可复跑 Python 断言脚本） | ❌ 仅文本结论 | ✅ 每条 L1 均配 `verify_*.py`（锁 PDF SHA-256，`EXIT_CODE=0`） |
| **网页版大模型零安装直接可用** | ✅ 支持 | ✅ 同样提供 [免安装网页版完整提示词](./prompts/standalone-web-ai-prompt.md) |

---

## 🧪 实跑冒烟测试与报告示例

仓库内置了一份 **100% 纯虚构合成测试样本**（[examples/demo_audit/synthetic_paper.md](./examples/demo_audit/synthetic_paper.md)，故意埋入 `RMSE < MAE`、`MSE < MAE²`、`F1` 越界、`Min > Mean`、逐位重复行，同时放了一行良性四舍五入对照组 `CleanRounding` 验证零误报），安装后 3 秒即可亲自跑通：

```bash
# 1. 运行自动化初筛
geng-audit screen ./examples/demo_audit

# 2. 运行满幅闭区间离线断言脚本
python examples/verify_demo.py
```

**真实运行输出示例**：
```text
[STEP 1/3] PDF 扫描=0 篇，新转 Markdown=0 篇
[STEP 2/3] 表间与图像初筛完成 | MDs=1 | 表格标红篇数=1 | 跨篇相似图=0 | 同篇相似图=0
  [FLAG x6] synthetic_paper.md:
     {'type': 'RMSE_LT_MAE_COL', 'line': 13, 'rmse': 0.82, 'mae': 0.95, 'row_preview': 'DemoModel_A | 0.82 | 0.95 | 0.67 | 0.93 | 0.80'}
     {'type': 'MSE_LT_MAE_SQ', 'line': 13, 'mse': 0.67, 'mae': 0.95, 'mae_sq': 0.9025, 'row_preview': 'DemoModel_A | 0.82 | 0.95 | 0.67 | 0.93 | 0.80'}
     {'type': 'MSE_LT_MAE_SQ', 'line': 14, 'mse': 2.0, 'mae': 1.5, 'mae_sq': 2.25, 'row_preview': 'DemoModel_B | 2.00 | 1.50 | 2.00 | 0.72 | 0.80'}
     {'type': 'DUPLICATE_MODEL_ROW', 'line': 16, 'model_a': 'CleanRounding', 'line_a': 12, 'model_b': 'DemoModel_Copy', 'values': [1.0, 1.0, 1.0, 0.9, 0.8, 0.8, 0.8, 0.12, 0.5, 0.88]}
     {'type': 'F1_GT_HARMONIC_UPPER', 'line': 15, 'p': 0.7, 'r': 0.8, 'f1': 0.82, 'harmonic_upper': 0.74667, 'row_preview': 'DemoModel_C | 1.30 | 1.00 | 1.69 | 0.84 | 0.70'}
[STEP 3/3] Excel 核查扫描=0 份 | 汇总已写入: examples/demo_audit/batch_forensic_screen_report.json
ALL_ASSERTIONS_PASSED | target=synthetic_paper.md | sha256=2bb6153e2412 | confirmed_L1=4 | false_positive_guards=1 | EXIT_CODE=0
```

查看完整报告示范：[examples/sample_audit_report.md](./examples/sample_audit_report.md) · 离线断言代码示范：[examples/verify_demo.py](./examples/verify_demo.py)。

---

## 🏗️ 全栈工作流架构

```mermaid
flowchart LR
    A["Step 1: campus-auth<br/>一次登录全国800+高校<br/>复用Cookie解锁中外全库"] --> B["Step 2: geng-audit & acad<br/>OpenAlex S/A1精准选文<br/>知网+国际付费墙PDF落盘"]
    B --> C["Step 3: geng-audit screen<br/>表格不等式 + Excel取证<br/>+ 跨篇图像SHA256/dHash"]
    C --> D["Step 4: 十二维零预设深挖<br/>正交表/ANOVA/物理量纲<br/>矢量图反抽/SEM去标尺配准"]
    D --> E["Step 5: 独立红队交叉反证<br/>满幅闭区间 + 八大误报排雷"]
    E --> F["Step 6: 标准化终版总报告<br/>& 离线可复跑 verify_*.py"]
```

---

## 🔧 本地完整安装与 CLI 速查

### 安装全部 4 个 CLI（`campus-auth`、`acad`、`acad-mcp`、`geng-audit`）

```bash
git clone https://github.com/pingshengyanyuren-a11y/geng-tongxue.git
cd geng-tongxue

# 使用 uv 安装（推荐）
uv sync --extra dev
# 或注册为全局命令
uv tool install -e .

# 或使用 pip 安装
pip install -e .
```

### 🌐 全国 800+ 高校一次登录多站复用

```bash
# 1. 搜索您的高校（首次自动同步全国 800+ CARSI 高校目录）
campus-auth schools "清华"

# 2. 弹出学校官方统一身份认证完成一次登录（登录后保持 Chrome 最小化开启）
campus-auth login --school "清华大学"

# 3. 查看通行证状态与安全沙盒
campus-auth status

# 4. 按需一键静默解锁国内与国际各大数据库（复用校园主 SSO 会话 Cookie）
campus-auth unlock cnki
campus-auth unlock elsevier
campus-auth unlock springer
campus-auth unlock wiley
campus-auth unlock ieee
campus-auth unlock nature
```

### 🔎 常用核查与抓取命令

```bash
# OpenAlex 学者消歧与 S/A1/A2/B 精准分层拉单
geng-audit discover "Jane Doe" --inst "Tsinghua University"
geng-audit inventory --name "示例作者" --en-name "Jane Doe" --ids "A5012345678" --out "./audit_workspace/demo"

# Nature / Springer 公开 Source Data (.xlsx) 一键抓取并跑 Excel 取证审计
geng-audit fetch-nature-sd "10.1038/s41586-xxx" --out "./audit_workspace/demo/sourcedata"

# 复用已登录高校通行证抓取外文订阅 DOI 原版 PDF（支持单 Chrome 多标签页真并发）
geng-audit fetch-doi "10.1016/j.example.2025.00001" "./audit_workspace/demo/paper_01.pdf" "elsevier"

# 中文核心期刊（知网原版 PDF 下载首选；万方仅用于查题录目录避免消耗配额）
acad search "深度学习" --provider cnki --type journal --core-only --limit 10 --json
acad fetch "cnki:<native_id>" --format pdf --out "./audit_workspace/demo/cn" --json

# 自动化批量初筛、汇总全部表格、高清渲染指定原页
geng-audit screen "./audit_workspace/demo"
geng-audit dump-tables "./audit_workspace/demo"
geng-audit render-pages "./audit_workspace/demo/paper_01.pdf" "4,8,12" --dpi 200
```

---

## 📁 仓库目录结构

```text
geng-tongxue/
├── SKILL.md                                    # 耿同学核查工作流 Agent Skill 主入口（六步 SOP）
├── prompts/
│   └── standalone-web-ai-prompt.md             # 免安装网页版大模型（ChatGPT/Claude/DeepSeek/Kimi）直接复制提示词
├── examples/
│   ├── demo_audit/synthetic_paper.md           # 100% 纯虚构合成冒烟测试论文
│   ├── verify_demo.py                          # 满幅闭区间离线断言脚本示范（EXIT_CODE=0）
│   └── sample_audit_report.md                  # 标准化终版核查报告输出示范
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

## ⚠️ 局限性、安全边界与免责声明

1. **技术局限性**：
   - 自动化 `screen` 阶段依赖 PDF 文本/表格抽取与整图哈希，扫描版影印 PDF 或复合图内部的局部裁剪复用必须结合 `geng-audit render-pages` 高清原页与人工/视觉模型二次核验；
   - 本工具仅基于公开论文与公开源数据执行逻辑和数学一致性检验，无法替代实验室原始记录与仪器底层日志核查。
2. **个人隐私与合规护栏**：
   - `campus-auth` 所有会话 Cookie 仅保存在用户本机 `~/.scholar-bridge`，本仓库绝不包含任何个人 Cookie、学号、密码或受版权保护文献；
   - 严格遵守**零密码存储、零验证码绕过、学术白名单隔离**原则，仅访问用户所在机构合法订购资源与公开元数据接口。
3. **客观免责声明**：
   - 本项目定位为**投稿前科研诚信自查、同行评审辅助与学术可复现性研究工具**；
   - **L1 仅代表公开出版记录在满幅闭区间容差下客观存在的数学、统计、物理或图像矛盾**，绝不构成对任何个人主观造假动机的道德或法律认定；学术不端的最终认定须由期刊编辑部、学术委员会或相关专业机构依据原始档案作出。

---

## 🙏 致敬与开源协议

致敬在小红书、B 站及学术社区以严谨的数据复算与公心推动学术可复现性讨论的每一位科研监督者与开源贡献者。

欢迎提交 Issue 或 Pull Request 完善更多高校适配、学科数学不变量与边界用例，详见 [CONTRIBUTING.md](./CONTRIBUTING.md)。本项目基于 [MIT License](./LICENSE) 开源。
