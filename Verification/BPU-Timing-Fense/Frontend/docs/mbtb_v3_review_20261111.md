# mBTB v3 功能点与测试复核（2026-11-11）

结论：MBTB-01～40 的主体划分合理，继续保留。功能表需要修正版本依据和保护窗口口径，并补入 v3 §4.10 / checklist #18 的独立编译配置验收。测试文件需要修改：释放边界原场景没有实际选择旧 holdRead 行，且对新读响应消费边沿的断言偏早；预测/训练 touch 压力原先也没有持续到扫描完成后的等待阶段。上述修改已落地。缺少双配置生成、完整裁剪审查和基线比较证据，不能认定 v3 全部验收完成。

依据是工作区 `XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/04-mBTB设计分析与刷新方案.md` 和 `XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/04-mBTBCheckList.md`。两者本地修改日期均为 2026-11-09；checklist #1～17 标记已完成，#18 仍标记待办。设计/checklist 原文没有修改。

## 依据、配置与证据范围

| 对象 | 本次核对 |
| --- | --- |
| 功能列表 | `XiangShan-BPU/function-list/mbtb.md`；40 个动态功能点，新增 44～46 三个独立编译配置项，总计 43 项 |
| 停用编号 | 41～43 保留停用；旧版顶层分组提前恢复/FTQ 隔离不重新混入 mBTB 模块验收 |
| 测试入口 | `XiangShan/src/test/python/Frontend/tests/test_mbtb_functions.py` |
| 选定构建 | `out/bpu-function-observe-20261015`，RTL 实际指向 `build-frontend-timing-fense-25594aa-20261015/rtl` |
| 构建绑定源码 | `XiangShan-timing-fense-build-source-25594aa-20261015`，commit `25594aa0f2d9f4c9b0201f95375432f3cb4b6d8c` |
| 与新版工作树比较 | MBTB 四个实现文件、Bundles、Parameters、WriteBuffer、ReplacerState 与 `XiangShan-rtl-refresh` 对应文件 SHA256 全部一致；不声称整个 Frontend 工作树相同 |
| 实际待测配置 | HasBpuFlush=true；2 AlignBank × 4 InternalBank × 4 Way；256 set；Lru；Entry 46 bit、Counter 每行 8 bit |
| 未执行项 | 本轮未重新进行 Chisel elaboration，未生成独立 disabled 产物，未回放 disabled/baseline，也未重跑完整 Frontend 集成用例 |

设计 §3.1 把 Entry 写为 51 bit、attribute 写为 8 bit、carry 写为 3 bit；当前生成 RTL 与其绑定源码的枚举编码实际为 branchType 2 bit + rasAction 2 bit + carry 2 bit，因此 Entry 为 46 bit。当前测试按实际生成配置验收，不把文档示意位宽硬编码进 SRAM 检查；变更枚举编码或参数后，`_pack_entry` 和白盒观测需要随之适配。

独立仿真使用真实生成 RTL 和只读 wrapper；SRAM 满表种子通过既有 MBIST 端口写入，不强制修改生产寄存器。正常训练也实际填充全部 40 个物理 SRAM。初轮和最终运行均保存逐拍激励、采样、wrapper、接口、编译日志；本轮未开启代码覆盖率或波形，因此不报告新的代码覆盖率百分比。

## 逐点判断

“保留”表示需求合理，不以源码检查或收集映射代替动态验证。

