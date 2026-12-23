# 8b59bf5 测试环境适配

本次检查的是 `XiangShan-v3/src/test/python/Frontend` 下的 BPU 相关测试环境，依据为 `XiangShan-timing-fense-8b59bf5` 的实际源码和生成 RTL。没有把这份源码覆盖到 XiangShan-v3 的生产源码中，也没有修改生产 RTL。BitmapCheck、MptChecker 等无关环境不在这次适配范围内。

后续整核回归已完成，以下旧构建和旧统计保留作历史记录。最新验证固定使用 `build-bpu-flush-on-fullcore`，baseline固定为6053167；已经按整核实际裁剪结果修复子模块端口/观测绑定。5轮全模块循环后，最后一轮478个检查中473通过、5个失败均归因于同一个已确认的aBTB写缓冲缺陷；该缺陷在6053167基线也存在。最新逐点结果是13条完整通过、189条部分证据、139条未动态验证、1条确认RTL缺陷，详见[整核循环报告](../data/bpu8-fullcore-campaign-20261222T063213Z/REPORT.md)。这不改变下文完整Frontend/FTQ验证仍有缺口的结论。

## 已修正的问题

| 问题 | 修改后的行为 |
| --- | --- |
| 通用模块驱动默认指向旧 `06fabe3e` 构建 | 默认选择当前源码的 `build-bpu-flush-on`；显式传入的路径仍优先使用 |
| 只能识别独立模块的 `bpu8-build.json` | 也能验证整核 `build-info.json`、源码哈希、产物哈希、实际开关和子模块版本；不根据目录名判断开关 |
| 使用 BPU 内部实例替代独立顶层，部分端口被优化删除 | 优先选择同名独立模块构建，其余模块使用 BPU 构建；严格拒绝向不存在的端口写入 |
| 刷新 API 仍通过 `fencei` 发请求 | 直接驱动 `io_bpuFlush`，然后由调用方提供 redirect；不执行 FENCE 指令，也不顺带刷新 ICache |
| 覆盖率把 `fencei` 事件当作 BPU 刷新请求 | 只用独立的 `control.bpu_flush` 事件记录请求，`fencei` 不再给这项计数 |
| CSR 字段仍使用 `bp_ctrl` 等旧拼写 | 把 Python 接口绑定到 RTL 实际的 `bpCtrl`、`pfCtrl`、`distributeCsr`；直接访问旧拼写的调用也能映射到同一真实端口 |
| 部分新接口没有初始化或绑定错误 | 初始化 `rasEnable`；后端接收控制映射到 `toIBuf.decodeCanAccept`；FTQ 写 PC 信号绑定到第 0 个向量端口；redirect 的 `satpFlush` 显式驱动 |
| 关闭态没有刷新端口时，环境无法装配 | 允许普通初始化绑定关闭态；调用刷新 API 时明确报错，不把缺失端口作为有效刷新证据 |
| Verilator 的完整 Frontend 加载路径和来源检查弱于 VCS | 两种仿真器都校验实际加载的包路径；真实 DUT 测试要求来源为所选源码，避免误加载旧库或回退到假 DUT |
| Frontend 构建脚本默认选旧 RTL、Verilator 记录缺少源码身份 | 默认选择新整核开启版，记录来源、源码及 RTL 哈希；观察配置按当前 RTL 的真实信号和位宽生成，不套用旧版固定清单 |

为了兼容已有 Python 调用，刷新 API 的 `fencei_high_cycles` / `post_fencei_cycles` 参数仍作为时序参数别名保留，不再驱动 `fencei`。新调用可以使用 `flush_high_cycles` / `post_flush_cycles`。

当前源码已经取消 Frontend 外部的独立 `callRetCommit` 总线，RAS 的提交信息走 FTQ 提交路径。旧调用口仅作兼容；它不再是当前 RTL 存在独立 call/return 提交通道的证据。

## 当前使用哪些构建

以下路径均在 `XiangShan-timing-fense-8b59bf5` 下：

| 路径 | 用途 |
| --- | --- |
| `build-bpu-flush-on` | 当前 13 个模块测试的默认构建，顶层 Bpu；内部附有七个独立模块的单独生成结果 |
| `build-bpu-flush-on-fullcore` | 整核开启版，顶层 XSTop，保留默认 MBIST/SRAM 配置 |
| `build-bpu-flush-off` | 独立生成的整核关闭版，用于当前关闭态结构检查 |

