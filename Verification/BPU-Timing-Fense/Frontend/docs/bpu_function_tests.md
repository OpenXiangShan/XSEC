# BPU 功能点文档测例

需求约定：递归处理 `XiangShan-BPU/function-list` 的所有功能点 Markdown；每份文档对应一个 campaign，可由主 Python 测试文件和辅助源码检查文件组成，允许参数化测试及同文件多个测试函数。测例位于 `Frontend/tests`，共享驱动和检查器位于 `Frontend/env`。只移除可以明确对应到这些功能点的旧入口，其他预测、MBIST、环境及工具测试保留。

2026-11-16 模块 campaign 增加 FENCE.TIME 入口。原12份预测器/控制功能表共382项；另有40个 FENCE.TIME 活动功能点，通过动态和源码检查分别映射。详细判断、必须修改的测试和构建差异见 [BPU v3复核](bpu_v3_review_20261111.md)。主要未闭环项为BPU最小窗口及真实旧训练排空、匹配新版构建的外部输入隔离，以及完整系统指令执行。收集映射不表示执行通过。

被测源码必须与所选RTL及动态库的manifest一致。通用单模块runner多数仍默认选择 `out/bpu-function-observe-20261015`，uRAS专用入口生成新版构建；直接pytest的默认构建与专用runner也不同。旧构建可能不含新增输入隔离和最小窗口，不能作为最新v3完整验收依据。

uTAGE 新版 RTL 完整闭环已完成：53/53 用例通过，v3刷新活动功能点29/29通过且有动态证据，详见 [新版测试结果](utage_current_campaign_20261111.md)。旧20261015构建反例不代表新版结果。

| 文档 | 测例文件（相对 tests） | 功能点数 |
| --- | --- | ---: |
| bpu.md | test_bpu_functions.py | 21 |
| abtb.md | test_abtb_functions.py | 39 |
| mbtb.md | test_mbtb_functions.py | 40 |
| ubtb.md | test_ubtb_functions.py | 34 |
| utage.md | test_utage_functions.py | 29 |
| tage.md | test_tage_functions.py | 29 |
| sc.md | test_sc_functions.py | 28 |
| ittage.md | test_ittage_functions.py | 44 |
| ras.md | test_ras_functions.py | 36 |
| uras.md | test_uras_functions.py | 38 |
| phr.md | test_phr_functions.py | 22 |
| commonhr.md | test_commonhr_functions.py | 22 |
| fencetime.md | test_fencetime_functions.py + test_fencetime_source_contracts.py | 40 |

功能点数量以当前规格为准。`scripts/report_bpu_function_tests.py` 递归读取原始文档，通过实际 pytest collection 生成逐点映射；缺失文档文件或功能点映射会返回非零退出码。CSV 的映射存在不代表功能通过，结果列明确为 `NOT_RUN_BY_THIS_REPORT`。SC 的当前动态验证入口、28 点证据门槛和构建选择参见 [sc_function_proof.md](sc_function_proof.md)。

## 检查方法及边界

- 独立 RTL 测试编译指定构建中的真实模块，用端口激励和只读观察输出检查边沿前后行为。保留 Verilator `--assert`。不以 Python 预测器模型替代 RTL。
- SRAM 全量扫描场景通过正常写入口或现有 MBIST 入口预填非零状态；MBIST 在刷新前撤销。检查每个物理行的所有位、扫描进度、完成边界和重复刷新；Queue payload 的 RAM 不纳入 SRAM 清零要求。
- uRAS 在窗口内以中性输入继续运行控制，不建立原始 call/return 的真实地址跟踪；同时检查接收端隔离及对外有效位/目标全窗为零。RAS 的 `tosr` 检查特殊非零初值。ITTAGE RegionWays 只要求 valid 清零。
- 源码检查去掉注释后检查具体连接、门控及清零赋值，作为可选配置和层级结构的补充；不把源码检查称为动态仿真、Scala elaboration 或时序收敛。
- `*_train_flush_retrain` 和历史 `*_state_and_downstream_isolation` 使用完整 Frontend 与原有训练程序。缺少观察信号、训练前置条件不满足和断言失败都会令 pytest 失败，并保留诊断证据，不再仅记录状态后返回成功。
- 多配置验收单独启用。需要独立 disabled、default-on 和基线构建；不能把基线直接当成 disabled 构建，也不能仅搜索信号名就宣称零面积或动态等价。关闭态回放比较每拍边沿前后的全部模块输出。

## 新增 DUT 观察接口的位置

1. `env/bpu_rtl_dut.py` 在每次 pytest 临时构建目录生成 `BpuFunctionDut.sv`。保留原模块输入，增加 `observe_*` 只读输出，用于九个 uRAS 状态、uBTB 全字段、RAS 双栈、PHR/CommonHR、buffer 标志和 SRAM 物理行。`interface.json` 保存实际层级表达式、位宽、RTL 文件哈希和构建命令；`stimulus_*.json` 保存具体逐拍激励。没有向功能寄存器强制写入预期结果。
2. `config/bpu_function_observe.yaml` 增加 170 个只读 picker 导出，针对 PHR/CommonHR 源输出、TAGE/SC/ITTAGE/uTAGE 接收端和 uRAS 输出。端口名、位宽来自指定生成 RTL。
3. `env/bpu_signal_access.py` 将上述导出绑定为原始层级信号名；原信号被 Verilator 优化时读取实际导出的 XPin。source 与 sink 分别绑定和比较，不把同一源信号冒充两个终点。

