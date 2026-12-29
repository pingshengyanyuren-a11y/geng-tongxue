# 贡献指南

欢迎参与完善 **`geng-tongxue`** 的全国高校 CARSI 适配、自动化数学一致性规则与多源文献解析能力！

## 开发环境

```bash
git clone https://github.com/pingshengyanyuren-a11y/geng-tongxue.git
cd geng-tongxue
uv sync --extra dev
uv run pytest -v
uv run ruff check src tests
```

## 贡献规范

1. **严禁提交敏感数据与凭证**：请勿提交任何真实浏览器 Profile、Cookie、学号密码、本地绝对路径或有版权保护的论文 PDF；所有单元测试均使用纯合成样本构造。
2. **严禁提交验证码/门禁绕过逻辑**：本仓库恪守零密码存储、零验证码绕过与 `AcademicDomainGuard` 学术白名单沙盒原则。
3. **数学严谨与防误报优先**：新增自动化表格或 Excel 核查规则时，必须同时覆盖正例（真实违规）与反例（正常四舍五入/边界容差）单元测试。
4. **保持客观中立**：Issue 与 PR 讨论仅聚焦技术、数学与可复现性方法论，不对具体个人作无证据定性。
