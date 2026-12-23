# Frontend 验证环境教程

本文面向接手当前 XiangShan Frontend Python 验证工作的人。内容按
`2026-08-14` 的实际环境整理，命令默认在以下仓库执行：

```text
/nfs/home/liuquanchen/XiangShan
```

## 1. 先看当前基线

### 1.1 正式运行目录

| 项目 | 当前路径或状态 |
| --- | --- |
| XiangShan 仓库 | `/nfs/home/liuquanchen/XiangShan` |
| 正式 Frontend 验证环境 | `src/test/python/Frontend` |
| Python/UCAgent 虚拟环境 | `.venv-ucagent` |
| 已编译 Python DUT | `build-frontend/pylib/Frontend` |
| 生成 RTL | `build-frontend/rtl` |
| UCAgent workspace | `ucagent_frontend` |
| 当前 Git HEAD | `ce5aa3789fcc`，detached HEAD |

`ucagent_frontend/Frontend/existing_verification` 只是 UCAgent 的参考快照，不能在其中
运行 pytest，也不能从中导入 fixture 或统计本轮产物。真实执行环境始终是
`src/test/python/Frontend`。

当前 HEAD 本身不包含 `src/test/python/Frontend` 和 `ucagent_frontend`，这两个目录是从
stash 恢复出来的，所以 `git status` 会把它们显示为 untracked。不要执行会清理未跟踪
文件的 `git clean`，也不要用 reset/checkout 覆盖这些目录。正式交接前应把它们纳入明确
的提交、补丁或备份流程。

检查当前身份和工作树：

```bash
cd /nfs/home/liuquanchen/XiangShan
git rev-parse --short=12 HEAD
git status --short -- src/test/python/Frontend ucagent_frontend
```

### 1.2 当前测试规模

当前 `pytest --collect-only` 能收集到 121 个 node：

- 67 个 Python 环境、模型和 checker 单元测试。
- 54 个真实 DUT node，其中 `test_bin_trace` 还需要 bin-trace pipeline 环境变量。
- 共 18 个 `test_*.py` 文件。

| 测试文件 | node 数 | 主要内容 |
| --- | ---: | --- |
| `test_api_unit.py` | 2 | API 参数和 trace 控制 |
| `test_backend_agent_unit.py` | 1 | backend agent |
| `test_backend_model_unit.py` | 32 | BackendModel、FTQ、redirect 等契约 |
| `test_change_guard_unit.py` | 2 | 正式目录修改保护 |
| `test_frontend_env_unit.py` | 3 | FrontendEnv |
| `test_ifu_uvm_like_unit.py` | 2 | IFU reference/checker |
| `test_layout_import_compat.py` | 2 | 目录和导入兼容性 |
| `test_monitor_unit.py` | 11 | monitor、CFVec、redirect 检查 |
| `test_nemu_trace_converter.py` | 1 | NEMU log 转换 |
| `test_page_table_model_unit.py` | 2 | 页表/PTW 模型 |
| `test_sequence_unit.py` | 9 | sequence 和 Golden Trace 控制 |
| `test_bin_trace_dut.py` | 1 | NEMU Golden Trace 对比入口 |
| `test_bpu_context_flush.py` | 2 | BPU context flush |
| `test_bpu_coverage_closure.py` | 7 | BPU 覆盖率闭环场景 |
| `test_functional_coverage_baremode.py` | 11 | bare-mode 功能覆盖率场景 |
| `test_functional_coverage_pilot.py` | 2 | pilot 功能覆盖率场景 |
| `test_instr_uncache_port_boundaries.py` | 25 | uncache/PBMT/异常/反压边界 |
| `test_multi_branch.py` | 6 | 跳转、多分支、多 CFI、长循环 |

实时查看清单，不要依赖上表长期不变：

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
pytest --collect-only -q src/test/python/Frontend/tests
```

## 2. 一分钟环境检查

```bash
cd /nfs/home/liuquanchen/XiangShan
export PATH="$PWD/.venv-ucagent/bin:$PATH"

