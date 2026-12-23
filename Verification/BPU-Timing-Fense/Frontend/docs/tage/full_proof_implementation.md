# TAGE 模块、BPU 与配置验收

2026-11-10 按当前 v3 TAGE SPEC/checklist 复核。模块规范为 `function-list/tage.md` 的 TAGE-01～28 加 TAGE-30，共 29 点；TAGE-29 保留为独立 BPU mask 补充，TAGE-31/32 保留为关闭配置验收，避免旧编号改义。逐项结论及本轮实测见工作区 `XiangShan-BPU/XiangShan-BPU/tests/08-TAGE功能点复核-20261110.md`。

| 套件 | 入口 | 证据范围 |
| --- | --- | --- |
| module / document | `tests/test_tage_functions.py` | 29 个模块点的全部必需子要求 |
| bpu | `tests/test_bpu_tage_functions.py` | TAGE-29 quiet、active、selected_dispatch |
| frontend | `tests/test_frontend_tage_integration.py` | 独立 01/24/26/27/28 集成补充 |
| static | `tests/test_tage_source_contracts.py` | 源码契约与规范编号，不替代仿真 |
| config | `tests/test_tage_configurations.py` | 关闭配置结构、基线回放等价 |

入口为 `scripts/run_tage_function_proof.sh --suite <名称>`。应显式设置 `TB_BPU_RTL_BUILD_ROOT` 绑定所需构建，不根据目录名或旧日志推断最新设计已实现。`--check-config` 只发现拓扑与构建身份，不生成双配置 RTL。

TAGE 自身负责扫描、buffer/流水/策略清理、整窗隔离、本地 done、冷态查询与重训。独立模块手动延长 bpuFlushing 只证明本地接口契约。BPU mask 快照、分发、真实参与者归约及来源是否参与刷新需要 BPU 证据。完整 Frontend 的自然训练、FTQ 与 golden trace 不混入模块证明。

表级 01/03/04/05/07 共用同一真实扫描事务，06/12 共用旧写边界事务，每点分别记录 precondition/event/assertion。每个实际 table 实例均须证明，不能由同 module 类型的另一个实例代替。MBIST 仅通过既有端口预置 SRAM；wrapper 为只读观测，不 force 内部状态。正常学习与重训通过真实训练接口验证。

TAGE-19 增加全部训练级同时在途的 payload 场景，按 SPEC 的 T1 9、T2 10、T3 10 组检查 T after 清零。当前生成 RTL 优化掉 `t3_startPc/t3_useMeta/t3_mbtbHitMask`，报告明确列为 source_only；其余 26 组动态检查。若硬件仍保留而观测缺失则 BLOCKED。3 个源码检查覆盖全部 29 组，不能把源码检查当成被优化状态的动态证据。

TAGE-30 分为 result 与 positions 两条独立必需证据。冷 SRAM 下 `meta.altOrBasePred` 观察真实 base taken 消费；零 PC/history 下 `s2_tag` 观察真实 position 消费；先运行未刷新正向对照，再覆盖窗口、S1 推进/停顿、本地完成后尾段与释放。S2 控制端口仅在生成 RTL 保留时驱动；当前构建已优化掉该未使用端口，不能宣称完成独立 S2 控制组合验收。源码检查补充审查整组 Mux 与原始消费者引用，不能仅凭 prediction.valid=0 推断输入隔离。当前旧构建缺少隔离，新增断言应正常失败，不 skip/xfail。模块结果不能证明真实 BPU 的 0x59/0x79 两种来源刷新组合已覆盖。

触发拍检查区分两沿：T before 读、训练、入队已关闭，旧 provider/S2 数据可由 redirect 丢弃；T after 寄存器清零。只检查有效 fire，不要求其 RegNext 旧值立即复位，也不要求未被 fire 授权的组合分配候选归零。Entry buffer 的 data/PLRU 可保留，dirty/shadowValid 必须失效。周期 useful reset 仍可接收入队；context 窗口才禁止普通入队。

记录保留 `tage-function-proof/v2` 格式；新增 `contract_hashes` 绑定功能点文档、v3 SPEC 和 checklist。旧记录缺少该字段或任一需求文件变化均不混入当前汇总。分别输出 `tage_module_proof`、`tage_bpu_proof`、`tage_frontend_proof` 和文档汇总 `tage_function_point_proof`。完整门禁要求同一 run、契约与构建；静态、配置或可选集成通过不会补齐缺失的模块动态证据。

`TB_BPU_SAMPLE_FORMAT=compact` 保留两沿全部数值。`TB_ENABLE_FST_DUMP=0 TB_ENABLE_DUT_COVERAGE=0` 可关闭大型波形及原生覆盖率，不影响逐拍 stimulus/samples；未采集覆盖率时不得宣称代码覆盖率闭环。
