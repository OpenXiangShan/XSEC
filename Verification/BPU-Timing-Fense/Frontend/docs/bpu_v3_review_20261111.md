# BPU v3 功能点与测试文件复核（2026-11-11）

结论：现有清零、有效授权隔离、完成握手、冷查和重训的主体划分合理，可以保留；当前功能表与测试不能直接作为最新 v3 的完整验收。必须优先修改 BPU 顶层的最小窗口要求和旧时序断言，补真实 FTQ 旧训练排空，保留并在对应新构建上复验外部输入隔离；另为编译配置、CSR 和 FENCE.TIME 保留独立系统验收。当前 BPU-09/11 重复，不应计成两个独立义务。

本次是全表复核及定向核验：12 份有效功能表共 **382 项**，实际收集 **1081 个 pytest 节点**，修正映射后 **0 项无映射**。该数字表示需求到测试的关联，不表示382项执行通过，也不证明172项实施 checklist 已验收。

## 依据与范围

直接使用用户指定的工作区 `BPUFlush/RTL-SPEC-v3` 和 `CheckList/BPUFlush-kmh-v3` 全部14组文件，包含当前未提交修改；不是只读取 Git HEAD。文档仓库 HEAD 为 `b8f132c`（2026-11-03 22:09:53 +08:00）。实际文件 SHA256 和副本见 [review_manifest.json](../../../../../../out/bpu-v3-review-20261111/review_manifest.json)。

功能点来源为 `XiangShan-BPU/function-list` 当前12份模块表。`ubtb-test-implementation.md` 是复核说明表，不重复计入功能点分母。当前模块表多处明确仅验收 `HasBpuFlush=true`；本次保留此既有范围，不擅自恢复已停用的关闭配置编号。00和各模块 checklist 中的双配置/三配置义务仍作为整套设计的独立待验收项，不能将“本轮范围外”写成“已通过”。

同目录旧专项报告有历史数量和当时结论，只有与当前功能表、构建、需求哈希和运行范围一致的证据才能引用。本次没有把旧通过数直接累加为最新设计通过率。

## 逐模块判断

| 模块 | 当前项数 | 合理性判断 | 测试文件处置与边界 |
| --- | ---: | --- | --- |
| BPU | 21 | 主体合理；02/04/14/15/18需修订或补强，09/11重复 | `test_bpu_functions.py` 必须修改；参考模型、固定周期序列、128种mask流程、协议检查都需包含最小窗口。新增真实BPU/FTQ排空证据。 |
| uBTB | 34 | 当前全字段/PLRU清理、匿名T1有效授权隔离与完成解耦合理 | 保留现有模块断言和适用配置收集；总映射漏报11/18/34已修复。另做最新顶层集成。 |
| aBTB | 39 | 当前全表、dirty+shadow、功能/影子PLRU、sticky PC-only合理 | 保留最近已补强的实际resetDone和predCtrl检查；本地人工窗口不等于默认257拍顶层集成。 |
| mBTB | 40 | 本地清理、Entry/Counter独立写回及释放消费边沿合理 | 保留修订后的MBTB-37；新响应对齐前允许文档说明的本地旧holdRead错配，不能无条件规定下一拍miss。顶层结果采纳另验。 |
| uTAGE | 29 | UTAGE-31新增接收端隔离有明确依据；其余主体合理 | `test_utage_functions.py` 的新严格断言保留；默认旧构建不满足新输入隔离，需匹配新生成RTL并补实际aBTB mask组合。 |
| TAGE | 29 | TAGE-30隔离mBTB result和positions合理 | `test_tage_functions.py` 保留消费者检查和冷表正向对照；既有旧构建失败需在新构建复验，不能降低断言换取通过。 |
| SC | 28 | SC-15输出采用边界、SC-28外部输入隔离合理 | `test_sc_functions.py` 保留严格断言；现有旧构建记录15/28失败，需对应新版RTL复验及真实来源mask组合。 |
| ITTAGE | 44 | 按共享WriteBuffer最新勘误后的授权失效契约合理 | 保留`test_ittage_functions.py`当前dirty+shadow清理、全窗写回阻断、同址重写；不恢复entries/内部PLRU必须物理清零的旧误判。 |
| RAS | 36 | 指定栈数据/指针/旁路清理及合法无效payload区分合理 | 保留当前在途commit、redirect及释放边界检查；RAS-34属于上游排净依赖观察，不能当作“旧redirect已被阻断”的通过证据。 |
| uRAS | 38 | 当前接收端中性化、控制继续推进、释放边界合理 | 保留已修订的`test_uras_functions.py`，使用新版专用构建；原“窗口内接收真实call/return”的旧预期不可恢复。BPU共用套件仍独立验收。 |
| PHR | 22 | 当前direct redirect、pending落盘、各级folded/meta及训练历史隔离合理 | 保留开启配置闭环后的`test_phr_functions.py`；PHR-21必须区分已有RTL lint/运行和新elaboration。 |
| CommonHR | 22 | 保留新S0占位、窗口中继续重建、S0仅T屏蔽/S3全窗隔离合理 | 保留逐拍模型和必要bin门槛；CHR-03/11需要8槽PC和写回关联，缺观测继续INCOMPLETE，不要求整窗冻结或全队列PC清零。 |

