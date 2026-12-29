# 高校全库中外学术文献 CLI 批量抓取、Cookie 会话复用与并发避坑手册

本手册基于仓库内置的 **`campus-auth`（高校学术通行证）** + **`acad`（ScholarBridge CLI）** + **`geng-audit`（耿同学调度 CLI）**，完整覆盖**一次登录全国 800+ CARSI 高校统一身份认证后，复用本地浏览器持久化会话/Cookie 自动解锁全校国内与国际学术数据库**的全流程，以及多窗口并行防撞车实战经验。

---

## 一、全校中外学术资源总览（一次登录，中外全解锁）

只要通过 `campus-auth login --school "<你的高校>"` 完成一次学校官方统一身份认证（CARSI / Shibboleth），本机持久化 Chrome/Edge 会话即可自动复用认证 Cookie，按需静默解锁该校订购的**全部国内库 + 国际期刊付费墙**：

| 语种/类型 | 数据源 / 出版社 | 调用通道 | 是否占浏览器 | 说明 |
| :--- | :--- | :--- | :---: | :--- |
| **国际元数据图谱** | **OpenAlex**（2.5 亿+ SCI/顶会） | `geng-audit discover/inventory` / `acad search --provider openalex` | 否 | 学者消歧、一二作/通讯全量拉单、OA 识别首选 |
| **国际开放预印本/图谱** | **arXiv** / **Semantic Scholar** | `acad search --provider arxiv\|s2\|en-all` | 否 | 免登录直连，适合预印本与高引追踪 |
| **国际顶刊直通** | **Nature Portfolio**（主刊及全系列子刊） | `acad search/fetch --provider nature` + `geng-audit fetch-nature-sd` | 订阅需浏览器 | OA 秒下；订阅文章自动走 `sp.nature.com/saml/login` / `wayf.springernature.com` 唤起本校认证，且可一键抓 Source Data `.xlsx` |
| **国际谷歌学术** | **Google Scholar** | `acad search --provider gscholar` | 是 | 礼貌检索 + 右侧免费 `[PDF]` 直提；遇 reCAPTCHA 立即安全挂起 |
| **国际订阅付费墙全库** | **Elsevier ScienceDirect**、**SpringerLink**、**Wiley**、**IEEE Xplore**、**SAGE**、**ASCE**、**Taylor & Francis** 等 | `geng-audit fetch-doi` 或 `acad fetch "doi:<DOI>"` | 是（支持多标签页真并发） | 自动触发高校 CARSI SAML 单点登录，并穿透 Elsevier 内嵌 PDF、Wiley `/doi/pdfdirect/`、IEEE `getPDF` iframe、SpringerLink 直链 |
| **国内学术库（下载首选）** | **中国知网**（`cnki`） | `acad search/fetch --provider cnki` | 是 | **中文原版 PDF 下载唯一首选**，覆盖核心期刊、博硕士学位论文、双向引文与精确篇名溯源 |
| **国内学术库（仅查题录）** | **万方数据**（`wanfang`） | `acad search --provider wanfang`（禁批量下载） | 是 | 支持 `作者:姓名 机构` 语法，**仅用于拉取中文篇名目录**；因多数高校万方 Shibboleth 账号存在严格下载次数上限，拿到篇名后一律切回知网下载原版 PDF |
| **国内免费开放库** | **中科院 ChinaXiv**（`cas`）、**国社科**（`ncpssd`） | `acad search --provider cas\|ncpssd\|cn-open` | 否 | 免登录直下免费 PDF |
| **公开数据与源码** | **Zenodo** / **Figshare** / **GitHub** | `geng-audit inventory` 自动摸底 | 否 | S 级首选靶点：优先抓 `.xlsx` / `.csv` / 源码仓库 |

---

## 二、校园通行证初始化与全库 Cookie 静默解锁（支持全国 800+ 高校）

```bash
# 1. 搜索并核对您的高校（支持中文全称、简称或拼音，首次自动同步全国 800+ CARSI 高校目录）
campus-auth schools "清华"

# 2. 一次登录学校官方统一身份认证（对标 gh auth login）
campus-auth login --school "<你的高校全称>"
# 登录成功后保持弹出的 Chrome 窗口最小化开启，切勿关闭！

# 3. 查看通行证激活状态与安全沙盒
campus-auth status
acad auth doctor --json

# 4. 按需一键静默解锁国内 + 国际各大数据库（自动复用校园主 SSO 会话 Cookie）
campus-auth unlock cnki
campus-auth unlock wanfang
campus-auth unlock elsevier
campus-auth unlock springer
campus-auth unlock wiley
campus-auth unlock ieee
campus-auth unlock nature

# 5. 可选：显式配置外文 Wayfinder 机构中英文名
acad auth set-inst --zh "<高校中文名>" --en "<University English Name>" --json
```

> **安全边界说明**：
> - 所有 Cookie 与登录态仅保存在你本机 `~/.scholar-bridge/campus_passports/<profile>/browser_profile`，**严禁将任何浏览器 Profile 或 Cookie 文件上传到 GitHub 或分享给他人**；
> - `AcademicDomainGuard` 在底层硬性拦截教务（`jwxt.*`）、成绩（`grade.*`）、财务（`cw.*`）、校园邮箱（`mail.*`）、一卡通（`ecard.*`）等校内隐私系统。

---

## 三、国际 SCI / 顶刊抓取全流程

