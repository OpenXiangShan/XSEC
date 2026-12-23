# 8b59bf5 功能点测试入口

本轮按 `XiangShan-BPU/function-list/BPUFlush-kmh-v3-8b59bf5` 的现有清单维护测试，以 `XiangShan-timing-fense-8b59bf5/src/main/scala/xiangshan/frontend` 为源码依据。一个清单对应一个 `tests/test_<模块>_functions.py`；PHR 和 CommonHR 各自独立，VictimBtb 在 mBTB 文件中，TageWriteBuffer 在 TAGE 文件中，CSR/配置和 BPU 集成在 BPU 文件中。不执行或验证 FENCE 指令；可以直接驱动同名硬件接口。

2026-12-22 的整核循环回归已完成：固定使用用户指定的 `build-bpu-flush-on-fullcore`，baseline 为 `XiangShan-kunminghu-v3-6053167/src/main/scala/xiangshan/frontend`。第5轮478个检查中473通过、5失败；5个失败均来自已确认的同一个aBTB写缓冲丢写问题，开启/关闭/6053167均复现。按“确认RTL缺陷”条件停止，没有宣称342个功能点全部覆盖。完整通过13条、部分证据189条、未动态验证139条、确认RTL缺陷1条。见[本次报告](../data/bpu8-fullcore-campaign-20261222T063213Z/REPORT.md)、[逐点状态](../data/bpu8-fullcore-campaign-20261222T063213Z/functional-coverage.md)和[缺陷复现](../data/bpu8-fullcore-campaign-20261222T063213Z/rtl-defects/ABTB-001.md)。

| 清单 / 测试文件模块名 | 当前功能点数 |
| --- | ---: |
| fallthrough | 10 |
| ubtb | 19 |
| abtb | 34 |
| utage | 19 |
| uras | 14 |
| mbtb（含 12 条 VBTB） | 51 |
| tage（含 11 条 TWBUF） | 32 |
| sc | 30 |
| ittage | 31 |
| ras | 18 |
| phr | 16 |
| commonhr | 19 |
| bpu（含 CSR/CFG） | 49 |
| 合计 | 342 |

每个文件的 `CASES` 明确列出当前编号及源码契约。编号必须与对应清单完全一致，缺项、旧编号和重复项不能通过检查。源码契约检查实际赋值、清理块及保留边界，忽略注释和空白；它只能证明相应源码条件存在，不能证明触发场景、所有参数组合或动态功能已通过。每条检查的 JUnit 属性记录清单行号、验收原文、源码路径和 `coverage_kind=source_only`。

动态用例用 `test_rtl_*` 命名，调用真实生成模块，按时钟边沿前后采样。当前包含控制器、顺序预测、uBTB 双训练源、uRAS redirect、VictimBtb 写入竞争、PHR pending/迟到 redirect、CommonHR 零载荷恢复、内部 WriteBuffer、TageWriteBuffer、RegionWays、各模块完成时序，以及 BPU mask/顺序输出/释放边界等场景。独立缓冲测试按实际生成层次查找各个不同特化，不使用固定旧实例编号。

这些动态场景也不等于 342 项全部完成：只检查完成时序的场景标记 `rtl_smoke`；有动态断言但未满足整条清单所有前态、实例和参数覆盖的标记 `requirement_complete=false`。完整证据逐条列在 `complete_function_points`，依赖多种前态的用例还必须满足 `coverage_group/required_bins` 中的全部场景。当前已补充TAGE/SC全存储、PHR位级参考、RAS独立栈参考、CommonHR队列环回、aBTB全bank类型及CSR对照；其他模块存储、FTQ/meta长反压回传以及部分CSR/配置仍有缺口。不能用源码匹配或冷态冒烟替代。报告的 `EXECUTION_FAILED` 需要归因，不能自动当作RTL缺陷；人工确认结论另存于本次报告和 `summary.json`。

## 运行

当前已保存的构建默认使用 `XiangShan-timing-fense-8b59bf5/build-bpu-flush-on`，关闭态默认使用同一源码目录下的 `build-bpu-flush-off`。同名独立模块目录优先于 BPU 子实例 RTL。整核产物身份也可以检查，但整核优化后的子模块可能缺少独立测试所需端口；详细说明见 [环境适配](bpu8_environment_adaptation.md)。