python --version
pytest --version
test -f build-frontend/pylib/Frontend/signals.json
test -d build-frontend/rtl
PYTHONPATH="$PWD/src/test/python/Frontend:$PWD/build-frontend/pylib" \
python -c 'from Frontend import DUTFrontend; print(DUTFrontend)'
```

如果编译 DUT 不存在，fixture 会提示执行构建。构建命令是：

```bash
cd /nfs/home/liuquanchen/XiangShan
make -B frontend
```

这是耗时构建，不需要在每次 pytest 前执行。测试期间只要复用当前
`build-frontend/pylib/Frontend` 即可。

## 3. 理解最常用的目录

```text
src/test/python/Frontend/
├── Frontend_api.py             # 稳定 API facade
├── Frontend_env.py             # 稳定环境 facade
├── env/                        # fixture、agent、monitor、model、sequence、funcov
├── tests/                      # 正式 pytest 用例
├── tests/asm_cases/            # bare-mode 汇编场景
├── scripts/                    # 回归、bin trace、覆盖率、波形脚本
├── tools/                      # NEMU trace 和 DUT bin 驱动工具
├── logs/                       # 批量 pytest 总日志
└── data/
    ├── YYYYMMDD/               # .fst、.dat、单测例 .log
    └── funcov/                 # 每个 DUT 用例的功能覆盖率 JSON/CSV
```

推荐先读：

1. `README.md`
2. `env/fixtures.py`
3. `env/frontend_env.py`
4. `env/backend_model.py`
5. `env/monitors/frontend_monitor.py`
6. 要运行的具体 `tests/test_*.py`

## 4. 跑测试

### 4.1 跑一个单元测试

单元测试不需要 `TB_ENABLE_DUT_TESTS=1`：

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
src/test/python/Frontend/tests/test_sequence_unit.py::test_run_until_golden_trace_complete_passes_at_target_cursor
```

脚本自动配置 `PYTHONPATH`，禁用 `pytest-rerunfailures`，在终端打印日志，并把完整输出
保存到 `src/test/python/Frontend/logs/pytest_<时间>.log`。

### 4.2 跑一个真实 DUT 测例

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=1 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
src/test/python/Frontend/tests/test_multi_branch.py::test_jal_forward_jump_observes_target_pc
```

真实 DUT 测试必须设置 `TB_ENABLE_DUT_TESTS=1`。不设置时，这些测试会被 pytest skip，
不能把 skip 当成验证通过。

参数化 nodeid 中有 `[`、`]` 时要用单引号包住，例如：

```bash
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=1 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
'src/test/python/Frontend/tests/test_bpu_coverage_closure.py::test_bpu_deterministic_random_cfg[324508639]'
```

### 4.3 跑一个文件或多个目标

一个文件：

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=1 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
src/test/python/Frontend/tests/test_multi_branch.py
```

多个目标可依次放在脚本后面：

```bash
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=1 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
src/test/python/Frontend/tests/test_bpu_context_flush.py \
src/test/python/Frontend/tests/test_multi_branch.py
```

### 4.4 跑完整回归

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=1 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh
```

当前机器上最近一次完整回归耗时约 3 小时 18 分钟。`test_bin_trace` 需要
`TB_BIN_TRACE_PIPELINE=1`、bin 和 Golden Trace，所以普通完整回归中它会 skip。

### 4.5 推荐的可追溯运行方式

默认 fixture 按日期写产物；同一天重复跑同名 testcase 会覆盖同名文件。正式回归最好为
每轮指定唯一目录，同时生成 JUnit：

```bash
cd /nfs/home/liuquanchen/XiangShan
export PATH="$PWD/.venv-ucagent/bin:$PATH"

