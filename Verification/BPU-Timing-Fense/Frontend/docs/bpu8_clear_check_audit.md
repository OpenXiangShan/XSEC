# BPUFlush 清理检查修改说明

更新日期：2026-12-23。

最终有效回归结果：486 项检查，481 通过，5 项为此前已确认的 ABTB-001；BPU 对齐清单后全量复跑 71 项通过，公共断言单元测试 15 项通过。完整回归与复跑结果在校验未变文件的 SHA-256 后合并，新增清理检查没有新增失败。

**需要修改，现已补强测试。刷新目标值按源码确定，可以是 0，也可以是非零初值。**

最初复核记录已保存在本轮的 [before 快照](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/data/bpu8-clear-check-fix-20261223T014328Z/before/docs/bpu8_clear_check_audit.md)。各轮测试结果、修改快照和补丁见[本轮记录](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/data/bpu8-clear-check-fix-20261223T014328Z/REPORT.md)。

## 检查方法

- `restored(before, after, pattern, expected)` 要求选中的每个字段在刷新前不等于目标值，刷新后等于目标值，默认目标值为 0。
- SC 阈值传入目标值 `1130`；RAS 先按源码常量核对初值，再记录逐字段目标，`tosr.flag=1`、`tosr.value=31`。
- 不能同时建立的前态用不同场景验证。`RestoreCoverage` 在每次刷新检查全部目标值，并累计真实变化的字段；结束时强制检查没有遗漏。一个字段一直处于初值不能蒙混通过。
- 寄存器按指定刷新沿采样，SRAM 等扫描完成，CommonHR 按两拍恢复时序检查。已有正常端口读回检查继续保留。

公共断言位于 [runtime.py](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/bpu8/runtime.py)，通用缓冲场景位于 [scenarios.py](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/bpu8/scenarios.py)。

## 各模块改动

| 模块 | 修改内容 | 测试入口 |
| --- | --- | --- |
| μBTB | 增加 CALL 前态，让保留的表项字段和命中选择寄存器均经历非初值恢复。 | [ubtb](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_ubtb_functions.py:143) |
| aBTB | 存储填入非零 RAS 属性，逐行逐路读回，再检查扫描清理；保留原缺陷复现条件。 | [abtb](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_abtb_functions.py:120) |
| μTAGE | 补齐所有 useful 计数器、缓冲字段和指针的非初值前态；新增表存储逐行读回及清理测试。 | [utage](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_utage_functions.py:109) |
| μRAS | 分别建立 push、pop 和 isCanUse 的可达前态，验证 redirect 后失效。 | [uras](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_uras_functions.py:100) |
| mBTB / VictimBTB | VictimBTB 全表项字段、S2 选择及预测先有效；mBTB 主存储逐行逐路写入读回，快照状态先挂起再清理。 | [mbtb](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_mbtb_functions.py:182) |
| TAGE / TageWriteBuffer | 五类缓冲标志逐槽检查；延迟写有效位先为 1，useful 扫描指针在进行中的场景先非零，再重启。 | [tage](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_tage_functions.py:175) |
| SC | 8 路阈值分别偏离 1130 后恢复 1130；延迟写有效位先为 1；存储和保持输出补逐项前后检查。 | [sc](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_sc_functions.py:104) |
| ITTAGE | 全部 region valid 先有效再失效；新增所有表的逐行读回、扫描清理，useful 从保留的训练读口验证，并覆盖后台清理 active/set 指针的非初值恢复。 | [ittage](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_ittage_functions.py:132) |
| RAS | 多场景记录 170 个被观察字段的真实恢复证据，结束时要求没有遗漏；包括 tosr 恢复非零初值。 | [ras](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_ras_functions.py:176) |
| PHR | 随机历史同时使 S0/S1 折叠历史非零，并明确检查两个指针值和 pendingValid 的恢复；dense 场景覆盖物理历史。 | [phr](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_phr_functions.py:126) |
| CommonHR | 分别检查主历史、debug 历史、IMLI、redirect 暂存及各级流水历史的非初值恢复，保持两拍恢复时序。 | [commonhr](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_commonhr_functions.py:142) |
| BPU 顶层 | 通过 FTQ 正常训练建立旧 taken 预测；验证窗口隔离、mask 选中清理和未选中保留。 | [bpu](/nfs/home/zhoudongdong/yangzengtao/XiangShan-v3/src/test/python/Frontend/tests/test_bpu_functions.py:222) |

FallThrough 保持原有 PC 保持及顺序目标检查。它没有刷新清 PC 的要求，因此没有增加错误的清零断言。

## 保留的合法边界

- 部分占用场景只要求已占用槽位有有效前态；满占用场景逐槽检查。
- clean shadow 场景允许 dirty 在刷新前已经为 0，要求有效 shadow 被失效。
- CommonHR 队列内容、ITTAGE region 内容及源码允许保留的 payload 不额外要求全清；检查它们不能以旧有效状态影响新上下文。
- 整核 RTL 已裁剪的信号不伪造观测，例如 PHR 的部分指针 flag。ITTAGE 的 useful 通过保留的训练读口核对。
- `done_trace()` 继续用于完成时序检查，不单独证明旧状态已清理。本轮没有将源码检查或冒烟测试升级为完整功能覆盖。

本轮绑定开启版整核 RTL `XiangShan-timing-fense-8b59bf5/build-bpu-flush-on-fullcore`，baseline 为 `XiangShan-kunminghu-v3-6053167`。没有修改生产 RTL，也不执行 FENCE 指令测试。

完整回归还发现了清单映射过期：当前目录共 339 条，BPU 共 46 条，已移出 `CFG8-05/06/10`。测试已将仍适用的开启态源码检查合并到 `CFG8-04`，新增实际开启态端口与控制器的生成结构检查。关闭版及 baseline 比较继续执行，作为独立参考证据，不计入开启态正式功能点的覆盖。
