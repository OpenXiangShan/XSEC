运行选定模块的刷新功能测试：

```bash
cd /nfs/home/zhoudongdong/yangzengtao/XiangShan
ONLY_MODULE=mbtb \
bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh
```

`ONLY_MODULE` 支持全部 13 个值：`bpu abtb ubtb mbtb ras uras tage utage ittage phr commonhr sc fencetime`。对应 `tests/test_<module>_functions.py` 和 `XiangShan-BPU/function-list/<module>.md`；编号前缀通常为模块名大写，`commonhr` 使用 `CHR`，`fencetime` 使用 `FTIME`。FENCE.TIME campaign 同时收集 `test_fencetime_source_contracts.py`，其 40 个活动功能点和动态/静态证据均纳入同一报告。未设置时保留原默认 `phr`；未知值直接报错。

验收范围是当前开启刷新的模块功能，不要求 `HasBpuFlush=false` 对照编译或综合时序。uBTB 的 fast、normal、carry 是实际功能配置，各自固定 `HasBpuFlush=true`。静态 baseline 仅用于产生独立差分诊断，不执行基线 DUT。

默认将 `BPU_SOURCE_ROOT` 指向 `XiangShan-rtl-refresh`，`BUILD` 指向该源码树下的 `build-bpu-flush`（RTL 在 `build-bpu-flush/rtl`，构建配置为 `BPUFlushDefaultOnConfig`）。uRAS 也直接复用该构建的 `Bpu.sv`，不再在结果目录中临时生成 RTL。

FENCE.TIME 运行固定要求 `HasBpuFlush=true`。脚本会校验模块 RTL build-info/manifest，并为 Frontend 集成检查 Frontend observation build 的源码根、RTL 根、配置及库哈希均与当前选定构建匹配。VCS 下默认 Frontend 构建为 `$BPU_SOURCE_ROOT/build-bpu-flush-observe-vcs`；也可显式传入匹配的 `FRONTEND_BUILD`。FENCE.TIME 的修改同时涉及 backend 和 Frontend，运行器跳过单一 Frontend top 的静态差分快照，模块报告仍保留本轮真实模块及 Frontend 动态证据。

可覆盖原有构建参数：

```bash
ONLY_MODULE=ubtb \
BASELINE_BUILD=/nfs/home/zhoudongdong/yangzengtao/XiangShan-bpu-flush-baseline-ff4720/build-frontend \
BUILD=/nfs/home/zhoudongdong/yangzengtao/XiangShan-rtl-refresh/build-bpu-flush \
BPU_SOURCE_ROOT=/nfs/home/zhoudongdong/yangzengtao/XiangShan-rtl-refresh \
RUN=/absolute/path/to/new_empty_run \
bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh
```

运行器启用 `TB_ENABLE_DUT_TESTS`、`TB_ENABLE_BPU_COMPONENT_TESTS`、覆盖率和 FST，将 `TB_BPU_SOURCE_ROOT` 与 `TB_UBTB_SOURCE_ROOT` 同时绑定到选定源码。`PYTHON` 可指定运行解释器，收集、测试和报告使用同一个解释器。`RUN` 必须为空，历史结果不会被覆盖。

每轮先冻结测试、功能点、环境和验证顶层源码，再完整收集计划，最后应用调用者的 pytest 筛选条件。功能点属性由显式标记、`cases/points/point` 参数和 uBTB 补充用例的语义编号确定，写入 JUnit 和逐阶段结果。辅助测试可以没有功能点标签，但仍必须执行并通过；不把辅助矩阵强行映射到所有功能点。测试使用旧编号、漏跑、跳过、失败、缺少动态证据均如实呈现。支持一个模块入口不等于该模块现有测试已经覆盖全部文档要求。

主要结果：

