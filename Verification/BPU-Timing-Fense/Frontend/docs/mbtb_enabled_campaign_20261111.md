# mBTB enabled单模块验证闭环（2026-11-11）

本轮使用用户指定的 `run_function_delta_coverage.sh` 入口，**HasBpuFlush=true 下 MBTB-01～40 全部通过且有动态覆盖证据**。完整计划96项，实际执行96项，96 passed、0 failed、0 skipped，模块报告 PASS（40/40）。未发现本次范围内的RTL缺陷。

本轮选定构建仍为 `out/bpu-function-observe-20261015`，源码绑定为 `XiangShan-timing-fense-build-source-25594aa-20261015`。实际配置为2 AlignBank × 4 InternalBank × 4 way、256 set、Lru。此前已核对mBTB实现及共用WriteBuffer/ReplacerState与新版工作树一致。本轮没有修改生产Scala/RTL，也没有运行HasBpuFlush=false。

## 范围调整与执行

按本次用户要求，从功能表和默认测试集合移除之前扩入的MBTB-44～46及disabled测试；enabled RTL编译保留为不挂功能编号的补充检查。原始文件、修改patch、每轮源码快照和全部结果均归档，不改写先前v3复核产物。

在 `/nfs/home/zhoudongdong/yangzengtao/XiangShan` 执行：

```bash
ONLY_MODULE=mbtb \
RUN=/nfs/home/zhoudongdong/yangzengtao/frontend_runs/mbtb_enabled_campaign_20261111_101343/round_01 \
bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh
```

`ONLY_MODULE`直接作为命令环境变量传给bash，确保子进程收到mbtb选择；裸shell赋值若未export，可能使脚本使用其默认phr。

| 轮次 | 修改/原因 | 结果 |
| --- | --- | --- |
| round_01前 | 用户限定enabled范围；移除disabled配置项及测试，保留enabled lint | 96 passed，40/40功能点PASS；pytest_rc=module_rc=delta_rc=0 |
| round_01后辅助检查 | 将独立HTML报告同样限定enabled范围，并以runner完整证据复核结果授权PASS；重新生成映射 | 报告单元检查3 passed；40点、0无映射 |

本轮无DUT测试失败或缺失动态证据，因此没有掩盖失败、放宽DUT断言，也无需进行第二轮完整仿真。辅助报告工具修改没有改动激励或断言；重新校验了本轮全部动态证据后生成报告。

## 测试和动态证据

| 类别 | 数量 | 结果 |
| --- | ---: | --- |
| 完整Frontend train→flush→retrain | 1 | PASS |
| InternalBank SRAM/buffer/Queue场景 | 28 | PASS |
| 独立CounterQueue | 9 | PASS |
| Replacer / ReplacerState | 2 | PASS |
| MainBtb顶层流水场景 | 25 | PASS |
| 源码契约 | 29 | PASS，仅补充动态证据 |
| 功能映射完整性 | 1 | PASS |
| enabled生成RTL编译 | 1 | PASS |

65个真实仿真记录均绑定本轮源码、构建、逐拍采样、覆盖数据和波形；留存65个DAT和65个FST。逐点审计确认40个功能点每项都有通过的动态测试与有效仿真记录，未用源码检查或编号映射代替动态验证。模块报告错误列表为空，未绑定覆盖文件为0。

Frontend `bpu_context_flush_flow` 为3/3（armed、triggered、recovered）。Frontend的mBTB taken/taken_count/target_align等通用事件bin未全部命中；它们是Frontend观察范围的附加指标，不等同于mBTB刷新40项功能覆盖。例如重训、独立回写与命中恢复由MainBtb定向测试的消费边沿及物理数据断言直接验证。

## 覆盖口径和剩余限制

本结论是**文档功能点场景覆盖40/40**，不宣称所有正常预测算法分支、任意参数或原生代码插桩点100%。原生line/branch/expr/toggle按具体构建和实际RTL文件分开保存在模块报告，不跨构建拼接。

原runner的精确静态增量诊断也执行完毕且命令返回0，但 `delta_coverage.json` 的 `signoff_status=BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE`，语法解析状态DEGRADED。其范围为完整Frontend基线/修改构建差分，包含其他预测器，且缺少部分插桩证据；不能据此声称整个Frontend增量签核通过，也不能把这些缺口当作已证实的mBTB RTL功能缺陷。本次未篡改或豁免该状态。

HasBpuFlush=false、双配置裁剪、未使用Plru及其他参数组合按用户范围不验收。本轮也不宣称形式证明。

## 全部产物

归档根目录：`/nfs/home/zhoudongdong/yangzengtao/frontend_runs/mbtb_enabled_campaign_20261111_101343`。

- `campaign.json`：每轮命令、修改、返回码及结论。
- `initial_sources/`：本次修改前文件。
- `changes_01_scope.patch`：第1轮前范围调整。
- `changes_02_reporting.patch`：第1轮后辅助报告及映射修改。
- `round_01.console.log`、`round_01/logs/pytest.log`：完整执行日志。
- `round_01/module_report.html`、`.json`：原runner模块报告，PASS 40/40。
- `round_01/mbtb_coverage_report.html`、`.json`：按本轮完整证据复核的补充报告。
- `round_01/junit/mbtb.xml`、`function_point_plan.json`、`selected_test_plan.json`：完整执行计划和结果。
- `round_01/sources/`、`source_snapshot.json`：本轮源码与哈希。
- `round_01/proof/`、`coverage/`、`waveforms/`：逐拍激励/采样、仿真索引、原生DAT/FST。
- `round_01/delta_coverage.json`、`.html`：完整静态增量诊断及其未完成签核状态。
- `enabled_function_audit.json`：40项逐项动态证据索引审计。
- `mbtb_function_test_mapping.csv`：40项、91条映射关联、0项无映射。
- `aux-unit-rerun.log`、`aux-unit-final.log`：辅助报告回归各3 passed。

辅助检查的原始失败也保留：`aux-unit.log` 是首次命令未创建basetemp父目录引发的tmp_path setup错误；创建父目录后以新目录重跑通过。`stale-mapping-check.csv`/`mapping-check.log` 是对旧v3文档快照收集得到的44～46缺失记录；改用本轮40点文档快照后0无映射。它们不属于DUT失败，也未替换本轮96项测试结果。

归档复核补记：原runner于本轮结束时生成的报告为PASS且错误列表为空。随后其他工作修改了`env/ubtb_verification.py`（仅增加uBTB valid断言），以当前工作区重验时共享检查器因该文件与冻结快照不同而返回INCOMPLETE，记录保存在`postrun-revalidation.json`。mBTB未导入该uBTB专用文件，本轮mBTB功能表与激励/断言文件哈希仍与执行快照一致；未修改、还原或豁免其他工作的文件。补充HTML使用原runner的40/40通过结论，并重新核对其归档计划、样本、波形、DAT、构建记录及源码快照的全部保存哈希；不把当前工作区重验拒绝改写成通过。原始报告和拒绝记录均保留。
