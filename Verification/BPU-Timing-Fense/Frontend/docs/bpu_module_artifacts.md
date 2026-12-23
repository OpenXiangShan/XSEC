# BPU 独立模块仿真产物

`env/bpu_rtl_dut.py` 的 `ModuleDut` 默认开启代码覆盖率和 FST 波形。
`run()` 批量仿真和 `session()` 持续仿真都会输出独立文件，避免互相覆盖。
显式设置 `TB_ENABLE_DUT_COVERAGE=0` 或 `TB_ENABLE_FST_DUMP=0` 可分别关闭。

沿用设置了 `$RUN/coverage`、`$RUN/waveforms`、`$RUN/logs`、`$RUN/funcov`
的 URAS 运行命令即可。URAS 会自动将刺激、采样和构建证据保存到 `$RUN/proof`。
也可显式指定 `TB_URAS_PROOF_DIR="$RUN/proof"`。

| 路径 | 内容 |
| --- | --- |
| `coverage/*.dat` | 每次 batch/session 的 Verilator 覆盖率 |
| `waveforms/*.fst` | 每次 batch/session 的波形，包含时钟低电平、上升沿和下降沿 |
| `proof/uras_rtl/` | MicroRas 包装器、C++ 驱动、编译命令、编译日志、接口与构建来源 |
| `proof/bpu_rtl/` | BPU 集成仿真的相同记录、BTB 边界注入说明和私有 RTL |
| `proof/cases/*.json` | URAS 测试到功能点、刺激/采样及产物清单的映射 |
| `command.json` | 实际 pytest 参数、工作目录、源版本与 TB 环境变量 |

每个模块目录还包含刺激、边沿前后采样、`*.stdout.log`、`*.stderr.log`、
`*.exit.json` 和 `*.artifacts.json`。产物清单记录实际 coverage/waveform 路径；
退出记录包含退出码和超时信息。测试主体失败时仍尝试正常收尾，保存已有产物。
被强制终止或 RTL 断言中止时，波形/覆盖率可能未写完，应结合退出记录判断。

未设置 `TB_URAS_PROOF_DIR` 时，按 `TB_BPU_ARTIFACT_DIR` 或标准名称的
coverage/waveforms/logs/funcov 目录推导证据根目录。没有这些设置时仍使用
pytest 临时目录。BPU 控制器独立测试也采用同一保存规则。

开启 coverage/波形时默认允许 300 秒收尾；`TB_BPU_CLOSE_TIMEOUT_SECS=600`
可延长，`0` 表示无限等待。批量仿真的进程期限也使用此设置。

FST 由测试驱动生成，无需修改生产 RTL。采样仍保持每周期边沿前后两组值；
波形使用三个递增时间点记录时钟阶段。波形和 coverage 是独立输出。

直接运行 URAS 单文件会保存已有的模块证据，不会自动补跑 BPU 共用用例，
也不会将缺少共用验收的结果标成完整验收通过。
