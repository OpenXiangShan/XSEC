# FENCE.TIME 测试用例

依据：[40 个有效功能点](../../../../../../XiangShan-BPU/function-list/fencetime.md)、[v3 checklist](../../../../../../XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/13-FENCE.TIMECheckList.md)、[v3 设计方案](../../../../../../XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/13-FENCE.TIME指令实现方案.md)。固定 `HasBpuFlush=true`；不生成或验证关闭配置，不执行双配置编译。`bpuFlushEn=0` 保留为运行时负向场景。FTIME-38/40/41/42 不计入验收分母。

## 文件与运行

- `test_fencetime_functions.py`：真实 DecodeUnit、Rename、Fence、Dispatch 组件仿真，以及真实 Frontend/BPU 的 phase-1 端口注入测试。动态测试使用现有 `TB_ENABLE_DUT_TESTS=1` 开关。
- `test_fencetime_source_contracts.py`：指令常量、译码控制、立即数能力、Rename 例外、FU/XSCore/Frontend 连线及共享顺序化控制的补充源码检查。
- `../env/bpu_fencetime.py`：构建选择、真实 RTL 组件装配、指令编码、必要信号绑定及观测辅助。DecodeUnit 无时钟端口时仅增加透传外壳，不复制译码逻辑。

在工作区根目录运行；以下路径对应当前可用的 FENCE.TIME 开启构建，可替换为自己的构建：

```bash
export TB_FENCETIME_SOURCE_ROOT="$PWD/XiangShan-rtl-refresh"
export TB_FENCETIME_RTL_BUILD_ROOT="$PWD/XiangShan-rtl-refresh/build-bpu-flush"

python -m pytest -q \
  XiangShan/src/test/python/Frontend/tests/test_fencetime_source_contracts.py

TB_ENABLE_DUT_TESTS=1 python -m pytest -q \
  XiangShan/src/test/python/Frontend/tests/test_fencetime_functions.py \
  -k 'not fencetime_frontend'

TB_ENABLE_DUT_TESTS=1 \
TB_DUT_BUILD_ROOT="$PWD/XiangShan-rtl-refresh/build-bpu-flush-observe" \
TB_BPU_RTL_BUILD_ROOT="$TB_FENCETIME_RTL_BUILD_ROOT" \
python -m pytest -q \
  XiangShan/src/test/python/Frontend/tests/test_fencetime_functions.py \
  -k fencetime_frontend
```

源码根目录优先使用 `TB_FENCETIME_SOURCE_ROOT`，其次 `TB_BPU_SOURCE_ROOT`，否则从所选构建的 manifest 推导；组件构建优先使用 `TB_FENCETIME_RTL_BUILD_ROOT`，其次 `TB_BPU_RTL_BUILD_ROOT`，默认 `XiangShan/build-frontend`。Frontend pylib 由现有 `TB_DUT_BUILD_ROOT` / `TB_FRONTEND_SIM` 选择。缺少真实组件、开启端口或必要内部观测时直接报错，不使用 FakeDUT 通过用例。源码与 RTL 的构建对应关系应由运行者核对；`fencetime_build.json` 记录实际 RTL 哈希和 manifest，不把当前源码检查视为冻结 RTL 的动态证明。

本机若继承 VCS 的旧 `libstdc++` 导致 Verilator 编译器报 `GLIBCXX` 缺失，可用 `env -u LD_LIBRARY_PATH -u LD_PRELOAD` 启动上述 Verilator 测试进程。该处理仅改变测试子进程环境。

组件默认沿用 ModuleDut 的覆盖率和 FST 配置，目录由 pytest 的临时目录管理，包含编译命令、日志、输入、沿前/沿后采样及构建记录；可以设置 `TB_ENABLE_DUT_COVERAGE=0 TB_ENABLE_FST_DUMP=0` 做快速行为检查。Frontend 沿用现有环境的日志、波形及覆盖率产物，另在用例临时目录写入 `fencetime_frontend_samples.json`。现有 picker 在上升沿前刷新观测值：`_pulse` 分别记录驱动拍、下一拍寄存请求、再下一拍控制器接受，不能用缓存的沿前值作为本拍沿后结果。

## 动态场景

