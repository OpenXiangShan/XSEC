# uTAGE v3 功能点与测试复核（2026-11-11）

结论：UTAGE-01–27 的主体划分合理，应保留；旧列表缺少新版 §4.4.1 的外部 aBTB 输入隔离，也没有在当前功能列表中保留 checklist #13 的编译配置验收。测试文件需要修改，已经补充检查并更新功能点及映射。当前不能认定 v3 完整验收通过。

依据为工作区 `XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/05-uTAGE设计分析与刷新方案.md` 与 `XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/05-uTAGECheckList.md`，两份文件的本地修改日期均为 2026-11-09。checklist #13、#14 仍明确要求真实生成产物/定向仿真完成后再关闭待办。

## 版本与证据范围

| 对象 | 本次确认 |
| --- | --- |
| 功能列表 | 工作区 `XiangShan-BPU/function-list/utage.md`；原有 27 项，复核后 31 项 |
| 原测试及默认专用 runner | `tests/test_utage_functions.py`；`scripts/run_utage_function_proof.sh` |
| 专用 runner 默认构建 | `out/bpu-function-observe-20261015`，RTL 实际指向 `build-frontend-timing-fense-25594aa-20261015/rtl` |
| 与该构建匹配的源码 | `XiangShan-timing-fense-build-source-25594aa-20261015`，commit `25594aa0f2d9f4c9b0201f95375432f3cb4b6d8c` |
| 新版隔离实现所在工作树 | `XiangShan-rtl-refresh/src/main/scala/xiangshan/frontend/bpu/utage/MicroTage.scala`；已有 abtbPrediction/abtbPosVec 的本地隔离别名及消费者替换 |
| 本轮未完成的版本验证 | 未从新版工作树重新生成 uTAGE enabled/disabled RTL，不能把旧产物的定向结果归到新版实现 |

独立仿真通过真实生成 RTL 及只读观测 wrapper 执行；本轮关闭覆盖率和波形以进行针对性检查，仍保存端口激励、逐拍采样、接口和编译日志。没有修改生产 Scala/RTL，也没有将旧构建 manifest 改指向新版源码。

## 逐点判断

这里的“保留”表示需求合理，不表示本轮逐项重新执行了完整 Frontend 回归。