RUN_ID="frontend_$(date +%Y%m%d_%H%M%S)"
RUN_DIR="$PWD/frontend_runs/$RUN_ID"
mkdir -p "$RUN_DIR"/{coverage,waveforms,case_logs,reports}

TB_ENABLE_DUT_TESTS=1 \
TB_BACKEND_RANDOM_SEED=20260814 \
TB_COVERAGE_DIR="$RUN_DIR/coverage" \
TB_WAVEFORM_DIR="$RUN_DIR/waveforms" \
TB_CASE_LOG_PATH="$RUN_DIR/case_logs/{tc}.log" \
TB_REG_LOG_FILE="$RUN_DIR/reports/pytest.log" \
src/test/python/Frontend/scripts/run_pytest_with_log.sh \
src/test/python/Frontend/tests \
--junitxml="$RUN_DIR/reports/pytest.xml"
```

注意：功能覆盖率 JSON 仍由正式 fixture 写入
`src/test/python/Frontend/data/funcov`，但 JSON 内的 `line_coverage_path` 会指向本轮
`$RUN_DIR/coverage`。后续必须按这个路径筛选本轮 JSON。共享 funcov 目录中的同名 JSON
也会被下一次同名 testcase 覆盖，因此完整回归结束后应立即执行第 6.2 节的筛选汇总，
并在再次运行相同 nodeid 前归档本轮匹配的 funcov 文件。

### 4.6 只跑 Python 契约、不跑真实 DUT

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_ENABLE_DUT_TESTS=0 \
src/test/python/Frontend/scripts/run_pytest_with_log.sh
```

这会收集全部测试，运行 67 个单元测试，并 skip 真实 DUT node。适合先确认环境和模型
契约，没有形成 DUT 功能结论。

## 5. 查看测试结果和失败证据

### 5.1 找本轮总日志

```bash
cd /nfs/home/liuquanchen/XiangShan
LOG=$(ls -1t src/test/python/Frontend/logs/pytest_*.log | head -1)
echo "$LOG"
tail -100 "$LOG"
```

只看 pytest 的最终失败和统计：

```bash
rg -n 'short test summary|^FAILED |^ERROR |[0-9]+ failed|[0-9]+ passed' "$LOG" | tail -50
```

不要仅对整份日志搜索 `ERROR` 后就认定 testcase 失败。一些 unit test 会故意触发并验证
错误日志；最终结论以 pytest 末尾 `short test summary`、traceback 和退出码为准。

### 5.2 找单测例产物

默认真实 DUT 产物位于当天目录：

```bash
DATE=$(date +%Y%m%d)
find "src/test/python/Frontend/data/$DATE" -maxdepth 1 -type f | sort
```

每个 DUT testcase 通常生成：

- `<testcase>.log`：该 testcase 的 env/monitor/model 日志。
- `<testcase>.fst`：波形。
- `<testcase>.dat`：Verilator RTL 代码覆盖率原始数据。
- `data/funcov/<testcase>.funcov.json`：功能覆盖率机器可读结果。
- `data/funcov/<testcase>.funcov.summary.csv`：按 coverage group 的摘要。
- `data/funcov/<testcase>.funcov.unhit.csv`：未命中 bin。

查看某个用例：

```bash
CASE=test_baremode_seq_icache_basic_pilot
DATE=20260813

tail -100 "src/test/python/Frontend/data/$DATE/$CASE.log"
column -s, -t < "src/test/python/Frontend/data/funcov/$CASE.funcov.summary.csv" | less -S
column -s, -t < "src/test/python/Frontend/data/funcov/$CASE.funcov.unhit.csv" | less -S
```

当前环境没有把 GTKWave/Verdi 放进 `PATH`。`.fst` 可以在已安装 GTKWave 的图形环境中
打开；若团队环境同时提供 `fst2vcd`、`VERDI_HOME/bin/vcd2fsdb`，也可尝试：

```bash
src/test/python/Frontend/scripts/fst_to_fsdb.sh input.fst output.fsdb
```

