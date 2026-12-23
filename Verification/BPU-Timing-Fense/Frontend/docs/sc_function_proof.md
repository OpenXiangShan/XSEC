# SC 功能点动态验证

验收规格为工作区 `XiangShan-BPU/function-list/sc.md` 当前的 SC-01～SC-28。SC-28 是 2026-11-10 按设计 §4.4.1 新增的外部输入隔离义务，历史删除的同编号证据不继承。所有场景固定 HasBpuFlush=true，不验证关闭配置。测试只修改 Python 验证代码与只读 RTL 封装，不修改生产 RTL。

从 `XiangShan` 根目录运行：

```bash
bash src/test/python/Frontend/scripts/run_sc_function_proof.sh -q
```

默认使用 `out/bpu-function-observe-20261015` 的生成 RTL 和 Frontend 动态库；可同时设置 `TB_BPU_RTL_BUILD_ROOT` 和 `TB_DUT_BUILD_ROOT`。Frontend 会检查两者的 RTL、源码版本、观察配置和动态库哈希是否一致。`TB_SC_RUN_DIR` 可指定新的结果目录，已有结果不得覆盖。

脚本默认设置 `TB_BACKEND_RANDOM_SEED=1`，可显式指定其他种子；实际值记录在 `campaign.json` 和训练端点证据中。随机种子用于重放后端调度，不替代多种子验证。

| 范围 | 动态用例 | 验证内容 |
| --- | ---: | --- |
| 8 个 ScTable 实例 | 40 | 每实例独立验证普通/bias 首尾 way 与行、扫描反压、T 拍旧写、全部 buffer 槽、预测/训练 bank mask |
| Sc 训练矩阵 | 1 | 128 组条件组合，以及非条件分支/MBTB miss；比较数值 counter、threshold 更新和过滤结果 |
| Sc 完整模块 | 22 | 16 SRAM 并行扫描、8 threshold 非初值后恢复、五类读门控、88 路响应、完整预测/训练 payload、T0/T1/T2 边界、有读/无读响应边界、恢复、重复刷新逐轮 payload/bank-mask，以及两类外部输入隔离 |
| 真实 Bpu | 6 | SC 未选中时的静默保持和活跃读训；按普通物理写事务维护 SRAM scoreboard；SC 选中时 mBTB/TAGE 四种来源刷新组合及真实输入消费者隔离 |
| 完整 Frontend | 1 | 两轮真实 provider-qualified 方向改变、SC-only flush、全数组清零、精确完成、独立冷态 lookup 和重训 |

另有 15 项源码补充检查、11 项检查器单元测试和 7 项训练收尾回归；均不能替代动态功能点证据。组件采用真实生产端口和现有 MBIST 预填，不增加状态写端口，不 force/deposit。阈值初值从实际初始化状态采集，不假设为零。Frontend 训练在保持指令字节不变的前提下切换分支结果模式，要求有效 S3 中 provider 有效、SC 被采用且方向与 TAGE 不同；仅被采用不算方向修正。

Frontend 每轮结束还要求八张表的当前 SRAM 均存在非零状态：通过生产控制端口短暂关闭 SC 新请求，redirect 至已有 NOP 区，等待恢复稳定并排空写缓冲，再恢复原 SC 使能并重新检查 SRAM。迟到更新若将某表抵消回零，必须继续真实训练；不能用历史非零值或尚未提交的 buffer 状态替代当前 SRAM。后续 flush 和冷态 lookup 使用恢复后的 SC 使能，原有全数组、门控和精确 T129 断言保持不变。各次训练端点保存在 `sc_provider_events_*.json`，训练前置条件不足仍判失败，分类为 `RTL_STIMULUS_BLOCKED`。

覆盖定义由 `env/bpu_sc_proof.py` 中的 `REQUIREMENTS` 决定，不能靠给同一测试添加多个标签证明覆盖。每条证据记录激励前置条件、运行时断言、事件计数、实例、构建 ID、规格及测试源码哈希和原始数据目录。ScTable 场景要求全部 8 个实例，SC-21 额外要求两种 bank conflict。

输出目录中：

- `junit.xml`、`pytest.log`：本轮测试结果；Frontend 的 `case.log`、`waveforms/`、`coverage/` 保留完整 DUT 证据。
- `modules/`：只读封装、接口/构建信息、可重放激励和压缩周期样本。
- `work/`：Frontend 构建来源、训练 trace 和两轮 `sc_provider_events_*.json`。
- `funcov/sc_proof/*.sc-proof.json`：逐用例证据。
- `funcov/sc_proof/sc_requirement_summary.json`、`.csv`：当前规格和当前 run 的 28 点结论及缺失场景。

默认启用 `TB_SC_REQUIRE_FULL_PROOF=1`。pytest 全通过且 28 点全部 `PROVED` 才算本套验收通过；跳过、旧 run、旧规格、缺实例、混用构建、失败或缺少前置条件都会阻止全覆盖结论。单独运行组件用例只能形成部分证据。pilot 功能覆盖率仅作事件诊断，SC 单拍选择逐有效 S3 采样，不能用 pilot 百分比替代逐点验收。

SC-28 的两个接收端场景保持原始输入活跃并变化，采集 T 到本地完成后尾部窗口的消费者值，覆盖停顿/推进和释放采样。失败时保留全窗反例；不得通过新增输出门控、跳过旧构建或删除断言掩盖 RTL 输入直通。SC-28 还要求真实 BPU 的 mBTB/TAGE 各自参与和未参与刷新共四种 mask 组合：真实训练建立 mBTB 命中与 TAGE provider，检查 mask 下发、全窗消费者隔离、T+129 本地完成后的尾部隔离、流水停顿/推进及 override；未刷新的来源必须实际活跃并改变输入。接收端和全部来源组合都通过才计为 SC-28 PROVED。