| 功能点 | 设计/checklist 依据与判断 | 测试处置 |
| --- | --- | --- |
| MBTB-01 | §4.2/4.3，#2/#3；保留 Entry/Counter 全字段全表清零 | 保留物理 SRAM 全行非零位图与逐行扫描，Top 覆盖全部 40 阵列 |
| MBTB-02 | §4.2.1，#1；保留全部 bank 广播，不依赖活跃 mask | 保留真实训练各 bank、Top 清理和源码接线检查 |
| MBTB-03 | §4.2/4.3；保留首尾 set、way 和 Counter 全 mask | 保留异值种子、逐行数据零值和 mask 检查 |
| MBTB-04 | §4.9，#17；保留 k=257，40 阵列并行 | 保留 T+1～T+256 扫描、末行边沿和 T+257 before 样本完成检查 |
| MBTB-05 | §4.2/4.4/4.5；保留 enable=0 刷新 | 保留两种 buffer 已占用、disable 后完整清理 |
| MBTB-06 | §4.2.3/4.3.3；保留扫描反压与写优先 | 保留持续读写压力、正常接受为零、扫描地址/数据/mask 检查 |
| MBTB-07 | §4.1/4.9；保留本地完成后继续保护 | 明确本地 done 不等于全局保护结束，原压力测试保留 |
| MBTB-08 | §4.4.2，#4/#5；保留 dirty+shadowValid 双清 | 保留各 port 的 dirty 与 clean shadow 前置，不要求 payload/PLRU 全零 |
| MBTB-09 | §4.4.2；保留满 buffer 一拍清空 | 保留全 16 槽 dirty 前置及 T 拍末全无效 |
| MBTB-10 | §4.4.3，#6；保留 T-1 训练写延迟抵达 | 保留逐 way 延迟 valid=1 前置，不错误要求 T 拍组合 valid 消失 |
| MBTB-11 | §4.4.3；保留 T-1 multi-hit 零写 | 保留逐 way 零 payload 与同拍清零优先检查 |
| MBTB-12 | §4.4.3；保留 InternalBank 合并点统一门控 | 保留训练写与 multi-hit 同拍/同 set 冲突压力 |
| MBTB-13 | §4.4.3；保留不依赖 T1 的 multi-hit 源阻断 | 保留直接合法零写压力及 Top 真实多命中场景 |
| MBTB-14 | §4.4.3；保留入口 payload 残留允许性 | 保留 RegEnable bits 不变但有效位清空检查 |
| MBTB-15 | §4.2.3 层面四；保留 T 拍旧 Entry 出队允许性 | 保留真实写握手与随后扫描覆盖，不额外门控 deq |
| MBTB-16 | §4.4.2；保留相同 shadow 地址和内容重写 | 保留逐 way clean shadow 前置、重新入队与精确物理数据比较 |
| MBTB-17 | §4.5.3，#8；保留空 Queue flow 入口阻断 | 保留 T 拍 enq 和 Counter 写接受均为零 |
| MBTB-18 | §4.5.2，#7；保留部分占用、满及指针回绕 | 保留独立真实 Queue 矩阵，检查指针/count/maybe_full |
| MBTB-19 | §4.5.2；保留独立 Queue 入队与 flush 优先级 | 保留同拍 flow/deq 可发生、次拍为空；不与集成 enq 门控混淆 |
| MBTB-20 | §4.3.3 层面四；保留 T 拍旧 Counter 出队 | 保留真实握手、旧写确实提交及随后扫描覆盖 |
| MBTB-21 | §4.5.3；保留扫描及完成后等待中的多 way 写压力 | 保留持续 enq 无效与 Queue 空状态 |
| MBTB-22 | §4.6.2，#9/#10；保留当前 Lru 全 set 清零 | 保留合法 touch 建立非零历史、全 set 清零、零 victim=way3；不声称未运行的 Plru 覆盖 |
| MBTB-23 | §4.6.2；保留 ReplacerState 清零写优先 | 保留两个写端口竞争的独立 DUT 测试 |
| MBTB-24 | §4.6.3，#11；保留 S3 最终 taken touch 阻断 | 从只刺激 T 拍扩为整个窗口持续 S3 fire/taken，含本地 done 后等待 |
| MBTB-25 | §4.6.3；保留 T1 Entry 写意图下 touch 阻断 | 保留 T-1 合法 T0，并持续整个窗口施加新训练尝试 |
| MBTB-26 | §4.6.3，#12；保留预读残留不采样和首次新 T0 重装 | 保留窗口中 set 变化、采样状态保持及释放后新训练 |
| MBTB-27 | §4.7，#13；保留九类预测状态清理 | 保留合法装载与跨页分场景，不要求所有字段同拍非零 |
| MBTB-28 | §4.7；保留推进/停顿清零优先 | 保留 advance/stall × normal/cross 组合 |
| MBTB-29 | §4.7，#14；保留两类 holdRead 隔离 | 保留实际 SRAM 输出旧值、窗口中持续推进和 S2 清空检查 |
| MBTB-30 | §4.7 注；保留 mask/索引可在窗口中重装 | 保留跨 bank 地址变化；不错误要求所有位置/mask 恒零 |
| MBTB-31 | §4.7；保留 T 拍旧 S2 与 multi-hit 边界 | 保留 MBIST 造真实重复 entry、正常读/命中及零写阻断；FTQ redirect 作废由顶层承担 |
| MBTB-32 | §4.8，#16；保留本地 T0 阻断 | 保留持续 stageCtrl.t0_fire+enable 及实际 fire=0 |
| MBTB-33 | §4.8；保留 T-1 T0 导致 T 拍在途 T1 kill | 保留内部延迟有效位仍为1、组合 fire=0、次拍排空 |
| MBTB-34 | §4.8，#15；保留四类 T1 payload 清零 | 保留非零 rotator/startPc/victim 前置及完整 payload 清零 |
| MBTB-35 | §4.8；保留合法撤销保护后的首次训练 | 保留消费边沿前 T0/T1、对应 bank/set/way 和最终落表检查 |
| MBTB-36 | §2/4.8；保留 WeakPositive 与独立回写 | 保留 Counter 先写、Entry 因读竞争延后，最终精确数据比较；不要求固定配对延迟 |
| MBTB-37 | §4.7 注；保留释放拍允许一次旧保持行错配 | 重新构造：保护结束前重装 S1 mask，释放时先 S1 消费旧行，后发新 S0 读；分推进/停顿，清空断言从新响应消费边沿后生效 |
| MBTB-38 | §4.4.3/4.5.3；保留短请求丢弃、新事务和再次刷新 | 保留请求撤销后不重放、可区分新内容和第二轮完整扫描 |
| MBTB-39 | SRAM 上电初始化及 buffer 复位语义；保留扫描中硬复位 | 保留重启扫描，不沿用旧事务期限，不要求 Queue RAM 物理清零 |
| MBTB-40 | §4.9，#17；保留真实完成电平与再次刷新 | 保留组合式、全部 40 SRAM 完成、额外等待和同仿真第二次刷新 |
| MBTB-44 | §4.10，#18；补回 enabled 生成/编译验收跟踪 | 新增真实生成 RTL lint 入口；不把 lint 说成本轮重新 elaboration |
| MBTB-45 | §4.10，#18；补回 disabled 裁剪验收跟踪 | 新增独立产物层级扫描；缺产物明确跳过。命名扫描不能独自证明所有无名门控消失 |
| MBTB-46 | §4.10，#18；补回 disabled 与刷新前基线行为一致 | 新增独立产物逐边沿输出回放入口；缺产物/向量明确跳过，有限向量不宣称形式等价 |