七个独立模块为 BpuFlushCtrl、FallThroughPredictor、MicroBtb、MicroRas、VictimBtb、Phr、CommonHR。它们均保留各自的生成日志和哈希记录，已经从 `/tmp` 保存到持久目录。例如，FallThrough 作为 BPU 子实例时会删掉无用的 `io_enable`，独立生成版本则保留完整测试接口。

旧的整核关闭版只记录了提交、干净源码状态和产物哈希，没有逐源码生成时哈希。校验器明确记录这一差异，不给旧产物补写一份伪装成生成时记录的新哈希。

## 运行与复核

从 `XiangShan-v3` 根目录执行；使用安装 pytest 的 Python，环境单测还需要已有的 toffee/toffee_test 依赖：

```bash
python src/test/python/Frontend/scripts/audit_bpu8_environment.py \
  --output /tmp/bpu8-environment.json

python src/test/python/Frontend/scripts/run_bpu8_tests.py \
  --rtl --output /tmp/bpu8-current-run
```

当前 runner 会选择上述持久模块构建，并默认使用独立的整核关闭版完成关闭态结构检查。可以通过 `--build-root`、`TB_BPU8_BUILD_ROOT`、`TB_BPU8_OFF_BUILD_ROOT` 指定其他经过校验的构建。未加 `--rtl` 时只运行源码等检查，动态用例显示跳过。

环境检查中的 `PASS` 表示构建身份和模块环境检查通过，不表示所有功能点已完成动态验证。逐功能点源码检查、动态场景、冒烟和关闭态结构检查仍分开记录。

## 完整 Frontend 测试的实际限制

整核 RTL 文件已经生成，但它不是 Python 可以直接加载的 `libUTFrontend.so`。目前查到的现成 Frontend Python 仿真库属于旧源码，不能当作新源码的回归结果。

整核发布版还会优化掉完整 Frontend 流量检查所需的一些观察端口，例如 cfVec 的完整 PC、`isLastInFtqEntry` 和 `ibufFull`。FTQ 向量端口的改名可以映射，已经裁掉的信号不能靠改名或补零恢复。环境会检查缺失的关键分组端口并报错；若需要运行完整 Frontend 程序流、FTQ/meta 回压等场景，还需要生成保留这些观察量的 Frontend 验证构建并编译对应 Python 库。

`build_bpu_function_observe.py` 已能接收新整核构建并生成匹配的观察配置，但单纯导出这个发布版并不自动补齐上述观察量。本次没有把完整 Frontend 动态验证报告为通过。

历史 `BpuCoverage` 和旧 proof/增量覆盖率入口仍依赖各自旧版参数及编号，例如已经取消的 UseFastTrain 等；它们不作为当前 342 条清单的证据。当前清单统一使用 `run_bpu8_tests.py` 和对应的 13 个模块文件。

本次结果保存在 `data/bpu8-env-adaptation-20261222/`。源码检查对应 342 条当前功能点；部分 RTL 场景或冒烟通过仍不等于整条功能点动态闭环。

上一阶段验证结果（历史，不是最新整核循环的统计）：

- 模块整组回归先发现 FallThrough 和 uRAS 共 18 个接口适配失败；补齐独立模块构建后，分别复跑 FallThrough、uRAS 和 uBTB。原始失败记录保留，最终报告按相同用例去重合并，没有改写原始 JUnit。
- 合并后 438 项检查通过：342 项源码契约、13 项清单一致性、71 项 RTL 动态场景、7 项 RTL 冒烟、4 项协议监测模型检查、1 项关闭态结构检查。
- 82 项适配及相关环境单测、58 项后端模型/检查器单测通过，共 140 项。
- 当时 342 个功能点中，149 条有部分 RTL 证据，193 条没有动态证据，完整动态闭环为 0 条。
- 实际整核 RTL 的源码和配置身份已校验，已从 1676 个真实信号生成观察配置；没有执行完整 Frontend Python 库编译。

结果汇总为 `data/bpu8-env-adaptation-20261222/summary.json`；最终合并报告为该目录的 `final/junit.xml`、`final/alignment.json`。`environment.json` 单独记录模块、整核开关及旧 Frontend 仿真库检查结果。