| 场景 / 测试函数后缀 | 激励与检查 |
| --- | --- |
| `decode_all_flags` | 16 种编码逐一检查实际 Decode 输出：fencetime、Fence FU 类型、I-Type imm、noSpec/blockBack/flushPipe、无寄存器写使能和非法指令异常；保留零/Priv 两种合法译码。 |
| `decode_fixed_bit_mutations` | flags=0/1/2/15，每组翻转全部 28 个固定 bit，共 112 个变体；不得被合法译码为 FENCE.TIME。其他合法编码允许进入自身通路。 |
| `decode_does_not_consume_unrelated_privilege_illegal_controls` | 所有既有 CSR illegal/virtual 控制置位时，16 种 FENCE.TIME 不受无关控制影响；这不等于真实 U/S/M 执行。 |
| `fu_flag_matrix_and_latched_request` | 16 种 flags × sbEmpty=0/1，共 32 个用例。验证直接进入状态 6、单拍完成、请求次数、锁存标志和 ROB 元数据、忙时不同输入不覆盖、不发 flushSb/fencei/sfence。 |
| `fencei_still_waits_for_sbuffer` | FENCE.I 在 sbEmpty=0 时持续 s_wait/flushSb；sbEmpty=1 才进入 s_icache、发 fencei 并完成；不走 FU 的专用 bpuFlush 输出。 |
| `real_rename_preserves_flags_and_existing_fence_pack` | 将实际 Decode 结果送实际 Rename；16 种标志保留，既有 6 种 Fence 操作仍按实际 lsrc 位宽拼接立即数。 |
| `decode_rename_to_fu_sequential_components` | 混合 AS、SD、VM、多域、零和 Priv，传递真实组件采样结果到下一组件，检查无标志串用；不经过实际 Issue Queue。 |
| `dispatch_older_and_younger_barriers` | 真实 Dispatch 的 ROB 非空输入阻止 waitForward；ROB 空时允许屏障入队，同组更年轻 lane 被 blockBackward 阻止。ROB 占用是外部激励。 |
| `frontend_registered_sources` | 独立 bpuFlush、独立 fencei、双源同拍三种组合；检查一拍寄存与 OR 合并、ICache 仅随 fencei、waiting 不提前刷新、redirect 后单次事务、至少 257 拍窗口与参与者完成。 |
| `frontend_no_accepted_phase1` | flags=0/Priv 的无请求决策，以及 AS/SD/VM 在 bpuFlushEn=0 的有请求但不接受；随后单独 redirect，检查 300 拍无新事务。 |
| `frontend_repeated_masks_and_requests` | 不同参与者配置下重复请求→redirect→完成，再交替插入全零/Priv 的无请求决策；检查 mask 快照由配置决定及无旧请求复活。 |

所有 Frontend 标志标签均表示在模块边界注入对应的 FU 请求决策，标志逻辑的动态证明来自独立 Fence RTL 用例。Frontend 训练程序不包含 FENCE.TIME，Python 后端不会被冒充为执行该指令的真实 ROB。

## 功能点对应及证据边界

下表是测试映射；2026-11-16 的真实 XSTop 补充结果见文末，40/40 结论以接受轮次的动态/静态证据为准。函数名前缀均为 `test_fencetime_`；“部分”列出的缺口仍须真实完整后端/XSCore 或额外观测验证。