## 实际验证与报告修正

源码检查初轮为 **30 passed、68 skipped**，其中依赖 DUT 和新增独立编译配置的用例未执行。第一次开启 RTL 的模块回归为 **93 passed、2 failed、2 skipped、1 deselected**；两个失败均来自新增 MBTB-37 场景的旧断言，发生在新响应被 S1 捕获之前的 S2 旧结果。

该失败表明原场景没有暴露消费边沿前后的差别：原场景释放前 mask 为零，释放时只启动 S0，新读后才推进 S1，因此从未消费旧行。修改后真正选择旧 holdRead 行，必须允许消费新响应的边沿前仍有旧预测；在边沿后检查 S2 raw 数据及 result.valid 清空才符合 §4.7。没有据此修改生产 RTL。

最终回归为 **98 passed、2 skipped、1 deselected**，其中 64 个模块动态用例、29 个源码检查、1 个功能映射检查、1 个 enabled RTL 编译检查及 3 个报告回归检查通过；两个独立配置项因缺少产物/向量跳过。报告中原 40 个动态功能点及 MBTB-44 有执行通过证据，MBTB-45/46 未验证。本轮结果只覆盖所选 enabled 生成配置，完整 Frontend `train_flush_retrain` 用例未运行。

旧版 HTML 生成器有三项实质问题：只接受固定 39 个功能点，漏掉已存在的 MBTB-40；把 `coverage_kind=source` 当成其他名称而漏计；正文写死“全部通过”“Plru companion”和“redirect 已作废”等超出本次证据的结论。现已替换为按当前功能表和实际 JUnit 属性生成的 HTML/JSON，区分源码、DUT、编译和独立配置证据，记录 v3 文档 SHA256。只运行源码、只通过部分变体或没有新配置证据，均不能变成完整验收通过；整个 v3 仍显示 INCOMPLETE。