- `module_report.html/json`：**模块场景功能报告**。逐点列出完整计划内的关联用例、断言结果、仿真索引与不足；按实际构建和文件分列原生 line/branch/expr/toggle 插桩点。
- `funcov/module_function_points.json`：模块功能点汇总；与旧单构建差分功能模型使用不同 schema，避免错误绑定。
- `function_point_plan.json`、`selected_test_plan.json`：完整计划及本轮选择的计划。`-k/-m` 等筛选导致的漏跑会保留为不完整。
- `sources/`、`source_snapshot.json`：实际执行前保存的源码与哈希。归档文件不可变；本轮测试、功能点、conftest、环境、构建脚本和验证顶层等执行输入的当前文件变化会拒绝通过。其他模块测试及无关运行器作为参考留存，其变化仅记录前后哈希；报告工具变更也显式记录，允许基于原始证据修复并重新生成报告。
- `proof/simulations/`、`proof/builds/`、`proof/outcomes/`：逐仿真的 test nodeid、构建身份、源根、生成 RTL 哈希、验证 wrapper/仿真器哈希、逐阶段测试结果，以及 stimulus/samples/dat/fst/exit 的路径和哈希。共享 proof 夹具的使用者仅复用同一个夹具实例产生的仿真证据。
- `proof/ubtb_fast`、`proof/ubtb_normal`、`proof/ubtb_carry`、`proof/ubtb_replacer_rtl`：uBTB 的接口、实际激励、边沿样本和功能见证；其他使用 pytest 临时目录的模块通过 `--basetemp=RUN/proof/pytest` 留存在本轮。xdist 的模块目录按 worker 隔离。
- `coverage/`、`waveforms/`、`junit/<module>.xml`、`logs/`：原始代码覆盖率、波形、JUnit 和日志。
- `funcov/*.funcov.json`：完整 Frontend 环境才产生的事件 bin。纯 ModuleDut 测试标为不适用，不伪造 bin 或把缺失文件显示成0%。Frontend 的事件观察、波形和 `DUT.Finish` 记录单列，不冒充 ModuleDut 的逐拍激励样本。
- `delta_coverage.html/json`、`delta_input_scope.json`、`coverage-delta-inputs/`、`delta/`：精确静态构建的独立增量诊断及输入范围。只有本轮已验证、RTL 根目录完全一致的 dat 进入旧差分收集器；其他模块配置分别显示在模块报告中。没有精确构建输入时明确标为不适用。
- `run_manifest.json`、`dut_binding.json`：本轮、静态构建和实际 DUT 来源绑定。

一个功能点仅在全部计划关联测试通过且具备留存动态证据时计入通过；整个模块还要求所有计划测试通过、所有应执行仿真的用例有证据，且归档与来源校验无错误。附带的 `*_proof` 继续检查状态及引用文件。aBTB 还保留原专用严格报告 `funcov/abtb_strict_function_points.json` 和独立计划 `abtb_strict_plan.json`，不会覆盖通用计划或降低原校验。

原生代码指标保留实际插桩分母，验证 wrapper 和验证顶层明确标识，不跨不同生成 RTL 合并或替换文件/行号。Replacer 局部差分的100%不能解释为 MicroBtb 全代码100%。场景功能点全部通过也不等于任意初始状态的形式证明。

默认退出码优先级：pytest 失败码、aBTB 专用严格报告失败码、模块报告失败码；模块报告不完整返回2。原差分报告的状态与 `delta_rc` 原样保留，默认仅作诊断。需要额外启用原独立差分验收门槛时设置 `REQUIRE_DELTA_SIGNOFF=1`。因此模块功能通过与正式差分签核可以是不同结果。

仅生成并校验静态差分：

```bash
ONLY_MODULE=mbtb bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh --prepare-only
```

筛选调试（完整计划仍保留，通常会返回不完整）：

```bash
ONLY_MODULE=ubtb bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh -k UBTB-01
```

基于新格式结果重新核对并生成模块报告，无需运行 RTL：

```bash
.venv-ucagent/bin/python3 src/test/python/Frontend/scripts/report_module_function_coverage.py \
  --run /absolute/path/to/run --module ubtb
```

重新报告仍核对本轮归档、当前执行输入、RTL/仿真器哈希和原始证据，并记录报告生成器版本及非执行文件变化。旧轮次缺少执行前快照或仿真索引时不能事后补造为原生完整签核；原 `ubtb_20261105_102510` 审计与报告保留。

## 完整 Frontend 的 VCS / Verilator 开关

脚本开头的 `TB_FRONTEND_SIM=${TB_FRONTEND_SIM:-verilator}` 是默认选择，也可通过环境变量或命令行覆盖；`--sim` 优先。此开关选择完整 Frontend 后端，独立 `ModuleDut` 的 BPU 模块测试继续使用 Verilator。启动日志、`dut_binding.json` 和 `run_manifest.json` 分别记录两种后端，避免把混合运行称为全 VCS 回归。

```bash
# 保留当前 Verilator 用法
ONLY_MODULE=phr bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh --sim verilator

# 加载由指定 RTL 编译出的 VCS Frontend；BUILD 仍是选定的模块 RTL 构建
ONLY_MODULE=bpu \
BUILD=/absolute/path/to/selected-rtl-build \
BPU_SOURCE_ROOT=/absolute/path/to/selected-source \
FRONTEND_BUILD=/absolute/path/to/selected-frontend-vcs-build \
RUN=/absolute/path/to/new-run \
bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh --sim vcs
```

也可使用 `TB_FRONTEND_SIM=vcs`。不传 `FRONTEND_BUILD` 时，VCS 在原默认路径后加 `-vcs`；`VCS_FRONTEND_BUILD` 可覆盖这个默认值。支持独立构建根内的 `pylib/Frontend` 以及远端式 `pylib-vcs/Frontend`。不会从缺失的 VCS 产物回退到 Verilator。VCS manifest 必须注明 `simulator=vcs`、真实库哈希和 FSDB runtime hooks；旧 Verilator 构建继续支持原目录结构。

