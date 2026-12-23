# BPU 开启配置测试闭环（2026-11-11）

用户指定范围：仅运行 BPU 单模块功能测试，默认 HasBpuFlush=true，不验证 HasBpuFlush=false。按 run_function_delta_coverage.sh 运行；每轮保留结果、修改前后源码及差异。测试侧问题修正后重跑，直到所有当前功能点有真实通过及覆盖证据，或确认所选RTL相对设计的缺陷。静态基线差分属于辅助诊断，不执行关闭配置动态比较。

活动证据目录：`/nfs/home/zhoudongdong/yangzengtao/out/bpu-enabled-closure-20261111_105854`。第一轮使用用户入口的现有默认构建，后续结果与范围继续回填本文件。

## 第一轮原始结果及验收复核

`run_01/` 保留完整用户入口结果：27 passed，模块报告PASS、21/21，launcher返回0。该结果仅证明旧测试断言通过；复核不认可其为最新v3全功能验收。原断言遗漏01设计§5.2.3的最小窗口：真实Frontend的uBTB/SC/ITTAGE等组合仅保护130拍，控制器原始通过轨迹最短T+2释放；默认要求含T至少257拍。

原报告不修改；`rounds/round_01/acceptance-audit.json`和`controller-counterexamples.json`记录不接受其验收结论的原因、反例周期和原始仿真索引。每轮case日志另行归档，防止测试环境固定日志文件名被后续轮次覆盖。

## 第二轮测试修正与正向对照

- 保持同一默认开启配置构建，不修改生产Scala/生成RTL，不构建HasBpuFlush=false。
- `test_bpu_functions.py`增加真实事务至少257拍断言；现有控制器输入矩阵、随机契约、128种mask测试按v3同时等待完成与最小窗口，包含两轮重新计时及慢完成。
- 新增共享的`env/bpu_controller_reference.py`，用触发周期和256拍deadline独立判断期望，不从DUT实际退出时刻学习预期。
- `env/bpu_protocol_contract.py`采用当前16～21编号，检查最小窗口；旧6个重复检测入口并入当前测试的helper，21个功能点编号均保留。检测器注入明确属于验证环境，不声称RTL产生硬件异常响应。
- `function-list/bpu.md`同步v3的02/04/14/15/18行为及本轮开启配置范围。完整训练排空继续作为明确的集成义务，计时单测和架构提交不能替代。

修改在第一轮pytest和模块报告完成后应用；前后文件及统一diff位于`rounds/round_02/before/`、`after/`和`changes.patch`。第二轮完整入口仍执行全部当前测试，无过滤、skip/xfail或降低断言。

应用之前，先用已有新版HasBpuFlush=true控制器执行13组正向核验（包含128种mask），全部通过；结果见`rounds/round_02/precheck-result.json`，刺激/采样/波形保留。此证据仅用于确认控制器检查预期合理，不能当作完整BPU或FTQ旧训练排空通过。

第二轮完整执行结束：19 failed、2 passed，420.55秒，0 skip、0 error；模块报告FAIL，完整通过0/21。19条失败全部是同一最小窗口缺失。所选旧控制器仍按resetDone直接退出，独立反例保护仅2拍，真实Frontend反例保护130拍，最新v3要求至少257拍。

按用户指定条件，确认默认所选RTL相对最新设计的缺陷后停止修测试循环。不得把默认旧产物问题扩大为最新源码缺陷：XiangShan-rtl-refresh已经实现计时，其已有开启配置控制器通过13组正向对照；本轮没有验收最新源码完整Frontend或真实FTQ训练排空。

功能点结果见活动目录的bpu_function_point_results.csv，问题报告见FINAL_REPORT.md和confirmed_rtl_issue.json。失败轨迹、原生代码覆盖和波形完整保留；失败checker记录不计为通过覆盖，归档核对确认没有testcase/run串用。两轮入口返回码与静态delta状态见各自launcher-result.json及run_0*/delta_coverage.json；静态delta不替代功能验收。
