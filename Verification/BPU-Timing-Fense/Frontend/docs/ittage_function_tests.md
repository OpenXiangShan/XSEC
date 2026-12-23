# ITTAGE 刷新测试

验收依据为工作区 `XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/10-ITTAGE设计分析与刷新方案.md`；
`XiangShan-BPU/function-list/ittage.md` 的 ITTAGE-01～44 是对应场景分解，
checklist 仅用于实施追踪，冲突时以设计文档为准。
验收范围为 ITTAGE 子模块的刷新、隔离和恢复行为。

在 XiangShan 根目录运行：

```bash
bash src/test/python/Frontend/scripts/run_ittage_function_proof.sh
```

默认选择 `out/bpu-function-observe-20261015` 的真实 RTL 和 Frontend 动态库。
可使用 `TB_BPU_RTL_BUILD_ROOT`、`TB_DUT_BUILD_ROOT` 指定匹配的构建。
`TB_ITTAGE_RUN_DIR` 指定新的结果目录；已有结果不覆盖。
`TB_ENABLE_FST_DUMP=0 TB_ENABLE_DUT_COVERAGE=0` 可关闭大型集成波形和代码覆盖率；
模块测试的逐拍输入与采样结果仍保存在 `proof/modules`。

结果包含 JUnit、测试源码快照、构建/源码哈希、逐拍输入输出、
`ittage_evidence.json` 和 `ittage_evidence.md`。

当前动态场景包括：所有实际表模块的物理 SRAM 扫描及硬复位重启，
WriteBuffer 部分/满占用和 useful-only 隔离，RegionWays valid/重分配优先级，
ITTAGE 的 T1/T2 在途训练、S3 令牌、读写终点、变化输入和本地完成后保护，
同一仿真中两轮刷新、旧 PC 冷查找与新 target 重新学习，负置信 provider 的合法零 target，
接近饱和的 tickCnt，以及完整 Frontend 中的两轮 ITTAGE 训练、刷新和再训练。

03 在每个物理 SRAM 的首尾 row 写入不同的非零 pattern，直接读取首尾原始
数据确认前提，再检查逐 row 扫描及全零结果。
27 使用所选构建保存的 `FrontendTop.fir` 原始 ITTAGE 模块及其依赖重新导出，
将 ITTAGE 作为独立电路顶层保留真实 `io_meta_valid`；只调整顶层可见性和继承的
同步 reset 类型，不添加 metadata 替代逻辑。需要与原构建一致的 firtool 版本，
可通过 `TB_ITTAGE_FIRTOOL` 指定。模块快照包含 FIRRTL、编译命令和来源哈希。
场景先建立 provider、alternate 和非零 target，再逐拍检查两轮刷新窗口中的
`prediction.hit` 和 `meta.valid`，包含本地完成后的保护尾段。
33 通过正常训练将 tickCnt 推至实际饱和值，分别在饱和拍、老化脉冲已进入
T2 寄存器时刷新；无刷新对照必须实际启动 useful 扫描，刷新场景则检查所有表
不启动扫描、终点无写入、释放后无重放，并能重新学习。
报告要求 03/27/33 的这些专项动态证据，只有功能点标签或源码检查不能补足。

完整 Frontend 的每轮间接训练之间，短暂通过正常 CSR 关闭 ITTAGE enable，
等待真实 WriteBuffer dirty 位排空，再恢复预测。持续读可能使单端口 SRAM
写回饥饿；测试仍要求真实非零 SRAM 和新的命中，不能用训练活动计数代替。
独立 RTL 用例验证该暂停确实产生 SRAM 写握手、排空缓冲并恢复正确 target。

源码规则检查、lint 和动态测试分别标注证据类别。
`DYNAMIC_CHECKS_PASS` 只表示映射断言通过；不等同于穷尽需求所有条件。
表、bank、物理 row 和 RegionWays 数量仍由实际 RTL 获取。
本地完成后的持续保护通过直接保持 `bpuFlushing` 输入验证。
跨预测器组合、选择分发和全局完成归约由 BPU 顶层测试负责。

脚本返回 0 表示报告中的动态断言均有通过记录；返回 1 表示测试失败；
返回 2 表示当前需求存在缺失、跳过或仅有部分场景证据。
因此 pytest 全绿而脚本返回 2 是允许且有意义的结果。

检查器回归可独立运行：

```bash
TB_BPU_RTL_BUILD_ROOT=../out/bpu-function-observe-20261015 \
  python -m pytest -q src/test/python/Frontend/tests/test_ittage_scenarios_unit.py
```

2026-11-10 共享 WriteBuffer 设计复核：

- [普通 flush](../../../../../../XiangShan-BPU/XiangShan-BPU/ReferenceDocs/WriteBuffer设计分析.md) 只取消待写授权；ITTAGE 使用的 `contextFlush` 还必须清 `shadowValid`，防止旧干净缓存误抑制新上下文同地址、同数据写入。
- ITTAGE-10/11 使用真实部分/满占用前提，检查全部 bank 的 `dirty/shadowValid` 在 T 边沿清零、`io.read.valid` 无效、扫描后旧请求不回写，且同地址新写成功。`entries` 和内部 PLRU 可保留，不再作为必须清零的断言。
- 先前 `writebuffer_reuse_clear_contract` 对允许保留状态的物理全零断言过强；旧轮失败日志和逐拍证据保留。修正后的专项报告要求 `writebuffer_context_invalidation` 动态证据。
- T 拍允许旧 table `resp.valid` 存在；检查顶层禁止捕获、T+1 排空，释放后保持 S2 stall 只开 S3；有效训练无分配、RegionWays 与 useful 老化边界继续保持原检查。
- 本轮只签核 `HasBpuFlush=true` 的 ITTAGE 功能点。原生 RTL line/branch/expr/toggle 覆盖与功能点 PASS 分别报告，不能把已有用例标签当作穷尽覆盖。
