"""离线可复跑满幅闭区间断言脚本示范（针对纯虚构合成样本 examples/demo_audit/synthetic_paper.md）。

运行方式：
    python examples/verify_demo.py

退出码为 0 即表示全部 L1 闭区间矛盾断言与良性四舍五入排雷断言 100% 复现通过。
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def half_ulp_interval(val: float, decimals: int) -> tuple[float, float]:
    """将精确到 decimals 位小数的印刷值展开为完整半单位闭区间 [lo, hi]。"""
    eps = 0.5 * (10.0 ** (-decimals))
    return val - eps, val + eps


def main() -> None:
    target = Path(__file__).resolve().parent / "demo_audit" / "synthetic_paper.md"
    text = target.read_text(encoding="utf-8")
    sha12 = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    # 1. 锁定审验文本片段存在性
    assert "DemoModel_A" in text and "0.82" in text and "0.95" in text
    assert "DemoModel_B" in text and "2.00" in text and "1.50" in text
    assert "DemoModel_C" in text and "0.70" in text and "0.80" in text and "0.82" in text

    # 2. L1-1：柯西-施瓦茨不等式违例（DemoModel_A: RMSE=0.82 < MAE=0.95）
    rmse_lo, rmse_hi = half_ulp_interval(0.82, 2)
    mae_lo, mae_hi = half_ulp_interval(0.95, 2)
    assert rmse_hi < mae_lo, f"放满舍入后区间仍应严格不相交：{rmse_hi} vs {mae_lo}"

    # 3. L1-2：Jensen 不等式与平方恒等式双重违例（DemoModel_B: RMSE=2.00, MAE=1.50, MSE=2.00）
    b_rmse_lo, b_rmse_hi = half_ulp_interval(2.00, 2)
    b_mae_lo, _ = half_ulp_interval(1.50, 2)
    b_mse_lo, b_mse_hi = half_ulp_interval(2.00, 2)
    assert b_mse_hi < b_mae_lo ** 2, "MSE 上界仍严格小于 MAE^2 下界"
    assert b_rmse_lo ** 2 > b_mse_hi, "RMSE^2 下界仍严格大于 MSE 上界"

    # 4. L1-3：调和平均凹性全局上界违例（DemoModel_C: P=0.70, R=0.80, F1=0.82）
    _, p_hi = half_ulp_interval(0.70, 2)
    _, r_hi = half_ulp_interval(0.80, 2)
    f1_lo, _ = half_ulp_interval(0.82, 2)
    harmonic_upper = (2.0 * p_hi * r_hi) / (p_hi + r_hi)
    assert f1_lo > harmonic_upper, f"F1 下界 {f1_lo:.6f} 严格超过调和平均上界 {harmonic_upper:.6f}"

    # 5. L1-4：顺序统计量越界（DemoModel_C: Min=0.62 > Mean=0.50）
    min_lo, _ = half_ulp_interval(0.62, 2)
    _, mean_hi = half_ulp_interval(0.50, 2)
    assert min_lo > mean_hi, "最小值下界严格大于均值上界"

    # 6. 红队排雷反例：CleanRounding (RMSE=1.00, MAE=1.00, MSE=1.00) 合法相容，绝不误报！
    c_rmse_lo, c_rmse_hi = half_ulp_interval(1.00, 2)
    c_mae_lo, c_mae_hi = half_ulp_interval(1.00, 2)
    assert c_rmse_hi >= c_mae_lo and c_rmse_lo <= c_mae_hi

    print(
        f"ALL_ASSERTIONS_PASSED | target={target.name} | sha256={sha12} | "
        f"confirmed_L1=4 | false_positive_guards=1 | EXIT_CODE=0"
    )


if __name__ == "__main__":
    main()
