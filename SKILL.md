---
name: geng-tongxue
description: >-
  耿同学论文核查与可复现性交叉双审工作流（v2.0 跨高校全库通用版）。依托内置 `campus-auth`（一次登录全国 800+ CARSI 高校统一身份认证，复用本地持久化 Chrome 会话/Cookie 自动解锁全校已购中外文数据库，内置学术域名安全白名单）、`acad` CLI（覆盖中国知网 cnki、万方 wanfang、中科院 ChinaXiv cas、国社科 ncpssd、OpenAlex、Nature 主刊及子刊、Google Scholar、Semantic Scholar、arXiv、DOI 付费墙全文获取）与 `geng-audit` CLI，按【S 级公开原始数据/Excel/代码 × A1 级核心实证可复算表】精准分层，执行主审十二维零预设深挖 + 独立红队闭区间反证交叉审核，最终输出可一键离线复跑的 Python 断言脚本与标准化核查总报告。
---

# 耿同学论文核查与双引擎交叉审核工作流（耿同学 Skill v2.0）

本技能沉淀自大规模中外文核心论文核查与多轮独立红队交叉仲裁实战经验，核心架构为 **“精准选文漏斗 × 全国 800+ 高校全库 Cookie 会话复用 × 十二维零预设深挖 × 独立红队闭区间反证 × 离线可复跑 Python 断言脚本”**。

---

## 核查铁律（全程无例外）

1. **精准选文漏斗（绝不在无数据黑盒综述上浪费算力）**：
   - **S 级最高优先（必抓必重跑）**：自带公开原始 **Excel（`.xlsx`）/ Source Data / CSV / Zenodo / Figshare / GitHub 代码 / 官方补充附表（Supplementary Table）** 的论文——直接拆残留公式、测恒定平移、重跑源码、重建全行汇总；
   - **A1 级核心主力**：**第一作者 + 顶刊/一区/行业核心好期刊**，且摘要/结构命中**高危可复算特征**（ML/CV 指标表、正交/响应面/配比实验表、多指标矩阵、反演优化算法、密集拟合方程、显微/电镜多图系列）；
   - **黑盒快筛淘汰**：下载打开后若全文既无公开原始数据/代码、又无密集原始数据表/可复算指标表（纯综述、纯定性讨论、纯定性云图），**30 秒记为“无公开数据/不可外部复算（闭源 L2）”直接跳过**，把深度算力集中到真正可数学证伪的高价值标的上。
2. **原版 PDF 一票否决**：
   - 所有拟确立的 **L1 硬矛盾**必须直接基于原始出版 PDF（`pymupdf` 直读文字/字形坐标/矢量路径/内嵌图，配合 `geng-audit render-pages` 高清原页视觉核验）；绝不把 Markdown 抽取或 OCR 畸变（如 `2f` 抽成 `f2`、粗体数字缺映射）当作论文错误。
3. **满幅闭区间舍入与反例排雷**：
   - 每个数值断言必须放满末位半单位闭区间 $[x - 0.5\times 10^{-d},\; x + 0.5\times 10^{-d}]$，比值分子分母反向取端，并先尝试构造“隐藏小数共同见证”或合理单位/口径替代解释；能被善意解释证伪的一律剔除或降级。
4. **双引擎独立交叉验真与本机复跑**：
   - 高危论文必须经**独立推理会话或第二模型红队交叉审核**（详见 [redteam-falsification-and-prompt.md](./references/redteam-falsification-and-prompt.md)），并由主审**在本机亲自复跑全部 `verify_*.py` 断言脚本确认 `EXIT_CODE=0`**，绝不盲信单侧口头汇报。
5. **合规与安全隔离**：
   - **零密码存储、零验证码绕过**：绝不破解或绕过知网滑块、reCAPTCHA 或任何门禁验证；遇人机验证或会话超时立即暂停交由用户手动确认。
   - **学术域名安全沙盒**：`campus-auth` 内置 `AcademicDomainGuard`，硬性拦截高校教务、成绩、财务、邮箱、校园卡等非学术隐私系统，仅允许访问学术数据库与标准 SAML/CARSI 认证握手端点。
6. **客观中立与长任务状态落盘**：
   - **L1** 仅限定为公开出版记录中的客观数学/物理/图像矛盾，严禁在无原始实验记录前臆测主观造假动机；大批量核查每完成一阶段将进度与会话信息落盘至 `<目标目录>/HANDOFF_STATE.md`。
7. **反锚定零预设全维清查铁律（严禁路径依赖）**：
   - 绝不允许因为此前遇到过某几类高频问题（如电镜图复用、正交表算错、中英双生表等），就把新论文的核查范围窄化为“专查老毛病”。每篇论文都必须回归零预设，全覆盖**全部十二大维度**及清单之外的任何新型客观硬伤。

---

## 按需查阅的实战参考手册

执行到对应阶段时，请先读取相应参考手册：

- **Step 1–2（全国 800+ 高校全库一次登录 Cookie 复用 + 知网首选/万方防限额 + 多 Chrome 真并发避坑）**：读 [cli-acquisition-playbook.md](./references/cli-acquisition-playbook.md)
- **Step 3–4（自动化排雷与十二维零预设深挖清单）**：读 [audit-checklist-12d.md](./references/audit-checklist-12d.md)
- **Step 5（独立红队双模式交叉审核协议、八大高频误报排雷库与跨模型 Prompt 模板）**：读 [redteam-falsification-and-prompt.md](./references/redteam-falsification-and-prompt.md)
- **Step 6（终版核查总报告统一标准模板）**：读 [report-template.md](./references/report-template.md)

