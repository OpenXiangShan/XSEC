# XSEC 安全验证

`Verification/` 按验证对象组织 [XSEC](../README.md) 的测试代码、脚本和文档。[前端验证环境](BPU-Timing-Fense/Frontend/README.md)用于验证香山分支预测单元（BPU）的状态刷新行为和 `FENCE.TIME` 指令。[miniOS](#minios-系统级验证) 提供轻量级 RISC-V 内核和用户态测试程序，用于系统级验证。

## 目录概览

| 目录 | 当前内容 |
| --- | --- |
| [`BPU-Timing-Fense/Frontend/`](BPU-Timing-Fense/Frontend/) | Python 验证环境、测试用例、回归脚本和覆盖率文档 |
| `domainOS/` |  |
| `miniOS/` | RV64 内核、文件系统镜像构建工具和用户态回归测试 |
| `smmpt/` |  |
| `zicfilp/` |  |
| `zicfiss/` |  |

## 前端验证入口

- **BPU 刷新**　[功能点与测试映射](BPU-Timing-Fense/Frontend/docs/bpu8_current_tests.md)列出 13 组模块测试及其对应的 342 个功能点。[回归脚本](BPU-Timing-Fense/Frontend/scripts/run_bpu8_tests.py)支持按模块运行源码检查和 RTL 仿真。功能点数量表示清单规模，实际验证结果见各次回归报告。
- **FENCE.TIME**　[独立用例说明](BPU-Timing-Fense/Frontend/tests/fencetime_cases.md)列出指令译码、执行和前端刷新请求等场景，以及各自的构建要求和运行命令。这组用例单独统计。
- **验证环境**　[环境实现](BPU-Timing-Fense/Frontend/env/)包含驱动、监视器和参考模型。[测试目录](BPU-Timing-Fense/Frontend/tests/)存放 pytest 用例，[脚本目录](BPU-Timing-Fense/Frontend/scripts/)提供回归和覆盖率报告工具。

### 前端快速自检

在已安装 pytest 的 Python 环境中，从 `Verification/` 目录运行以下命令，检查 BPU 刷新验证中的源码规则解析和状态恢复判定逻辑。该自检无需构建 RTL。

```bash
cd BPU-Timing-Fense/Frontend
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --noconftest -q tests/test_bpu8_support_unit.py
```

运行完整回归前，请按[环境适配说明](BPU-Timing-Fense/Frontend/docs/bpu8_environment_adaptation.md)准备匹配的香山源码、功能点清单和 RTL 构建产物。部分子文档沿用原工程路径 `src/test/python/Frontend/`，在本仓库中对应 `Verification/BPU-Timing-Fense/Frontend/`。

## miniOS 系统级验证

miniOS 可在香山、NEMU、Spike 和 QEMU 上运行。用户态测试通过 `fork`、`exec`、`mmap` 等系统调用检查进程管理、虚拟内存、文件系统、管道和多核并发行为。`user/isatest/` 还提供整数运算、访存、原子操作和浮点指令测试。

### 在 Spike 上运行回归

以下示例需要在 `Verification/miniOS/minios/` 下备好 miniOS 源码，并将 Spike、宿主机 C 编译器和 RISC-V 交叉工具链加入 `PATH`。从 `Verification/` 目录运行以下命令，默认使用 4 个核和 Sv39 分页。

```bash
make -C miniOS/minios spike SPIKE=spike TOOLPREFIX=riscv64-linux-gnu- \
  CC="riscv64-linux-gnu-gcc -no-pie"
```

看到 miniOS 的 `$` 提示符后，输入 `runall`。测试程序会逐项核对退出状态，全部符合预期时输出 `runall: PASS`。也可以输入 `mmaptest` 或 `pipetest` 单独运行一项测试。