### 5.3 当前最近一次完整回归快照

总日志：

```text
src/test/python/Frontend/logs/pytest_20260813_125028.log
```

结果：

```text
1 failed, 119 passed, 1 skipped in 11893.22s
```

失败 nodeid：

```text
test_functional_coverage_baremode.py::test_baremode_seq_icache_basic_pilot
```

失败断言是 `ftq_queue_state::empty` 没有命中，位置在
`tests/test_functional_coverage_baremode.py:130`。这是一项功能覆盖率 bin 断言失败，
不是 DUT crash。对应证据：

```text
src/test/python/Frontend/data/20260813/test_baremode_seq_icache_basic_pilot.{log,fst,dat}
src/test/python/Frontend/data/funcov/test_baremode_seq_icache_basic_pilot.funcov.{json,summary.csv,unhit.csv}
```

skip 的是 `test_bin_trace_dut.py::test_bin_trace`，原因是普通回归没有设置
`TB_BIN_TRACE_PIPELINE=1`。

## 6. 功能覆盖率

### 6.1 单个 testcase

直接查看该 testcase 的 `funcov.summary.csv` 和 `funcov.unhit.csv`。JSON 中同时记录
definitions、hit counts、错误和对应 `.dat` 路径。

### 6.2 合并一轮完整回归

不能直接合并 `data/funcov/*.json`，因为目录中混有多个历史日期。现有
`summarize_funcov.py` 会只接收 `line_coverage_path` 属于指定覆盖率目录且 `.dat` 仍存在的
JSON。

以 `20260813` 回归为例：

```bash
cd /nfs/home/liuquanchen/XiangShan
RUN_DIR="$PWD/ucagent_frontend/manual_coverage_20260813"
mkdir -p "$RUN_DIR/reports"

.venv-ucagent/bin/python \
ucagent_frontend/tools/summarize_funcov.py "$RUN_DIR" \
--funcov-dir src/test/python/Frontend/data/funcov \
--coverage-dir src/test/python/Frontend/data/20260813
```

输出文件：

```text
ucagent_frontend/manual_coverage_20260813/reports/funcov_current_run_summary.txt
ucagent_frontend/manual_coverage_20260813/reports/funcov_current_run_details.json
```

当前 `20260813` 数据应得到：

```text
ARTIFACT_COUNT=53
HIT_UNIQUE_BINS=57
TOTAL_UNIQUE_BINS=176
UNION_COVERAGE_PCT=32.39
UNHIT_UNIQUE_BINS=119
```

覆盖率命中只表示事件出现，不等于功能 checker 通过。例如最近回归仍有一个覆盖率 bin
断言失败，因此不能因为 union coverage 有数值就把整轮写成 PASS。

## 7. RTL 代码覆盖率

### 7.1 Raw 文本报告

```bash
cd /nfs/home/liuquanchen/XiangShan
.venv-ucagent/bin/python \
src/test/python/Frontend/scripts/report_raw_code_coverage.py \
--data-dir src/test/python/Frontend/data/20260813
```

脚本会去重并合并指定目录直属的 `.dat`，输出：

- 全部和 `.sv only` 的 line/branch/expr/toggle。
- `bpu`、`ftq`、`icache`、`itlb`、`ibuffer` 等 scope。
- 低覆盖模块。

53 个 `.dat` 较大，命令需要一定内存和时间。当前 `20260813` 的 `.sv only` 结果是：

| 类型 | Hit/Total | 覆盖率 |
| --- | ---: | ---: |
| line | 11164/26069 | 42.82% |
| branch | 18495/31620 | 58.49% |
| expr | 27210/45516 | 59.78% |
| toggle | 397426/951264 | 41.78% |

这些是 Verilator raw coverage point 口径，不要和 LCOV 的“唯一源码行”分母混用。

### 7.2 生成不依赖 genhtml 的源码行明细页面