| 功能点 | 对应用例 | 验证范围 / 待补证据 |
| --- | --- | --- |
| FTIME-01 | `decode_all_flags`、`instruction_bitpat_and_existing_fences` | 真实译码及源码定义。 |
| FTIME-02 | `decode_fixed_bit_mutations`、`instruction_bitpat_and_existing_fences` | 真实译码 112 个固定字段变体。 |
| FTIME-03 | `decode_all_flags`、`optype_and_state_encodings` | 实际操作类型及源码唯一性。 |
| FTIME-04 | `decode_all_flags`、`decode_control_contract` | 开启配置实际译码和控制字段。 |
| FTIME-05 | `decode_does_not_consume_unrelated_privilege_illegal_controls`、`decode_control_contract`、`system_flags_redirect_and_window[M/S/U]` | 真实 XSTop 在 M/S/U 模式分别执行全部 16 种标志，采样实际特权级及 Fence FU 接收。 |
| FTIME-06 | `decode_all_flags`、`fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | Decode/FU 无架构写入控制检查，结合真实核心执行、ROB redirect 与提交恢复证据。 |
| FTIME-07 | `decode_all_flags`、`decode_rename_to_fu_sequential_components`、`system_flags_redirect_and_window[M/S/U]` | 实际 I-Type 提取与组件传递。 |
| FTIME-08 | `real_rename_preserves_flags_and_existing_fence_pack`、`system_flags_redirect_and_window[M/S/U]` | 真实 Rename 16 组合保留。 |
| FTIME-09 | `immediate_and_rename_contract`、`decode_rename_to_fu_sequential_components`、`system_flags_redirect_and_window[M/S/U]` | 实际 XSTop 的 Decode/Rename/Issue/EXU 通路将 16 种原始标志传至 Fence FU；不使用组件串接替代该证据。 |
| FTIME-10 | `real_rename_preserves_flags_and_existing_fence_pack` | 既有 Fence 的真实 Rename 覆盖。 |
| FTIME-11 | `dispatch_older_and_younger_barriers`、`shared_dispatch_and_rob_ordering_source`、`system_flags_redirect_and_window[M/S/U]` | 实际 FU 接收时 robIdx 等于真实 ROB 队首，配合 Dispatch 更老指令门控对照。 |
| FTIME-12 | `dispatch_older_and_younger_barriers`、`shared_dispatch_and_rob_ordering_source`、`system_flags_redirect_and_window[M/S/U]` | 从实际 FU 接收到 ROB flushAfter 之前，真实 ROB 无年轻指令入队。 |
| FTIME-13 | `shared_dispatch_and_rob_ordering_source`、`fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | 真实 ROB 产生 flushAfter，redirect 指向该指令的顺序下一 PC；后续指令在真实核心执行与提交。 |
| FTIME-14 | `decode_all_flags`、`fu_flag_matrix_and_latched_request`、`dispatch_older_and_younger_barriers`、`system_flags_redirect_and_window[M/S/U]` | flags=0/1 在真实核心中仍完成 FU/ROB/redirect 流程，BPU 不产生新事务。 |
| FTIME-15 | `fu_flag_matrix_and_latched_request`、`fencei_still_waits_for_sbuffer` | 实际状态分流与单拍完成。 |
| FTIME-16 | `fu_flag_matrix_and_latched_request`、`decode_rename_to_fu_sequential_components` | 锁存微操作、忙时输入干扰及标志交替。 |
| FTIME-17 | `fu_flag_matrix_and_latched_request` | 真实单拍请求/完成，FU 接口无 BPU done 等待。 |
| FTIME-18 | `fu_flag_matrix_and_latched_request`、`fencei_still_waits_for_sbuffer`、`system_nonempty_memory_and_icache` | 真实 Store Buffer 非空时 FENCE.TIME 单拍完成且不发 flushSb；FENCE.I 对照实际等待 13033 拍。 |
| FTIME-19 | `fu_flag_matrix_and_latched_request`、`frontend_registered_sources`、`system_nonempty_memory_and_icache` | 真实 ICache 有 9 个有效条目、1 个在途 MSHR；FENCE.TIME 无新增 fencei 副作用及有效位清理。历史 fencei 位不误要求为零。 |
| FTIME-20 | `fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | AS 单独触发。 |
| FTIME-21 | `fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | SD 单独触发。 |
| FTIME-22 | `fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | VM 单独触发。 |
| FTIME-23 | `fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | AS/SD/VM 所有多域组合仅一拍请求。 |
| FTIME-24 | `fu_flag_matrix_and_latched_request`、`system_flags_redirect_and_window[M/S/U]` | 7 对 Priv=0/1 组合。 |
| FTIME-25 | `fu_flag_matrix_and_latched_request`、`frontend_no_accepted_phase1`、`system_flags_redirect_and_window[M/S/U]` | FU 无请求及 Frontend idle 负向。 |
| FTIME-26 | `fu_flag_matrix_and_latched_request`、`frontend_no_accepted_phase1`、`system_flags_redirect_and_window[M/S/U]` | Priv 单独不触发。 |
| FTIME-27 | `fu_flag_matrix_and_latched_request`、`frontend_repeated_masks_and_requests` | 真实核心全部标志组合在固定配置下产生同一 0x1b mask，原 Frontend 用例另覆盖配置改变后的 mask。 |
| FTIME-28 | `separate_route_and_icache_source`、`frontend_registered_sources`、`system_flags_redirect_and_window[M/S/U]` | 所选完整生产 XSTop 编译及真实核心执行覆盖 XSCore 请求连线；源码结构检查作为补充。 |
| FTIME-29 | `frontend_registered_sources`、`separate_route_and_icache_source`、`system_flags_redirect_and_window[M/S/U]` | 真实 FU→XSCore→Frontend→BPU 事件链及一拍寄存检查。 |
| FTIME-30 | `frontend_registered_sources` | 三种真实 Frontend 输入组合和独立 ICache 控制。 |
| FTIME-31 | `fencei_still_waits_for_sbuffer`、`frontend_registered_sources`、`system_nonempty_memory_and_icache` | 真实 FU 既有路径和 Frontend 双终点；完整 FENCE.I 系统同步仍依原回归。 |
| FTIME-32 | `frontend_registered_sources`、`system_flags_redirect_and_window[M/S/U]` | 真实 ROB redirect 推动 Frontend/BPU phase-2，不再只依赖环境注入 redirect。 |
| FTIME-33 | `frontend_no_accepted_phase1`、`system_flags_redirect_and_window[M/S/U]` | idle 且无 phase-1 时 redirect 不启动刷新；已有 waiting 的合法归因由 BPU 共用用例覆盖。 |
| FTIME-34 | `shared_dispatch_and_rob_ordering_source`、`frontend_registered_sources`、`system_flags_redirect_and_window[M/S/U]` | M/S/U 每组 14 个请求事务均保持 257 拍窗口，窗口中存在真实核心退休事件。 |
| FTIME-35 | `frontend_no_accepted_phase1` | 开启构建运行时关闭，AS/SD/VM 请求仍到达而不被接受。 |
| FTIME-36 | `decode_rename_to_fu_sequential_components`、`frontend_repeated_masks_and_requests`、`system_flags_redirect_and_window[M/S/U]` | 真实核心标志交替与重复事务，每轮前执行训练分支并等待前轮保护窗口结束；内部清理另依子模块验收。 |
| FTIME-37 | `separate_route_and_icache_source`、`frontend_registered_sources`、`system_flags_redirect_and_window[M/S/U]` | 开启配置源码与 Frontend 接线动态检查。 |
| FTIME-39 | `decode_all_flags`、`decode_rename_to_fu_sequential_components`、`frontend_registered_sources`、`system_flags_redirect_and_window[M/S/U]` | 所选已生成 RTL 的完整 XSTop 实际运行合法/无请求标志及两阶段刷新；不声明重新 Scala elaboration。 |
| FTIME-43 | `optype_and_state_encodings`、`fu_flag_matrix_and_latched_request` | 源码原状态编码及真实 3 bit 状态观测。 |
| FTIME-44 | `instruction_bitpat_and_existing_fences`、`rocket_chip_pointer_contains_encoding` | 源码/子模块版本一致性测试通过并保存静态证明；未执行 parse_opcodes 重生成，不要求无关动态证据。 |