逐项判断、依据、测试处置和映射变体数见 [point_review.csv](../../../../../../out/bpu-v3-review-20261111/point_review.csv)，共382行。实现 checklist 逐条原状态见 [checklist_inventory.csv](../../../../../../out/bpu-v3-review-20261111/checklist_inventory.csv)，共172行；“已完成”仅为原实施状态。

## 必须优先处理的差异

### 1. BPU完成条件已经增加最小刷新窗口

v3 01 §2.3.2/§5.2.2/§5.2.3以及checklist #19明确：设最慢本地完成为T+d，`k=max(d,minWindow)`，T+k当拍仍保护，T+k+1进入done并撤销窗口。默认minWindow=256，含触发拍隔离电平至少257拍；waiting等待不计时。计数饱和、下一事务重新计时，窗口内额外redirect不重置。聚合resetDone不能混入计时条件。

当前问题可直接定位：

- `function-list/bpu.md` BPU-02漏了minWindow>=2参数约束；BPU-04仍写“无固定延时”，没有k=max(d,minWindow)；BPU-14只写聚合完成后释放；BPU-15未列真实训练排空验收。
- `tests/test_bpu_functions.py::test_bpu_top_level_input_acceptance_matrix` 固定状态序列在resetDone首次拉高时就期望done。
- `test_bpu_controller_cycle_contract` 的参考状态转移只检查resetDone；`test_bpu_acceptance_all_masks`固定期望短序列中已释放；`test_bpu_top_level_illegal_protocol_detection`固定索引期望done。这些都需要修改。
- `env/bpu_protocol_contract.py::FlushProtocolMonitor` 没有最小窗口参数或计时；`env/bpu_flush_observer.py::assert_latest_transaction`主要检查状态序列和单拍脉冲，没有最早释放门槛。

建议扩展现有控制器场景，覆盖2/7/256三个参数，done早到/边界/晚到、饱和、忙时请求/redirect、硬复位和连续事务。参数应来自真实构建；对旧构建应保留明确的历史契约归属，不能把新要求静默套给旧RTL后称为生产缺陷。旧BPU-35～41所述全局预测隔离及分组提前恢复不属于用户指定00～13范围，不应重新强制加入本轮模块验收。

### 2. 最小窗口计数正确不等于旧训练已排净

01 §5.2.3的236→256是工程预算。checklist #19仍要求完整链路：`ResolveQueue → FTQ.trainCache → BPU.io.fromFtq.train`。需保留每条旧训练的来源/身份，构造ResolveQueue积压、trainCache满、TAGE/SC bank冲突，覆盖仅uBTB、仅ITTAGE、全部可配置项关闭及全刷，并确认旧训练通过真实ready/fire消费、释放后不再污染已刷表。

不能靠关总train.ready伪造排空；不能只看fence前序指令已提交。预算明确不包含`CommitQueue → commit`，也不能因此自动证明RAS-34的迟到redirect依赖已解除。当前单模块手工保持bpuFlushing、控制器端口刺激和普通架构提交恢复均不能替代上述集成证明。

### 3. 新外部输入隔离要求必须保留，构建要对应

| 接收模块 | 需求 | 窗口中必须隔离的数据 | 保持原语义的控制 |
| --- | --- | --- | --- |
| uTAGE | 05 §4.4.1 / checklist #14 / UTAGE-31 | abtbPrediction整组及abtbPosVec | overrideValid及流水推进 |
| TAGE | 08 §4.4.1 / #16 / TAGE-30 | fromMainBtb.result整组及s1_positions | stageCtrl、override等 |
| SC | 09 §4.4.1 / #15 / SC-28 | mbtbResult及providerTakenCtrs整组 | 后续选择和原采样条件 |
| uRAS | 07 §4.2.1 / #7 / URAS-36～38等 | fullRetAddr归零，specIn/override.bits地址位置归零、动作中性化 | overrideData.valid、hasRedirect、stageCtrl |

隔离使用接收者自己的bpuFlushing，包括T当拍和本地done后的尾部，不依赖来源是否刷新。必须检查真实消费者，只有最终预测无效或SRAM为零不能证明输入隔离。独立模块的两种来源激励不能冒充真实BPU中来源被选中/未被选中的mask联调。

`run_function_delta_coverage.sh`中除uRAS外默认仍选择`out/bpu-function-observe-20261015`；`env/bpu_rtl_dut.py`直接运行的默认又指向更早的20260909构建。最新工作树源码存在某项修改，不等于所用动态库包含修改。应统一新构建、manifest绑定源码、RTL及完整Frontend动态库，保留旧构建失败记录。本轮复核没有以更换静态源码路径掩盖旧动态库差异。