FENCE.TIME 通过同一入口运行全部动态及源码检查（不是将 `fencetime` 当作单一 Python 文件运行）：

```bash
ONLY_MODULE=fencetime \
BUILD=/absolute/path/to/HasBpuFlush-enabled-rtl-build \
BPU_SOURCE_ROOT=/absolute/path/to/matching-source \
FRONTEND_BUILD=/absolute/path/to/matching-frontend-vcs-build \
RUN=/absolute/path/to/new-run \
bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh --sim vcs
```

FENCE.TIME campaign 会先校验组件 RTL 为 `HasBpuFlush=true`，并要求 Frontend VCS manifest 的 RTL 根、源码根及库哈希与选择的构建一致。还需设置有效的 `VCS_HOME` 和 `VERDI_HOME`；`RUN` 必须是新的空目录。此项修改只接入运行及报告流程，不代替实际 VCS license、构建和动态运行。

首次使用 VCS，先编译你指定的**已有 RTL**。这个入口不会运行 Scala elaboration，不下载或修改生产 RTL：

```bash
export VCS_HOME=/absolute/path/to/vcs
export VERDI_HOME=/absolute/path/to/verdi

.venv-ucagent/bin/python3 src/test/python/Frontend/scripts/build_bpu_function_observe.py \
  --sim vcs \
  --rtl-build /absolute/path/to/selected-rtl-build \
  --source-root /absolute/path/to/selected-source \
  --output /absolute/path/to/new-frontend-vcs-build \
  --picker /absolute/path/to/compatible/picker \
  --xspcomm-python /absolute/path/to/python-package-parent \
  --jobs 8
```

`--rtl-build` 包含 `rtl/Frontend.sv` 和 `rtl/filelist.f`。可用 `--filelist` 指定其他平铺文件清单，文件路径相对清单所在目录；当前不接受 `+incdir`、嵌套 `-f` 等指令，需提供解析好的输入清单。`--xspcomm-python` 是 `xspcomm/_pyxspcomm.so` 的父包目录，该包须与所用 Python、picker 和 VCS 兼容。pip 版 picker 的 console launcher 如果会破坏带空格的参数，构建器会改用其原生可执行文件。

构建仅扩展新输出目录中的 picker wrapper，提供 FSDB 打开、切换、暂停、恢复及刷新任务；导出 VPI 信号清单。构建成功后生成 `bpu_function_build.json`，记录生产 RTL、额外 filelist 输入、运行库、wrapper 和配置身份。已有 manifest 的 `parameters` 原样继承；只有成功的 `BPUFlushConfig/BPUFlushDefaultOnConfig` build-info 才用于识别 `HasBpuFlush=true`。顶层 BPU/uTAGE/SC 的原有来源及参数门禁保留。

VCS 运行采用同进程串行 pytest，共享一个原生仿真上下文，各用例重新复位并清理回调；不支持 xdist `-n`。pytest 报告保存后再统一调用 `Finish()`，父进程检查真实进程退出码和 pytest 状态文件，完成 VDB/FSDB 证据哈希。缺少状态文件或运行时覆盖率数据会报错。直接运行 VCS 时也应走 `run_pytest_with_log.sh`，以保留这个父进程监督流程。

VCS 波形为 `.fsdb`；原生代码覆盖率数据库为 session 范围的 `coverage/Frontend.vdb`。模块报告在 `native_vcs_coverage` 单列数据库、SHA-256 和 `RETAINED_NOT_QUANTIFIED` 状态，目前不解析 URG 百分比，也不把 VDB 转成 Verilator `.dat` 或推断增量行覆盖率。独立模块产生的真实 Verilator `.dat/.fst` 仍按原流程统计。

验证记录（2026-11-13）：本机缺少 VCS/Verdi 安装和完整 picker Python/xspcomm 支持包；已进行开关、路径/错库拒绝、VPI、FSDB 调用、VDB 证据、子进程提前退出及构建命令的自动化验证，并运行真实 Verilator 小模块回归。真实 VCS 编译、许可证和指定 RTL 的动态验收仍需在工具环境齐备后执行。

## 2026-11-13 全模块 VCS 运行

`--sim vcs` 同时选择完整 Frontend 和独立 ModuleDut 的 VCS 后端；
`TB_MODULE_SIM` 可显式覆盖独立模块后端。独立后端直接编译原始模块、只读观察 wrapper
以及逐拍 stdin/stdout 测试台，不经过 Verilator。波形为 FSDB，原生数据库为 VDB。
VCS 编译启用 `+vcs+initreg+random`，运行用 `+vcs+initreg+0` 固定初始寄存器值；
这与已有 Verilator 测试的零初始化约定对应，不修改 RTL。