当前 `/usr/local/bin/verilator_coverage` 可用，可以先生成 LCOV info，再用 UCAgent workspace
内的工具生成 BPU 源码行页面：

```bash
cd /nfs/home/liuquanchen/XiangShan
RUN_DIR="$PWD/ucagent_frontend/manual_coverage_20260813"
mkdir -p "$RUN_DIR/reports"

verilator_coverage --filter-type line \
--write-info "$RUN_DIR/reports/merged_line_coverage.info" \
src/test/python/Frontend/data/20260813/*.dat

.venv-ucagent/bin/python \
ucagent_frontend/tools/generate_bpu_line_dashboard.py "$RUN_DIR"
```

页面和机器可读明细是：

```text
ucagent_frontend/manual_coverage_20260813/reports/bpu_line_coverage_details.html
ucagent_frontend/manual_coverage_20260813/reports/bpu_line_coverage_details.json
```

### 7.3 标准 genhtml 页面当前受阻

仓库有脚本：

```bash
src/test/python/Frontend/scripts/gen_coverage_html.sh \
src/test/python/Frontend/data/20260813
```

但在 `2026-08-14` 的当前环境中，`genhtml` 不在默认 `PATH`；
`/nfs/home/liuquanchen/tools/lcov-current/bin/genhtml` 缺少 Perl `DateTime.pm`，而
`lcov-1.16` 又不支持脚本使用的 `--filter`、`--exclude` 参数。因此在依赖修复前，标准
`coverage.genhtml/index.html` 是 BLOCKED，不能声称已经生成。raw 报告和上面的自定义
BPU 行覆盖率页面仍是有效、彼此独立的证据。

## 8. Bin Trace 和汇编批量脚本

### 8.1 标准 bin-trace 命令

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_NEMU_EXEC=/path/to/riscv64-nemu-interpreter \
src/test/python/Frontend/scripts/run_bin_trace_pipeline.sh \
ready-to-run/flash_recursion_test.bin
```

流程是 `bin -> NEMU log -> Golden Trace JSONL -> 真实 DUT pytest`。脚本会自动设置
`TB_BIN_TRACE_PIPELINE=1`。

当前 `ready-to-run` 只有 `riscv64-nemu-interpreter-*-so` 共享库，没有满足
`-b <bin> -l <log>` 命令行契约的 NEMU 可执行文件。因此必须用 `TB_NEMU_EXEC` 指向真实
CLI。不要把 `*-so` 重命名、加执行权限或软链成 CLI。

### 8.2 bare-mode 汇编 suite

查看脚本内置的 9 个场景：

```bash
src/test/python/Frontend/scripts/run_baremode_asm_suite.sh --list
```

具备 RISC-V 编译器和 NEMU CLI 后运行全部场景：

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
TB_NEMU_EXEC=/path/to/riscv64-nemu-interpreter \
src/test/python/Frontend/scripts/run_baremode_asm_suite.sh
```

只跑一个 `.S`：

```bash
TB_NEMU_EXEC=/path/to/riscv64-nemu-interpreter \
src/test/python/Frontend/scripts/run_baremode_asm_bin_trace.sh \
src/test/python/Frontend/tests/asm_cases/fe_baremode_seq_icache_basic.S
```

## 9. 用 UCAgent 协同验证

UCAgent 的角色是按门禁组织真实命令、保存证据、分析失败并生成报告。真正执行测试的仍然
是正式 `src/test/python/Frontend` pytest 环境。单个 testcase 的快速调试直接用第 4 节
命令更高效；完整门禁、覆盖率汇总和报告交给 UCAgent。

### 9.1 从头跑一次新的正式 UCAgent 流程

每次都使用新 output，不要把 July 的历史 workspace 状态当成本轮证据：