所有测试均保留 `function_points` 标记，并将证据类别写入 `coverage_kind`。统计时须区分 `source_only`、真实组件行为、Frontend 端口注入和完整核心验证；仅凭标记或测试通过数不能宣布对应功能点全部关闭。

## 本次验证记录（2026-11-13）

使用上述 `XiangShan-rtl-refresh` 源码、`build-bpu-flush` 组件 RTL 和 `build-bpu-flush-observe` Frontend pylib，结果如下：

| 验证组 | 结果 |
| --- | --- |
| 源码检查 | 8 passed |
| DecodeUnit / Rename / Fence / Dispatch 组件 RTL | 42 passed |
| Frontend FENCE.TIME 单源事务 | 1 passed |
| Frontend 其余单源/双源、负向和多轮事务 | 8 passed |

合计 51 个动态 RTL 用例及 8 个源码检查通过。快速行为验证关闭了覆盖率和 FST：`TB_ENABLE_DUT_COVERAGE=0 TB_ENABLE_FST_DUMP=0`，Frontend 另设 `TB_ENABLE_TOFFEE_LINE_COVERAGE=0`。因此本记录只说明上述用例行为通过，不声明代码覆盖率闭环或 40 个功能点全部验收完成。未重新执行 Scala elaboration、双配置编译、关闭配置裁剪或完整 XSCore 指令执行验证；各功能点仍按上表标出的证据边界验收。

## VCS 完整补充与闭环记录（2026-11-16）

新增 `test_fencetime_system.py` 与 `env/fencetime_system.py`，直接实例化指定生产 XSTop，以 AXI 外部内存响应运行真实指令；未修改生产 RTL，未用 Python 模型替代 ROB/Issue/XSCore。早期 2026-11-13 记录中的系统证据缺口已由本次补充，上表按最新证据更新。

最终接受轮次为 `frontend_runs/vcs_fencetime_closure_20261116_102529/round_10_full_closure`：63/63 用例通过，55 项动态 RTL、8 项源码检查，40/40 功能点通过，报告 errors 为空。FTIME-44 按其静态版本一致性要求验收；FTIME-13/34 使用真实核心动态证据。

每轮结果、编译失败、测试误判、修正补丁及负向检查器自检均保留在上述 campaign 目录。未确认 RTL 缺陷。可复现运行方式见 `../scripts/run_function_delta_coverage.md` 的真实 XSTop 补充验证章节。