| 功能点 | 判断及对应依据 | 测试处置 |
| --- | --- | --- |
| UTAGE-01 | 保留；§4.1 / #2，2 表 × 4 bank × 128 行全字段清零 | 保留 table 扫描与顶层 8 数组检查 |
| UTAGE-02 | 保留；扫描不能依赖正常预测 bank 活动 | 保留全行预置、逐行扫描及首尾边界检查 |
| UTAGE-03 | 保留；§4.6 / #12，当前配置本地完成是 T+129 | 保留逐拍断言，不能把 150 拍超时当预期延迟 |
| UTAGE-04 | 保留；§4.1.3，SRAM 复位优先和反压 | 保留 read/write 接受及扫描检查 |
| UTAGE-05 | 保留；T 拍旧 tryWrite 可发生且必须被扫描覆盖 | 继续允许触发拍残留写，不增加错误的全窗口 tryWrite 组合清零要求 |
| UTAGE-06 | 保留；§4.2.2 / #4，entries 与 status 有效/dirty 清理 | 保留两种 buffer 实例的动态清理检查 |
| UTAGE-07 | 保留；指针、priorityMask、forceWrite 精确恢复 | 保留非零前置和 T 拍末初值检查 |
| UTAGE-08 | 保留；buffer A1 和内部 T1 payload 在 T 拍末清零 | 补齐原源码检查遗漏的 5 类 T1 payload；动态检查继续保留 |
| UTAGE-09 | 保留；§4.3.2 / #6，useful 一拍全量清零 | 补上 usefulEntries 清零块的源码断言，原检查仅确认写门控 |
| UTAGE-10 | 保留；§4.2.3 / #5，alloc/update 共用入队门控 | 保留 hostile 输入与指针/valid/dirty 不变检查 |
| UTAGE-11 | 保留；§4.3.3 / #7，两条 useful 写路径隔离 | 保留持续 usefulReset 与训练更新激励 |
| UTAGE-12 | 保留；旧 shadow 失效后相同 index 必须能够重建 | 保留同地址新 tag 分配、命中与写回检查 |
| UTAGE-13 | 保留；§4.4 / #8，A1/A2/A3 在 T 拍末清零 | 补上原源码检查遗漏的 a3_posHitVec；不要求新 readIndex/history 在整个窗口恒零 |
| UTAGE-14 | 保留；§4.4 / #9，table 和 bank 两层读门控 | 保留门控观测，并补上 T 当拍 gate 断言 |
| UTAGE-15 | 收窄表述；置零契约由 bpuFlushing 触发 | 删除“任意无合法读响应时均须置零”的歧义；保留窗口内 SRAM 消费者零值检查 |
| UTAGE-16 | 保留边界例外；旧 A2 组合结果可在 T 拍边沿前存在 | 不要求 T 拍 prediction/meta 全组清零；BPU redirect 丢弃仍由顶层契约承担 |
| UTAGE-17 | 保留；本地完成不能提前结束全局隔离 | 保留本地 T+129 后继续 hold bpuFlushing 的检查 |
| UTAGE-18 | 保留；§4.5 / #11，顶层 T0/T1 输出侧组合门控 | 增加 T 当拍断言，原检查已覆盖后续窗口 |
| UTAGE-19 | 保留；buffer 自身训练门控不能只依赖上游 | 对优化消失的 fire 用源码补查；动态检查真实存储无副作用，保持证据范围说明 |
| UTAGE-20 | 澄清；全窗口归零的是顶层 8 个写侧 T1 payload | 补齐 allocTaken/allocCfiPosition/trainStartPc 源码检查；不要求无使能 buffer RegNext 的无效 bits 始终零 |
| UTAGE-21 | 保留两表范围；两表 usefulReset 均来自 lowTickCounter | 保留 lowTick 非零前置、T 拍末清零及窗口保持；highTickCounter 不适用，不扩成四表 |
| UTAGE-22 | 保留；刷新改动需要正常分配/更新/衰减回归 | 保留 base/provider 错误和 useful 阻止分配矩阵及 buffer 正常场景 |
| UTAGE-23 | 保留；resetDone 必须经历真实低高握手 | 保留 T 组合低、T+129 高；不能使用恒真占位 |
| UTAGE-24 | 保留；冷态要检查 provider/hit，不能只看最终方向 | 保留独立 MicroTage 同旧分支无训练 lookup；说明 Frontend parking lookup 的范围 |
| UTAGE-25 | 保留；新上下文重训后恢复实际状态/命中 | 保留重训检查；本轮没有重跑完整 Frontend 此项 |
| UTAGE-26 | 保留；第二轮清理不能依赖上电初态 | 保留两轮顶层定向刷新及原 Frontend 场景 |
| UTAGE-27 | 保留；全局运行时关闭应保持正常预测训练 | 不能替代 HasBpuFlush=false 编译配置；原测试未强迫 tick 溢出，继续明确限制 |
| UTAGE-28 | 恢复既有映射编号；enabled RTL 编译 | 重新绑定现有 enabled lint 测试；lint 本身不代表本轮重新执行 Chisel elaboration |
| UTAGE-29 | 恢复既有映射编号；§4.7 / #13，disabled 结构裁剪 | 新增独立 disabled 产物检查；缺构建时跳过且报告保持未完成 |
| UTAGE-30 | 恢复既有映射编号；关闭后与刷新前 baseline 行为一致 | 新增独立 disabled/baseline 的明确向量回放入口；缺构建/向量时未验证；回放不等于形式等价 |
| UTAGE-31 | 新增；§4.4.1 / #14，接收端外部 aBTB 输入隔离 | 新增源码全部消费者检查及真实 MicroTage 端口定向用例；真实来源 mask 联调仍待完成 |

UTAGE-28–30 的编号此前已存在于总映射 CSV，但原功能列表和当前测试没有完整对应；本次恢复这些编号，避免将 UTAGE-28 改作外部输入隔离而破坏既有追踪。

## 新增检查与实际结果

输入隔离用例在四个 aBTB lane 上改变 valid、taken、branchType、position 及生成端口保留的其他 payload，检查 T 拍外部字段立即隔离、T 拍末 position 清理、完整 145 拍窗口（包括 T+129 本地完成以后）、override × 流水停顿/推进四种组合以及撤销窗口后的原采样时序。源码检查补充验证整组 Mux、原始输入没有绕过别名、位置比较及 metadata 消费者替换。

