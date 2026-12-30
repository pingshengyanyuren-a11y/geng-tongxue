# Synthetic Benchmark Study for Reproducibility Audit Demo

> Note: This is a **100% fictional synthetic manuscript** crafted solely to demonstrate automated table screening (`geng-audit screen`) and closed-interval verification (`verify_demo.py`). It does not correspond to any real paper or author.

## Abstract
We evaluate five synthetic baseline models on a toy regression and binary classification benchmark to illustrate closed-interval mathematical consistency checks.

## Table 1 Performance Comparison on Synthetic Test Split (N = 200)

| Model | RMSE | MAE | MSE | R2 | Precision | Recall | F1 | Min | Mean | Max |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| CleanRounding | 1.00 | 1.00 | 1.00 | 0.90 | 0.80 | 0.80 | 0.80 | 0.12 | 0.50 | 0.88 |
| DemoModel_A | 0.82 | 0.95 | 0.67 | 0.93 | 0.80 | 0.80 | 0.80 | 0.15 | 0.48 | 0.91 |
| DemoModel_B | 2.00 | 1.50 | 2.00 | 0.72 | 0.80 | 0.80 | 0.80 | 0.10 | 0.52 | 0.95 |
| DemoModel_C | 1.30 | 1.00 | 1.69 | 0.84 | 0.70 | 0.80 | 0.82 | 0.62 | 0.50 | 0.90 |
| DemoModel_Copy | 1.00 | 1.00 | 1.00 | 0.90 | 0.80 | 0.80 | 0.80 | 0.12 | 0.50 | 0.88 |

## Data Availability
Synthetic demonstration data and verification code are available at https://github.com/pingshengyanyuren-a11y/geng-tongxue.