`bpu_function_test_mapping.csv` 的 mBTB 部分也已重新收集：原先不少行指向已不存在的测试函数，MBTB-40 缺失；现为 43 个功能点、94 条映射、0 项无映射。映射结果仍标记 `NOT_RUN_BY_THIS_REPORT`。

## 后续验收边界

- checklist #18 继续保持待办；当前只有 enabled 现有生成产物的编译和动态证据。完整关闭还需要 enabled/disabled 真实生成日志、参数/源码绑定、完整裁剪审查及独立基线比较。
- 独立配置测试使用 `TB_BPU_DISABLED_BUILD_ROOT`、`TB_BPU_BASELINE_BUILD_ROOT`、`TB_BPU_EQUIVALENCE_VECTORS`，向量文件名为 `MainBtb.json`。沿用公用配置验证器；不得把旧基线目录当作新 disabled 生成产物来补证据。
- 当前测试固定默认 Lru/4way/256set 及生成层级；未额外验证 Plru、不同枚举编码、其他 bank/way/set 参数。文档中的可选配置不代表本次动态覆盖。
- mBTB 收到合法本地保护信号后的行为已按模块层测试；真实 BPU mask、最小保护窗口、其他预测器共同完成以及 FTQ redirect 作废，需要顶层集成证据，不能由模块 PASS 外推。

## 产物与复现

产物根目录为 `out/mbtb-v3-review-20261111`（相对工作区）：

| 内容 | 路径 |
| --- | --- |
| 最终 JUnit / 日志 | `final/junit/mbtb.xml`、`final/pytest.log` |
| 按实际证据生成的报告 | `final/mbtb_coverage_report.html`、同名 `.json`（INCOMPLETE） |
| 激励、逐拍采样、wrapper、编译日志 | `final/pytest/mbtb_*` |
| 最终测试与功能表快照 | `final/sources/` |
| 当前构建绑定、与新版源码比较 | `build-binding.json`、`source-comparison.json` |
| 独立收集映射 | `mbtb_function_test_mapping.csv` |
| 初轮释放边界反例 | `rtl/pytest.log`、`rtl/junit.xml`、`rtl/first-run-evidence/mbtb_top_rtl0/` |

复现本次 enabled 模块回归（在工作区根目录执行）：

```bash
TB_BPU_RTL_BUILD_ROOT="$PWD/out/bpu-function-observe-20261015" \
TB_DUT_BUILD_ROOT="$PWD/out/bpu-function-observe-20261015" \
TB_ENABLE_DUT_TESTS=1 TB_ENABLE_DUT_COVERAGE=0 TB_ENABLE_FST_DUMP=0 \
TB_BPU_SAMPLE_FORMAT=compact \
XiangShan/.venv-ucagent/bin/python3 -m pytest -p no:rerunfailures -o addopts= -q \
  XiangShan/src/test/python/Frontend/tests/test_mbtb_functions.py \
  XiangShan/src/test/python/Frontend/tests/test_mbtb_reporting_unit.py \
  -k 'not train_flush_retrain' \
  --basetemp=out/mbtb-v3-review-new/pytest \
  --junitxml=out/mbtb-v3-review-new/junit/mbtb.xml
```
