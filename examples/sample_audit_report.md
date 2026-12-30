# 合成示例论文核查报告示范（Demo Output）

> **说明**：本报告基于仓库内置的纯虚构合成样本 [synthetic_paper.md](./demo_audit/synthetic_paper.md) 生成，用于直观展示 `geng-audit screen` 自动化初筛 + 满幅闭区间红队复核 + 离线断言脚本 [verify_demo.py](./verify_demo.py) 的标准交付形态。

---

## 一、核心结果速览

| 统计维度 | 数量 | 说明 |
|---|---:|---|
| 核查文档数 | **1 篇** | 纯虚构合成基准示例 `synthetic_paper.md` |
| 自动化初筛标红信号 | **5 组** | 覆盖回归误差、分类调和平均、极值顺序与重复指标行 |
| **经满幅闭区间复核确认成立 L1 硬矛盾** | **4 组（+ 1 组重复行警示）** | 全部由 `verify_demo.py` 离线复跑通过（`EXIT_CODE=0`） |
| 严格排除的良性四舍五入对照 | **1 项** | `CleanRounding` 行误差完全相容，零误报 |

---

## 二、逐条 L1 核查证据（附满幅闭区间复算）

| 编号 | 定位 | 违背定理 / 依据 | 通俗说明与闭区间实算 |
|---|---|---|---|
| **L1-1** | Table 1 · `DemoModel_A` | 柯西-施瓦茨不等式（$\text{RMSE} \ge \text{MAE}$） | 印刷 `RMSE = 0.82`、上界 `0.825`，仍严格小于 `MAE = 0.95` 的下界 `0.945`，在任何真实数据集上均不可能成立。 |
| **L1-2** | Table 1 · `DemoModel_B` | Jensen 不等式（$\text{MSE} \ge \text{MAE}^2$）与 $\text{RMSE}^2 = \text{MSE}$ | 印刷 `MSE = 2.00`（上界 `2.005`），远小于 `MAE²` 下界 $1.495^2 = 2.2350$，且与 `RMSE²` 下界 $1.995^2 = 3.9800$ 严重脱节。 |
| **L1-3** | Table 1 · `DemoModel_C` | 调和平均凹函数上界（$F_1 \le \frac{2PR}{P+R}$） | 印刷 `P = 0.70`、`R = 0.80`，放满上界得最大可能 $F_1 = \frac{2\times 0.705\times 0.805}{0.705+0.805} = 0.7517$，远低于印刷 `F1 = 0.82`（下界 `0.815`）。 |
| **L1-4** | Table 1 · `DemoModel_C` | 顺序统计量边界（$\text{Min} \le \text{Mean}$） | 印刷 `Min = 0.62`（下界 `0.615`）严格大于 `Mean = 0.50`（上界 `0.505`），平均值不可能小于最小值。 |
| **核查警示** | Table 1 · `DemoModel_Copy` | 逐位重复模型指标行检测 | 与 `CleanRounding` 全部 10 列数值逐位完全一致，需核对是否排版复制粘贴错行或等价默认参数。 |

---

## 三、红队排雷记录（防误报验证）

- **已排除（正常相容）**：`CleanRounding` 行中 `RMSE = 1.00`、`MAE = 1.00`、`MSE = 1.00`，在完整闭区间 `[0.995, 1.005]` 下满足恒定绝对误差样本集合法构造，**严守零误报不立案**。

---

## 四、一键离线复现验证命令

```bash
python examples/verify_demo.py
```
预期输出：
```text
ALL_ASSERTIONS_PASSED | target=synthetic_paper.md | sha256=... | confirmed_L1=4 | false_positive_guards=1 | EXIT_CODE=0
```