这些新增接口位于验证封装/导出配置中，没有修改生产 Scala 的预测或刷新逻辑。

## 运行

以下命令从 `XiangShan` 根目录执行。本机使用现有 `.venv-ucagent/bin/python`；仓库旧文档中的 mcpgateway 环境路径在本机不存在。

```bash
.venv-ucagent/bin/python src/test/python/Frontend/scripts/report_bpu_function_tests.py \
  --output src/test/python/Frontend/docs/bpu_function_test_mapping.csv

TB_DUT_BUILD_ROOT="$PWD/../out/bpu-function-observe-local" \
TB_ENABLE_DUT_TESTS=1 timeout 3600 .venv-ucagent/bin/python -m pytest \
  -p no:rerunfailures src/test/python/Frontend/tests/test_*_functions.py -q
```

路径可通过 `TB_BPU_SOURCE_ROOT`、`TB_BPU_RTL_BUILD_ROOT` 显式覆盖。完整 Frontend 场景另外使用现有 `TB_DUT_BUILD_ROOT` 选择 pylib；不要让它与文档声称的被测构建不一致。

仅运行独立模块和源码检查，可使用：

```bash
TB_ENABLE_DUT_TESTS=1 timeout 900 .venv-ucagent/bin/python -m pytest \
  -p no:rerunfailures src/test/python/Frontend/tests/test_*_functions.py \
  -k 'not train_flush_retrain and not state_and_downstream_isolation and not context_flush_ and not end_to_end_refresh_contract' -q
```

当前BPU功能表为BPU-01～21。旧BPU-35～41不在当前00～13范围；应优先修订最小窗口断言并补真实FTQ旧训练排空，不能用模块通过代替端到端证明。

多配置测试使用 `TB_ENABLE_BPU_CONFIG_TESTS=1`，并提供：

- `TB_BPU_DISABLED_BUILD_ROOT`、`TB_BPU_BASELINE_BUILD_ROOT`、`TB_BPU_DEFAULT_ON_BUILD_ROOT`：独立构建目录，各自有 `rtl/`。
- `TB_BPU_EQUIVALENCE_VECTORS`：包含 `<Module>.json` 的目录，JSON 为 `{"cycles": [{"reset": 1}, ...]}`；内容是有效的基线端口激励，不是预先填写的期望输出。必须覆盖相应文档要求的预测、训练和边界行为。
- `TB_BPU_CONFIGURATION_ACCEPTANCE`：三模式 CSR 实测/elaboration 及综合时序验收记录。需另行维护系统验收入口；当前12份模块文件未提供完整三配置/CSR验收。前端单独构建不包含完整CSR，不能冒充这些验证。

迁移的常规 component 回归使用 `TB_ENABLE_BPU_COMPONENT_TESTS=1`，并沿用原 `build-bpu-coverage/pylib` 的各组件 Python 包。它们有独立构建前提，默认不把缺少旧组件包当成通过。

## 旧入口迁移

| 移除的原文件 | 替代位置 |
| --- | --- |
| Frontend/tests/test_bpu_context_flush.py | test_bpu_functions.py |
| Frontend/tests/test_bpu_predictor_flush_whitebox.py | 各预测器文件；PHR/CommonHR 独立文件；共享流程在 env/bpu_flush_scenarios.py |
| BpuCoverage/test_tage_coverage.py | test_tage_functions.py；公共实现位于 env/bpu_tage_component_scenarios.py |
| BpuCoverage/test_phr_coverage.py | test_phr_functions.py；公共实现位于 env/bpu_phr_component_scenarios.py |
| BpuCoverage/test_bypass_shadow_buffer_coverage.py | test_utage_functions.py；公共实现位于 env/bpu_utage_component_scenarios.py |

`test_bpu_coverage_closure.py` 的通用分支/alias/深度测试、aBTB 非刷新压力测试、独立 MBIST、WriteBuffer 常规测试，以及 Python 环境/工具单元测试继续保留。历史 nodeid 的报告识别记录保留，并增加新文件入口映射。

观察接口 DUT 的独立构建入口：

```bash
.venv-ucagent/bin/python src/test/python/Frontend/scripts/build_bpu_function_observe.py \
  --picker /nfs/share/unitychip/bin/picker --jobs 32 \
  --output ../out/bpu-function-observe-local
```

完整回归命令使用末尾构建入口产出的 `bpu-function-observe-local`；应先完成构建。直接指定已经安装完整 C++/Python 运行库的 picker 二进制；本机 `.venv-ucagent` 中 picker 包缺少其 `share/picker/lib` 和 `python` 资源，不能单独完成导出。构建入口只补充工具可执行文件的搜索路径，不运行 `unitychip/activate`。生成目录可通过 `--resume` 继续构建。完成后按输出的 `TB_DUT_BUILD_ROOT` 运行完整 Frontend 场景。
