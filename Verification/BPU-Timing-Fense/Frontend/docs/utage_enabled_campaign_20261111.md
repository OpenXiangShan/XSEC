# uTAGE 开启配置单模块测试结果（2026-11-11）

按 `ONLY_MODULE=utage bash src/test/python/Frontend/scripts/run_function_delta_coverage.sh` 执行完整单模块测试并修正测试侧问题后重跑。验收固定 HasBpuFlush=true，关闭配置 UTAGE-29/30 排除，运行时关闭刷新 UTAGE-27 保留。

| 轮次 | pytest | 场景功能点通过且有动态证据 |
| --- | --- | --- |
| 第 1 轮 | 48 passed / 3 failed / 0 skipped | 27/29 |
| 第 2 轮 | 48 passed / 3 failed / 0 skipped | 28/29 |

UTAGE-28 的 lint-only 证据缺口已补齐并验证。UTAGE-31 在两轮未修改的默认 20261015 RTL 中均失败：T 拍 bpuFlushing=1 时 aBTB metadata valid/baseTaken 仍直通。匹配源码缺少新版 §4.4.1 的接收端输入隔离，归类为被测 RTL 缺陷；新版 XiangShan-rtl-refresh 源码已有隔离，但未被该默认产物使用，不能据此声称新版源码仿真失败。

未达到全功能点通过或代码覆盖率 100%；按“确认为 RTL 缺陷”的停止条件结束。原生代码覆盖率按构建/文件分别保留，不跨构建合并分母。第二轮保留全部功能、原生代码覆盖率及 FST，仅跳过与第一轮相同的独立静态差分诊断。检查器/报告回归另有 17 passed。

[完整报告与两轮记录](/nfs/home/zhoudongdong/yangzengtao/frontend_runs/utage_enabled_campaign_20261111_092826/README.md)包含准确命令、逐点结果、DAT/FST、激励和边沿采样、RTL 来源与哈希，以及每次修改的补丁和修改前后文件。