### 1. OpenAlex 学者消歧与核心署名分层（严防同名污染）
```bash
# Step A：列出该校名下所有拆分 Author ID（必核对 ORCID、topics、affs 和 Top-3 代表作）
geng-audit discover "<English Name>" --inst "<University English Name or OpenAlex ID>"

# Step B：绑定确认后的多个 Author ID，自动打分分层并摸底 Zenodo / Figshare / GitHub
geng-audit inventory \
  --name "<中文名>" --en-name "<English Name>" --ids "<A1,A2,A3>" \
  --inst "<University English Name>" --aliases "<英文别名,中文名>" \
  --domain-kw "<领域关键词，逗号分隔>" --exclude-kw "<跨学科排除词>" \
  --out "./audit_workspace/<slug>"
```
> **大发文量学者分批策略**：先抓**全部带公开数据/代码的 S 级论文** + **近 5–8 年高被引一作/通讯且带密集实验/数值表的 A1 级核心期刊文（首批 20–30 篇）**，跑通初筛与红队后再按需扩抓，切忌一次性高频下载触发高校图书馆风控。

### 2. 国际全文 PDF 与 Source Data 分通道下载
1. **Nature 系列 & OA 论文（MDPI / Frontiers / arXiv / OpenAlex OA）**：
   ```bash
   acad search "<关键词>" --provider nature --year 2020-2026 --limit 10 --json
   acad fetch "nature:<DOI>" --format md --out "./audit_workspace/<slug>" --json
   acad fetch "doi:<DOI>" --format md --out "./audit_workspace/<slug>" --json

   # 若文章带 Nature/Springer 官方 Source Data (.xlsx)，一键抓取并自动跑 Excel 取证审计
   geng-audit fetch-nature-sd "<DOI>" --out "./audit_workspace/<slug>/sourcedata"
   ```
2. **高校订阅付费墙（Elsevier / Wiley / Springer / IEEE / SAGE / ASCE / T&F）**：
   ```bash
   geng-audit fetch-doi "<DOI>" "./audit_workspace/<slug>/paper_01.pdf" "elsevier"
   geng-audit fetch-doi "<DOI>" "./audit_workspace/<slug>/paper_02.pdf" "wiley"
   geng-audit fetch-doi "<DOI>" "./audit_workspace/<slug>/paper_03.pdf" "springer"
   geng-audit fetch-doi "<DOI>" "./audit_workspace/<slug>/paper_04.pdf" "ieee"
   ```
   - 底层自动处理 Elsevier 内嵌 PDF 预览、Wiley `/doi/epdf/` → `/doi/pdfdirect/`、IEEE `/stamp/stamp.jsp` iframe 提取、SpringerLink 直链，并自动输出伴随 `.md`。
   - 若某出版社因主会话过期跳回学校统一登录页，重新执行 `campus-auth login --school "<校名>"` 刷新会话后重试即可。

---

## 四、国内核心期刊与学位论文抓取（知网首选 + 万方仅查题录）

> **配额保护铁律**：高校万方 Shibboleth 账号普遍存在严格下载次数配额限制。**中文原版 PDF 下载一律首选中国知网（`cnki`）**，严禁用 `acad fetch "wanfang:..."` 批量消耗万方下载配额。

### 避坑警示：知网作者检索陷阱
`acad search "<query>" --provider cnki` 默认将 `<query>` 填入知网**“主题”检索框**，`--author` 为本地二次过滤。**切勿直接把人名当唯一主题词搜知网**（易只搜出人物新闻报道），应搭配领域高频词或精确篇名：

```bash
# 方式 A：领域高频词 + 本地 --author 过滤
acad search "<领域词>" --provider cnki --author "<中文名>" --type journal --core-only --limit 30 --json

# 方式 B：用万方拉取中文篇名清单（仅检索不消耗下载次数），再切回知网按精确篇名精准下载
acad search "作者:<中文名> <高校>" --provider wanfang --type journal --core-only --limit 30 --json
acad search "<精确中文篇名>" --provider cnki --type journal --limit 5 --json

# 方式 C：查硕博学位论文
acad search "<主题词>" --provider cnki --type thesis --limit 20 --json

# 下载原版 PDF（核查必须保留原始出版 PDF，不可只看 HTML 转换的 MD）
acad fetch "cnki:<native_id>" --format pdf --out "./audit_workspace/<slug>/cn" --json
```

> **合规红线**：遇知网滑块验证码或人机挑战立即停止重试，由用户在已打开的 Chrome 窗口手动完成确认，严禁绕过验证码。

---

## 五、多窗口并发核查防撞车规范

当同时开 **3–4 个 Agent 窗口**并行核查多个专题或学者时：

1. **零冲突满速并发阶段（不占共享浏览器）**：
   - 多个窗口同时执行 `discover` 消歧 → `inventory` 拉全量清单与开源仓库摸底 → 直下 OA 论文与 Zenodo/Figshare 数据包 → 本地 `screen` 初筛与 Python 重算 → 各自独立启动红队复核。
2. **双模式浏览器并发架构**：
   - **模式一（免重登单 Chrome 多标签页真并发，默认启用）**：`fetch-doi` 底层通过 Playwright `page.expect_popup()` 按父页 `opener` 严格隔离弹窗，多窗口可共用**同一个已登录 Chrome（`campus`，本地端口 `19222`）**并行开多标签页抓外文订阅 PDF，**0 次重复登录**。
   - **模式二（多独立 Chrome 持久化集群，适合知网/万方物理隔离并发）**：执行 `campus-auth login --profile campus-2/3/4 --school "<你的高校>"` 拉起多个独立持久化 Chrome（自动分配独立调试端口），并在对应工作目录放置 `.campus_profile` 文件写入 Profile 名；`geng-audit fetch-doi` 会自动探测并优先路由至已在线的专属 Chrome，离线时平滑回落至 `campus`。
3. **高合作作者去重分工**：
   - 若多个目标存在大量合著，约定“每人优先负责第一作者或主要通讯作者论文，共同署名论文由第一作者窗口主审、其余窗口直接引用结论”，避免重复抓取与重复消耗算力。