### 4. 完整设计还有当前模块开启范围外的验收义务

00 checklist #4、01 #18及02～12各编译裁剪项需要独立编译配置证据；不能用运行时bpuFlushEn=0代替HasBpuFlush=false。按00 §5.1～5.3保留disabled、sticky默认关闭、default-on三配置生成和CSR验收；关闭态结构与基线行为比较的结论必须限定实际证据。

当前`bpu.md`明确不列编译开关，并未完整承接CSR bit[7]/bit[14:8]的复位值、sticky写1后不能写0、普通子使能可改写以及两拍控制传播的系统验证。应在共用配置/CSR验收中单列，避免给每个模块重复增加同一批用例。PHR-22/23、CHR-22/23、MBTB-44～46等已退出当前模块范围的编号不复用。

13 FENCE.TIME具有独立checklist，但当前12份功能表和对应测试入口没有完整承接。应单列指令/系统测试，至少包含：合法编码及立即数从Decode/Rename到Fence FU的保持；全部16种VM/SD/AS/Priv标志（仅Priv或全0不发BPU请求，AS/SD/VM任一为1发请求）；不排空Store Buffer/Uncache、不失效ICache；与fence.i的单拍合并及保留fence.i原语义；顺序执行和提交redirect；关闭配置非法指令及裁剪。向Frontend直接驱动bpuFlush只能验收后半段，不能替代指令链路。

### 5. 修正分母、映射和历史说明

BPU-09和11是完全相同的归约条目。保留历史编号并合并追踪更稳妥；当前382是原表有效行数，合并此重复后为381个现有条目义务，仍不是完整00～13需求分母。BPU-16～21是验证环境协议检测义务，注入checker的异常不应算作DUT硬件异常响应通过。

总映射工具原先只从nodeid找编号，漏掉function_points标签和uBTB语义数字命名，误报BPU-01～08/13、UBTB-11/18/34共12项无映射。本轮已修改`scripts/report_bpu_function_tests.py`，复用campaign已有的item_points收集规则，保留精确ID匹配，且仍对真正缺失的ID返回非零。另补充source_clear分类，避免aBTB源码清零检查被归为DUT仿真。

`docs/bpu_function_tests.md`的旧42/52等数量和BPU-35～41门槛说明已更新；当前数量来自本次收集。README旧“冻结RTL中TAGE/SC/ITTAGE/RAS全部blocked”不再作为当前所有测试入口的结论。报告必须分别列源码、生成RTL编译、独立模块、完整Frontend和系统指令证据，不能累加成同一种通过数。

## 本轮验证与实际修改

| 核验 | 实际结果 | 证据 |
| --- | --- | --- |
| 修改前全表映射 | 382项、1081节点；误报12项无映射，返回非零 | `out/bpu-v3-review-20261111/mapping.log`、`function_test_mapping.csv` |
| 修改后全表映射 | 382项、1081节点、0项无映射；只收集，不执行 | `mapping-fixed.log`、`function_test_mapping_fixed.csv`及正式映射CSV |
| 缺失项负向核验 | 临时目录仅给bpu.md加BPU-99；精确报告该1项缺失，返回1 | `mapping-negative.log`、`mapping-negative.csv`；正式功能表未加入99 |
| 现有BPU时序测试对新版RTL | **1 failed**，第8号状态期望done=3，实测flushing=2；属于旧测试断言不符合v3 | `controller-junit.xml`、`controller-pytest.log`、`controller-proof/` |
| 新版控制器最小窗口定向实验 | **8组PASS**：4种mask × done在T+1或T+260；早完成T+257释放，晚完成T+261释放，计数饱和及忙时请求/redirect不改变本事务mask/窗口 | `controller-window-result.json`、`controller-window-proof/`、临时可重放脚本 |

新版控制器实验选用`out/uras-review-20261111/validation/proof/bpu_rtl/build`已有生成产物，含8位windowCnt；旧默认20261015产物没有该计数。真实生产模块端口激励和只读观察，没有修改生产Scala或生成RTL。8组实验仅证明该控制器配置的时序，不是完整BPU聚合、真实队列排空、其他minWindow参数或完整Frontend回归。

本轮实际修改限于总映射工具、正式映射CSV、当前入口说明和本复核报告；功能表及各功能测试的行为断言保留，待按上述明确差异修订。没有为使测试通过而修改RTL、放宽外部输入隔离或将失败改成skip/xfail。

完整382项映射、逐点处置、172项实施状态、输入哈希、源码副本与本轮定向实验集中保存在工作区`out/bpu-v3-review-20261111/`。本轮没有执行全部1081节点、重新生成整套RTL、运行系统FENCE.TIME/CSR或取得新的全套覆盖率。