```bash
cd /nfs/home/liuquanchen/XiangShan/ucagent_frontend

RUN_ID="frontend_bpu_$(date +%Y%m%d_%H%M%S)"
../.venv-ucagent/bin/ucagent . Frontend \
--output "$RUN_ID" \
--config config/frontend_bpu_dut_verification.yaml \
--backend langchain \
--use-skill \
--extra-skill-path skills \
--no-history \
-s -hm --tui
```

若 `$RUN_ID` 对应目录已经存在，换一个新名字，不要在旧 run 上追加本轮证据。

在 UCAgent 的初始输入中明确写：

```text
从 stage 0 开始执行新的正式 Frontend BPU 验证。真实 pytest 只使用
../src/test/python/Frontend，禁止运行 Frontend/existing_verification。所有真实 DUT 命令
设置 TB_ENABLE_DUT_TESTS=1；记录 nodeid、seed、返回码、JUnit、总日志、case log、FST、
DAT 和 funcov。失败保持 FAIL 并按环境、测试、DUT、UNRESOLVED 分类；覆盖率命中不替代
checker。当前 NEMU CLI 和 genhtml 若仍不可用，分别报告 BLOCKED，不得伪造产物。
```

这套配置有 8 个零基 stage：预检、L0 环境门禁、L1 DUT smoke、定向 BPU、NEMU
bin-trace、预测器配置矩阵、覆盖率、最终报告。全流程可能再次运行真实 DUT，耗时应按小时
估计。

### 9.2 让 UCAgent 只分析 `20260813` 已完成回归并生成页面

这种模式不重跑 pytest，从 stage index 6（coverage collection）开始：

```bash
cd /nfs/home/liuquanchen/XiangShan/ucagent_frontend

../.venv-ucagent/bin/ucagent . Frontend \
--output coverage_20260813 \
--config config/frontend_bpu_dut_verification.yaml \
--backend langchain \
--use-skill \
--extra-skill-path skills \
--no-history \
--force-stage-index 6 \
-s -hm --tui
```

`coverage_20260813` 若已经存在，也应改用新的 output 名称，并同步修改后续查看路径。

初始输入使用以下约束：

```text
本任务只消费已经完成的 20260813 Frontend 全回归，不要重跑 pytest。

1. pytest 总日志只用 ../src/test/python/Frontend/logs/pytest_20260813_125028.log。
2. RTL coverage 只用 ../src/test/python/Frontend/data/20260813 直属的 53 个 .dat。
3. 功能覆盖率从 ../src/test/python/Frontend/data/funcov 读取，但只接受
   line_coverage_path 的父目录等于 ../src/test/python/Frontend/data/20260813 且对应 .dat
   存在的 JSON；禁止混入历史日期。
4. 记录回归结论 1 failed / 119 passed / 1 skipped，失败为
   test_functional_coverage_baremode.py::test_baremode_seq_icache_basic_pilot，并保留
   ftq_queue_state::empty 未命中的原始 traceback。
5. 生成 raw_code_coverage.txt、funcov_current_run_summary.txt、
   funcov_current_run_details.json、BPU_coverage_report.md、failure_triage.json 和最终中文报告。
6. 生成 reports/verification_dashboard.html、
   reports/full_regression_coverage_dashboard.html、
   reports/bpu_line_coverage_details.html 和对应 JSON。
7. 页面应显示 funcov 57/176=32.39%，以及 RTL .sv line 42.82%、branch 58.49%、
   expr 59.78%、toggle 41.78%。标准 genhtml 缺依赖时明确标记 BLOCKED，但继续生成自定义页面。
```

完成后检查：

```bash
cd /nfs/home/liuquanchen/XiangShan/ucagent_frontend
find coverage_20260813/reports -maxdepth 1 -type f -size +0c -printf '%f\n' | sort
```

### 9.3 查看 UCAgent 可视化页面

```bash
cd /nfs/home/liuquanchen/XiangShan/ucagent_frontend/coverage_20260813/reports
python3 -m http.server 8000 --bind 127.0.0.1
```

本机浏览器访问：