原生 VCS 增量报告由 `report_vcs_delta_coverage.py` 读取 VDB 的 design、line shape
和本轮 testdata，精确关联 file_id、instance、block index、linestmt。
仅统计相对于选定 baseline 新增/修改、且包含非忽略原生语句点的物理源代码行；
一行含多个原生 block 时要求每个 block 被命中，实例与测试在同一 block 上取并集。
无原生插桩点的修改行另列，不标成已覆盖。只有内容哈希与选定 modified RTL 一致的
文件参与主增量比例；参数变体、验证源码副本分别列出，不借文件名重映射。
该路径跳过只接受 Verilator .dat 的旧静态签核采集器，不生成伪造 .dat。

许可证的已验证配置为 `SNPSLMD_LICENSE_FILE=28000@172.28.10.101` 和
`LM_LICENSE_FILE=28000@172.28.10.101`；站点 `eda01` 的 NIS 地址可用，
但 open08 的常规 DNS/NSS 主机名查询失败。应在加载 license 模块之后设置上述变量。


### FENCE.TIME 真实 XSTop 补充验证（2026-11-16）

FENCE.TIME 入口现在还执行 `tests/test_fencetime_system.py`：真实核心 M/S/U 模式的全部 16 种标志、ROB 顺序与 flushAfter、下一 PC、保护窗口期间的提交进展，以及实际 Store Buffer 非空、ICache 有效行/在途 MSHR 与 FENCE.I 对照。只有外部 AXI 内存响应由验证封装提供，不使用 Python ROB 或内部信号强制赋值。

运行前用所选生成 RTL 编译核心测试平台，并显式设置核心构建目录：

```bash
# 先加载本机 VCS 环境，并设置 BUILD、BPU_SOURCE_ROOT 和 FRONTEND_BUILD。
export TB_FENCETIME_SYSTEM_BUILD=/absolute/path/to/new-fencetime-system-vcs-build
PYTHON=${PYTHON:-.venv-ucagent/bin/python3}
PYTHONPATH=src/test/python/Frontend "$PYTHON" -m env.fencetime_system   --directory "$TB_FENCETIME_SYSTEM_BUILD" --build "$BUILD"
ONLY_MODULE=fencetime RUN=/absolute/path/to/new-run   bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh --sim vcs
```

其中 `$PYTHON` 指向配置好 Frontend 测试依赖的 Python，例如 `.venv-ucagent/bin/python3`。已有经过同源 RTL 校验的核心测试构建可直接复用，前提是其原始 RTL、可执行文件及运行库未变化。核心运行会保留原生 VDB、程序、原始日志和逐周期采样；VCD 是由原生采样值转换的观测波形，明确区别于 FSDB。

2026-11-16 接受轮次：63/63 测试通过（55 个动态 RTL 用例、8 个源码检查），40/40 活动功能点通过；FTIME-44 按文档的静态常量/版本一致性要求验收，保留专用静态证明，不将源码检查冒充动态仿真。完整迭代与补丁见工作区 `frontend_runs/vcs_fencetime_closure_20261116_102529/`。

## 原生功能覆盖率色块图（DVE，12 模块）

在已配置 VCS、匹配的 Frontend 构建和选定 RTL 的环境中运行：

```bash
export TB_FRONTEND_SIM=vcs TB_MODULE_SIM=vcs
python3 src/test/python/Frontend/scripts/run_all_function_delta_coverage.py \
  --run-root /新的结果目录 \
  --exclude fencetime --jobs 2 --skip-static-delta \
  --native-functional-coverage
```

该选项在测试启动前编译并启动一个原生 VCS covergroup 采样进程，为 12 个模块各定义一个 covergroup，为完整功能清单中的每个功能点各定义一个显式 bin。本轮各模块的原脚本仍运行实际选定 RTL、生成断言结果和动态证据并进行原有语义门禁核验。仅当本轮模块完整执行且证据核验通过时，才向采样进程发送已验证的功能点接受事件。失败、跳过、缺少动态证据、未完成或异轮报告不计入覆盖率。

这里的原生 covergroup 衡量 **Python UT 已验证场景接受事件**，不是直接采样 RTL 内部信号的新一套行为 bin；不会将已有旧报告转成 100% 数据，也不修改生产 RTL。原始报告、SV bin 定义、事件与报告 SHA256 对应关系、VCS 日志和 URG 原生功能覆盖率报告均保留在本轮目录。

输出为 `native_funcov/frontend_functional.vdb`。在图形终端运行结果目录中的 `open_dve_functional.sh`，脚本只加载此功能覆盖率 VDB，并以 `-metric group` 打开 Function Groups 的 Coverage Map；每个模块对应一个原生 covergroup，用户可自行截图。不混入原生代码行覆盖率或 HVP/HUD。