`participating` / `retained` 是独立 MicroTage 输入端口上的两种来源行为激励，不是实际 Bpu activeFlushMask 的联调证明。前者在短暂延迟后撤销源 valid、继续变化无效 payload；后者在整个窗口保持源 valid 和变化的数据。必须另做真实 aBTB 参与/不参与刷新组合，才能关闭 checklist #14。报告不会只凭这两个局部用例就把完整来源隔离记为通过。

| 本轮检查 | 结果 | 证据 |
| --- | --- | --- |
| 检查器回归及原有源码检查 | 32 passed，35 个依赖 DUT 的用例 skipped，新增外部输入的 3 项 deselected | `out/utage-review-20261111/unit-report.log`、`unit-report/junit.xml` |
| 原有顶层两轮定向刷新、两种 buffer 刷新、分配矩阵、enabled RTL 编译 | 5 passed，48 deselected | `out/utage-review-20261111/focused/logs/pytest.log`、`focused/proof/checks/` |
| 新输入隔离检查运行于旧构建 | 3 failed：1 个源码检查及 2 个 RTL 端口用例；均指向尚未实现隔离的旧产物 | `out/utage-review-20261111/legacy-final.log`、`legacy-final/junit.xml` |
| 新版工作树隔离源码检查 | PASS；将 position 消费者改回原始 io 的变异被正确拒绝 | `out/utage-review-20261111/source-comparison.json` |
| 功能点与 pytest 收集映射 | 31 项、0 项无映射；收集映射不表示执行通过 | `out/utage-review-20261111/utage_function_test_mapping.csv` |
| 专用报告对部分回归的判定 | INCOMPLETE，未将 5 个局部 PASS 写成完整验收通过 | `out/utage-review-20261111/focused/utage_proof.json` |

旧 RTL 的实际失败发生于 T 拍：`io_resetDone=0`，uTAGE 的 hit/taken 输出已为零，但 `io_meta_bits_abtbResult_{0..3}_valid` 仍为 1，lane 0/2 的 `baseTaken` 为 1。这个反例说明只看预测输出或 SRAM 清理不足以证明新版外部输入隔离。它是旧构建相对于新要求的差距，不是新版工作树已经仿真失败的结论。

报告已取消硬编码的“48 测试 / 27 功能点通过”判断，区分动态仿真、源码、生成 RTL 编译和配置验收；记录设计文档/checklist 的哈希，并保留运行源码与构建来源检查。对于 UTAGE-31，只有局部用例时最多为 PARTIAL；缺少真实来源 mask 联调或双配置证据时总报告保持 INCOMPLETE。

## 仍须保留的验收边界

- 从 `XiangShan-rtl-refresh` 重新生成来源可追溯的 enabled 与 disabled RTL，运行新增外部输入定向测试。当前默认 runner 继续使用旧构建，会明确失败，不能通过更换源码路径掩盖此差异。
- checklist #13 需要真实双配置生成、disabled 结构检查及独立 baseline 行为比较。运行时 `bpuFlushEn=0` 不证明编译裁剪；端口消失也不能单独证明所有内部逻辑均恢复原式。
- checklist #14 需要实际 BPU 中两种来源 mask 组合，以及新版双配置 RTL 检查。已实现接收端检查，不关闭 checklist 待办。
- 原顶层定向用例在撤销窗口前先撤销 fastTrain 并 drain 4 拍，再开始冷 lookup。因此它不能证明“fastTrain 持续有效直到撤销前最后一拍”时的释放行为。这一更强主张需要先明确上游训练协议，再增加专门用例；本次没有借新增输入隔离要求改变训练门控设计。
- 本轮没有重跑完整 Frontend 的 UTAGE-24–27，也没有取得新的功能覆盖率/代码覆盖率统计。

复现入口为 `scripts/run_utage_function_proof.sh`。完整配置验收还需要设置 `TB_BPU_DISABLED_BUILD_ROOT`、`TB_BPU_BASELINE_BUILD_ROOT` 和 `TB_BPU_EQUIVALENCE_VECTORS`（其中提供 `MicroTage.json` 的逐拍输入向量）。`TB_BPU_RTL_BUILD_ROOT` 与 `TB_DUT_BUILD_ROOT` 必须选择匹配的来源和库，不能直接把新版源码与旧库组合。