---

## 六步端到端精准核查 SOP

### Step 1：确认目标、工作目录与高校全库通行证
1. 明确核查对象：**单篇论文/投稿自查** 或 **目标学者/专题论文集**，建立独立工作目录（如 `./audit_workspace/<target_slug>/` 及 `cn/` 子目录）。
2. 初始化校园通行证（一次登录，中外文全库复用本地浏览器会话 Cookie）：
   ```bash
   # 查看支持高校与当前通行证状态
   campus-auth schools "<你的高校关键词>"
   campus-auth login --school "<你的高校全称>"
   campus-auth status
   acad auth doctor --json
   ```
   - 登录成功后保持弹出的 Chrome 窗口最小化开启，无需手动逐个登录各数据库。
- **完成判据**：目标目录已建立；`campus-auth status` 显示已激活且目标数据库就绪。

### Step 2：S/A1 精准分层拉单、公开原始数据直击与高质量 PDF 落盘
> 详参 [cli-acquisition-playbook.md](./references/cli-acquisition-playbook.md)。

1. **国际期刊 / SCI / 顶刊智能打分拉单（下载前先筛出 S 级原始数据 + A1 级核心实证标的）**：
   ```bash
   # 1) OpenAlex 作者消歧（必核对 ORCID、topics、affs 与代表作，严防同名污染）
   geng-audit discover "<English Name>" --inst "<高校英文名或OpenAlex ID>"

   # 2) 全量拉单 + 摘要嗅探 + 期刊档次打标 + S/A1/A2/B 精准打分 + Zenodo/Figshare/GitHub 摸底
   #    仅查第一作者可追加 --first-only
   geng-audit inventory \
     --name "<中文名>" --en-name "<English Name>" --ids "<确认后的Author IDs>" \
     --inst "<高校英文名或OpenAlex ID>" --aliases "<英文别名,中文名>" \
     --domain-kw "<领域关键词>" --exclude-kw "<跨学科排除词>" --out "./audit_workspace/<slug>"
   ```
   - **优先顺序**：
     1. **先抓全部 S 级**：先把 `open_repos_check.json` 命中的 Zenodo / Figshare / GitHub 数据包与标为 **S 级**的 Source Data / 附表全部拿下；Nature 系直接用 `geng-audit fetch-nature-sd "<DOI>" --out "./audit_workspace/<slug>/sourcedata"` 一键抓 `.xlsx` 并取证；
     2. **再覆盖 A1 级**：OA 论文走 `acad fetch "doi:<DOI>"` 或 `acad fetch "nature:<DOI>"`；高校订阅外文付费墙（Elsevier / Wiley / Springer / IEEE / SAGE / ASCE）走 `geng-audit fetch-doi "<DOI>" "<输出.pdf>" "<publisher_hint>"`；
     3. **中文核心期刊（知网下载首选 + 万方仅查题录）**：知网按精确篇名或领域词+`--author` 检索并用 `acad fetch "cnki:<native_id>" --format pdf` 保留原版 PDF；万方因多数高校 Shibboleth 账号存在严格下载配额上限，**仅用于拉取中文篇名目录，拿到篇名后切回知网下载原版 PDF**。

### Step 3：自动化批量排雷 + 全目录表格一键浓缩
```bash
# 1) 补齐 PDF->MD + 表格硬约束自动标红 + 同篇/跨篇图片 SHA-256 & dHash + Excel 残留/平移/末位卡方取证
geng-audit screen "./audit_workspace/<slug>"

# 2) 一键提取全目录论文的 Table 与 Data Availability 到单文件
geng-audit dump-tables "./audit_workspace/<slug>"
```
- **完成判据**：`batch_forensic_screen_report.json` 与 `all_tables_dump.txt` 已生成。

### Step 4：主审零信任十二维深挖 + 黑盒快筛 + 算力分层
> 详参 [audit-checklist-12d.md](./references/audit-checklist-12d.md)。

1. **S 级公开 Excel / CSV / 源码 / 官方附表 PDF**：100% 拆公式、测平移、重跑代码、重建全行汇总；
2. **A1 级文内自带原始表**（样本点、平行试件、正交表 $L_9(3^4)$、响应面/ANOVA、配比表、决策矩阵）：Python 端到端重算；
3. **A1 级 ML/CV 指标表 + 公式量纲/端点/算法仿真 + 矢量图反抽 + 显微图像去标尺局部配准 + 中英双生对照**；
4. **原页视觉核验**：疑难公式/图例/图像用 `geng-audit render-pages "<paper.pdf>" "4,9" --dpi 200` 渲染高清 PNG 肉眼复核；
5. **算力分层**：一审干净或闭源黑盒文直接归档，仅将高危候选分批（每批 3–8 篇）送 Step 5 独立红队终审。

### Step 5：独立红队交叉审核与本机断言验真
> 详参 [redteam-falsification-and-prompt.md](./references/redteam-falsification-and-prompt.md)。

- 按场景选用**模式 A（严格双盲隔离）**或**模式 B（线索靶向红队 + 跨篇持久续跑）**；
- 要求红队逐条尝试闭区间反证、单位穷举与反例构造，将能解释的误报全部写入“已排除误报”；
- 在本机独立运行 `verify_<slug>_batchN.py` 确认 `EXIT_CODE=0`。

### Step 6：按统一标准模板交付终版总报告
> 详参 [report-template.md](./references/report-template.md)。

- 交付 `<TARGET_UPPER>_FULL_AUDIT_REPORT.md`，确保统计数字严格闭环自洽、所有结论附可离线复跑脚本且措辞严格客观中立。
