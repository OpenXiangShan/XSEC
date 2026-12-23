# RAS 刷新验收

> 2026-11-10 开启配置闭环：按用户指定的 `ONLY_MODULE=ras bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh` 完成两轮完整运行，最终50项通过、36/36功能点有证据、0项未关联；本轮仅要求HasBpuFlush=true。详见 [开启配置闭环记录](../../../../../../XiangShan-BPU/XiangShan-BPU/tests/09-RAS开启配置测试闭环-20261110.md)。下文专用脚本的完整checklist状态与本轮模块功能验收范围分别记录。

依据当前工作区 [v3 RAS SPEC](../../../../../../XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/06-RAS设计分析与刷新方案.md) 及其 checklist；36点逐项判断见 [2026-11-10复核记录](../../../../../../XiangShan-BPU/XiangShan-BPU/tests/08-RAS功能点复核-20261110.md)。

`tests/test_ras_functions.py` 对应 `XiangShan-BPU/function-list/ras.md` 的 36 行，并补充 6 个直接 RasStack 清零优先级场景、3 个当前 commit 阻断场景、3 个 redirect 动作隔离及释放恢复场景。完整 Frontend 用例另外验证训练、刷新、隔离冷查找、再训练及第二次刷新；共用 BPU 事务要求由 `tests/test_bpu_functions.py` 验证。

## 运行和证据

从 XiangShan 根目录执行：

```bash
bash src/test/python/Frontend/scripts/run_ras_function_proof.sh
```

默认使用工作区 `out/bpu-function-observe-20260917` 的 RTL/pylib。可以设置 `TB_BPU_RTL_BUILD_ROOT`、`TB_DUT_BUILD_ROOT` 和 `TB_RAS_RUN_DIR`，完整 Frontend 与模块测试须选用相同源构建。脚本默认执行 RAS 和 BPU 共用测试，不接受已有结果目录作为新运行目标。

结果目录保存启动 argv、环境及测试源码哈希、JUnit、完整 Frontend funcov/波形/代码覆盖率，以及模块接口、逐拍 stimulus/samples 和 RAS-01～36 的逐点 proof。`ras_coverage_matrix.csv` 对应当前 ras.md；`ras_proof.json` 检查 36 点、12 个必要补充场景、证据文件状态及哈希、静态补充证据、两次非空刷新、再训练、无训练重叠的冷查找和共用测试全部通过。失败/跳过/缺少证据均不能通过该运行范围检查。启动时冻结 v3 SPEC、checklist、功能表、实际 Ras/RasStack 源码、RTL 和测试代码；报告检查运行后源文件与冻结副本哈希。

`module_status=DYNAMIC_CHECKS_PASS` 仅表示所选开启配置的模块断言和静态补充通过；完整 Frontend 与共用测试齐备才允许运行范围 `status=DYNAMIC_CHECKS_PASS`。`full_checklist_status` 仍为 INCOMPLETE：本入口不执行 checklist #11 的关闭配置 elaboration/裁剪/基线比较，也不证明 RAS-34 的上游旧 redirect 排净。

## 覆盖补强

- RAS-03 使用真实 call/commit 将 tosw 跨圈，而 tosr/bos 留在前一圈；刷新前检查实际 flag 为 `(0,1,0)`，刷新后检查精确初值。
- RAS-04 同时检查提交项 ctr、sctr/spec entry ctr 实际达到默认计数上限 7。
- RAS-13/14/15 分别验证 BOS-only 距离条件、spec 延迟 token、redirect-call 延迟 token；RAS-16 在 T-1 登记 redirect，避免仅在 T 输入外部 redirect 就宣称 T 拍三路冲突。
- RAS-20 改变无效 spec payload，确认未与 valid 相与的 isCall 可使 realWriteEntry 继续采样，但无数组/timing有效消费。
- 直接 RasStack 测试在 T 拍保留有效 spec、commit、redirect，分别覆盖 call/return 和普通恢复；无刷新对照确认操作有效，有刷新时验证末尾清零优先级。这是单元优先级检查，停止于清零边沿；RasStack 没有窗口门控，后续排空由 Ras 级测试证明。
- RAS-27 先在窗口内输入有效 redirect，再撤销；检查延迟 valid 的 `1→0` 和释放后持续无效。
- RAS-36 在刷新边界前建立有效 spec 延迟 push、commit 和 raw redirect token，随后硬件复位；窗口内再建立 raw redirect token 并单独复位。生成 RTL 使用异步 reset，前置条件检查取复位信号施加前的采样，不能用已被异步清零的半拍采样冒充前置状态。
- 清理检查要求 16 项 commitStack、32 项 specQueue、32 项 specNos 和指定指针/旁路字段逐一存在；不再用一个通配符或观察数量代表所有字段。

## 优化掉的字段

默认 SystemVerilog 优化掉了 timingNos.flag/value 和 timingTop.ctr，也裁掉了未使用的 io.enable 与恒真的 sramResetDone 端口。后两者按源码检查，不构造假端口声称动态覆盖；运行时 enable 与 HasBpuFlush 编译开关必须区分。源码补充用例检查整个 bundle 的 RegInit、末尾 contextFlush 清理优先级及 meta.nos 的真实来源，并检查选定构建的 FrontendTop.fir 中这些字段的 reset 初值、刷新清零和末尾赋值；保存抽取的 RasStack FIR 及哈希。

这些是源码及已 elaboration IR 的静态检查。报告明确区分 RTL_DYNAMIC 和 SOURCE_STATIC，不把静态证据称为这些字段的动态仿真或配置等价证明。若后续构建保留了这些字段，应纳入模块观察接口并做动态检查。

## 训练恢复

刷新时将 RAS 程序停在专用 NOP 区并解除有限 golden trace，避免参考轨迹耗尽后阻塞提交。第二轮开始时先绑定新 golden trace，再立即注入具有合法 FTQ 上下文的恢复 redirect；`flush_on_drive=True` 只启用测试台队列截断和恢复跟踪，过滤旧路径残留，不发新的 fence.i/contextFlush。监视器仍必须观察到新目标 PC，4096 拍超时及原有 RTL 检查保持有效。

冷查找必须实际发生，且期间无 RAS 训练与 stale hit；不再接受“训练先发生、冷查找未观察到”的软限制。恢复超时包含目标、阶段和 Frontend stall snapshot，便于定位后续回归。

2026-11-10 范围回归使用 `out/bpu-function-observe-20261015`，不沿用默认 20260917 构建的历史结果；本轮没有重新 elaboration。单元及报告门禁回归：`tests/test_ras_scenarios_unit.py`、`tests/test_ras_proof_unit.py`。
