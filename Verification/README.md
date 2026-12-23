# XSEC 安全验证

`Verification/` 按验证对象组织 [XSEC](../README.md) 的测试代码、脚本和文档。当前已有的验证环境位于 [BPU-Timing-Fense/Frontend](BPU-Timing-Fense/Frontend/README.md)，用于验证香山前端分支预测单元（BPU）的状态刷新行为和 `FENCE.TIME` 指令。

## 目录概览

| 目录 | 当前内容 |
| --- | --- |
| [`BPU-Timing-Fense/Frontend/`](BPU-Timing-Fense/Frontend/) | Python 验证环境、测试用例、回归脚本和覆盖率文档 |
| `domainOS/` |  |
| `miniOS/` |  |
| `smmpt/` |  |
| `zicfilp/` |  |
| `zicfiss/` |  |



## 前端验证入口

- **BPU 刷新**　[功能点与测试映射](BPU-Timing-Fense/Frontend/docs/bpu8_current_tests.md)列出 13 组模块测试及其对应的 342 个功能点。[回归脚本](BPU-Timing-Fense/Frontend/scripts/run_bpu8_tests.py)支持按模块运行源码检查和 RTL 仿真。功能点数量表示清单规模，实际验证结果见各次回归报告。
- **FENCE.TIME**　[独立用例说明](BPU-Timing-Fense/Frontend/tests/fencetime_cases.md)列出指令译码、执行和前端刷新请求等场景，以及各自的构建要求和运行命令。这组用例单独统计。
- **验证环境**　[环境实现](BPU-Timing-Fense/Frontend/env/)包含驱动、监视器和参考模型。[测试目录](BPU-Timing-Fense/Frontend/tests/)存放 pytest 用例，[脚本目录](BPU-Timing-Fense/Frontend/scripts/)提供回归和覆盖率报告工具。

## 快速自检

在已安装 pytest 的 Python 环境中，从 `Verification/` 目录运行以下命令，检查 BPU 刷新验证中的源码规则解析和状态恢复判定逻辑。该自检无需构建 RTL。

```bash
cd BPU-Timing-Fense/Frontend
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --noconftest -q tests/test_bpu8_support_unit.py
```

运行完整回归前，请按[环境适配说明](BPU-Timing-Fense/Frontend/docs/bpu8_environment_adaptation.md)准备匹配的香山源码、功能点清单和 RTL 构建产物。部分子文档沿用原工程路径 `src/test/python/Frontend/`，在本仓库中对应 `Verification/BPU-Timing-Fense/Frontend/`。