```text
http://127.0.0.1:8000/verification_dashboard.html
http://127.0.0.1:8000/full_regression_coverage_dashboard.html
http://127.0.0.1:8000/bpu_line_coverage_details.html
```

如果通过 SSH 登录服务器，在本地建立端口转发后再打开页面：

```bash
ssh -L 8000:127.0.0.1:8000 <user>@<server>
```

## 10. 现有脚本速查

| 脚本 | 用途 |
| --- | --- |
| `scripts/run_pytest_with_log.sh` | 单测例、单文件、批量和全回归统一入口 |
| `scripts/report_raw_code_coverage.py` | 合并 `.dat` 并打印 raw RTL 覆盖率 |
| `scripts/gen_coverage_html.sh` | 生成标准 genhtml；当前依赖受阻 |
| `scripts/run_bin_trace_pipeline.sh` | bin、NEMU Golden Trace、DUT 的完整 pipeline |
| `scripts/run_baremode_asm_bin_trace.sh` | 单个 bare-mode `.S` 的编译和 bin trace |
| `scripts/run_baremode_asm_suite.sh` | 9 个 bare-mode 汇编场景批量运行 |
| `scripts/asm_to_jsonl.sh` | 汇编生成 bin 和 Golden Trace JSONL |
| `scripts/fst_to_fsdb.sh` | FST 转 FSDB |
| `scripts/run_web_console.sh` | Frontend Web UI 服务；不是 pytest 主入口 |

## 11. 常见问题和交接纪律

1. DUT 测试全部 skip：检查是否设置了 `TB_ENABLE_DUT_TESTS=1`。
2. `test_bin_trace` skip：必须通过 `run_bin_trace_pipeline.sh` 提供 bin/trace 和
   `TB_BIN_TRACE_PIPELINE=1`。
3. Python 找不到 `Frontend`：使用 `.venv-ucagent`，优先走
   `run_pytest_with_log.sh`；不要从 `existing_verification` 运行。
4. 找不到本轮产物：先从总日志 setup 段找 `waveform=... coverage=... case_log=...`。
5. 功能覆盖率虚高：通常是误合并历史 `data/funcov`；必须按 JSON 中的 `.dat` 父目录过滤。
6. HTML 不存在：先区分 raw coverage、UCAgent 自定义页面和标准 genhtml；三者不是同一
   产物，当前只有标准 genhtml 依赖受阻。
7. 覆盖率高不代表功能正确：A（架构流）、F（预测功能）、P（性能）和 coverage 分开
   下结论；不可观测内部行为写 `NOT_OBSERVABLE`。
8. 发现失败时，先固定 commit/build/seed/nodeid 复现，再检查 fixture、reset/clock、API、
   BackendModel、monitor、NEMU 输入、timeout 和 artifact 完整性，最后才判断 DUT 根因。
9. 不要通过删除断言、增加 skip、开启 rerun 或混入旧产物来获得绿色结果。
10. 当前正式 Frontend 和 UCAgent 目录仍是 untracked；任何清理、切分支或迁移前先保护
    这两个目录。

## 12. 接手后的推荐日常流程

1. 记录 `git rev-parse HEAD`、`git status`、DUT build 时间和 seed。
2. `pytest --collect-only` 固化本轮 manifest。
3. 先跑 67 个环境契约测试。
4. 用已知 smoke node 跑真实 DUT。
5. 跑改动相关的单文件/子集，确认日志、波形、funcov 和 `.dat` 都存在。
6. 再跑完整回归并保存总日志和 JUnit。
7. 按本轮 coverage 目录过滤功能覆盖率，独立计算 RTL raw coverage。
8. 对每个 failure 做 triage，不把 coverage 或性能当功能 checker。
9. 用新的 UCAgent output 汇总证据、生成中文报告和可视化页面。
10. 交接时同时给出命令、commit/build、seed、结果计数、失败 nodeid 和所有产物路径。