上述是通用兼容默认值。本次用户指定的整核构建通过显式参数选择，接口裁剪适配已完成；新增深度场景以该构建为验收对象。复跑本次环境请执行：

```bash
/tmp/bpu-8b59bf5-pytest/bin/python src/test/python/Frontend/scripts/run_bpu8_tests.py \
  --rtl \
  --build-root /nfs/home/zhoudongdong/yangzengtao/XiangShan-timing-fense-8b59bf5/build-bpu-flush-on-fullcore \
  --baseline-source-root /nfs/home/zhoudongdong/yangzengtao/XiangShan-kunminghu-v3-6053167/src/main/scala/xiangshan/frontend \
  --output /tmp/bpu8-fullcore-new-run
```

当前预期仍有5个已知RTL失败。不要通过跳过或放宽断言制造全绿。`scripts/run_bpu8_campaign.py` 可创建新轮次，保存测试/清单快照、相邻补丁、资源及构建身份、每次测试结果。旧输出目录和原始JUnit不覆盖。

使用安装了 pytest 的 Python。新入口不依赖旧 Frontend/toffee 插件，可先运行所有源码契约：

```bash
python src/test/python/Frontend/scripts/run_bpu8_tests.py \
  --output /tmp/bpu8-source
```

会生成 JUnit 和 `alignment.json`。355 个源码相关测试包括 342 个逐点源码契约和 13 个清单一致性检查；另有 4 个接口协议监测模型反例。动态测试未启用时显示 skipped，不计动态通过。监测器反例单列为模型证据，不计 RTL 通过。

生成指定源码的独立模块 RTL：

```bash
python src/test/python/Frontend/scripts/build_bpu8_modules.py \
  --output /tmp/bpu8-build \
  --top BpuFlushCtrl FallThroughPredictor MicroBtb MicroRas VictimBtb Phr CommonHR Bpu
```

构建器保留默认容量，显式开启刷新硬件，关闭 MBIST/SRAM 控制以便独立功能测试，记录实际配置、源码/RTL 哈希、命令、退出结果和资源检查。临时 Scala 入口只包装生产模块，生成结束会删除；不改生产逻辑。生成 BPU 时，其子模块 RTL 也可供独立测试使用。构建器对本地 `.gitmodules` 未登记 gitlink 的元数据错误只改为查询已登记子模块，原始错误另存日志，不修改源码或 Git 索引。

运行实际 RTL 用例：

```bash
python src/test/python/Frontend/scripts/run_bpu8_tests.py \
  --rtl --build-root /tmp/bpu8-build --output /tmp/bpu8-run
```

`--module ubtb mbtb` 可选择文件。构建缺失或哈希不匹配会失败，不能默认沿用旧 06fabe3e 构建。已经生成的整核产物也可用于身份和关闭态结构检查；动态测试仍须选用保留所需端口与内部观察量的构建。运行器在 Verilator/源码检查模式清除 EDA 环境的共享库覆盖，避免系统 C++/Python XML 库被旧版本覆盖；原 shell 环境不变。Verilator 默认保留波形及代码覆盖率；可按已有环境变量关闭。每轮 pytest 临时目录放在输出目录下的独立子目录，保存驱动序列、采样、编译命令和日志。

独立关闭态结构检查可另生成 BPU：

```bash
python src/test/python/Frontend/scripts/build_bpu8_modules.py \
  --output /tmp/bpu8-off --top Bpu --no-flush-enabled
TB_BPU8_OFF_BUILD_ROOT=/tmp/bpu8-off python src/test/python/Frontend/scripts/run_bpu8_tests.py \
  --rtl --build-root /tmp/bpu8-build --module bpu --output /tmp/bpu8-config
```

`--no-default-enabled` 用于刷新硬件存在、默认总使能关闭的配置；结构生成和动态行为分别记录。

旧版报告脚本、旧编号及额外的历史测试不作为这 13 份当前清单的覆盖证据。被替换的原始 13 份测试保存在 `data/bpu8-alignment-20261222/original-function-tests.tar.gz`，避免丢失旧场景。新的帮助代码在 `bpu8/`，没有把模块测试拆散到多个功能测试文件。
