# uTAGE 新版 RTL 完整回归（2026-11-11）

最终53 passed / 0 failed / 0 skipped，v3刷新清单29/29个活动功能点通过且有动态证据；检查器与报告回归另有68 passed。固定HasBpuFlush=true，UTAGE-29/30不参与验收；两表配置highTickCounter不适用。

修正uTAGE入口中新版组件RTL与旧Frontend库混用，绑定新版build-bpu-flush-observe并验证来源；补充真实Frontend来源mask参与/保留的两条UTAGE-31测试并完整重跑。两种实际窗口均257拍，保留来源257拍有效而接收端仍隔离；逐拍证据回放通过。生产源码/RTL未修改，未发现新版RTL缺陷。

功能点覆盖29/29不代表原生代码覆盖100%。旧通用BIN-153（uTAGE multi-hit）仍未命中，作为独立行为bin保留，不计入v3刷新清单分母或已覆盖项。

[完整报告、各轮结果和修改补丁](/nfs/home/zhoudongdong/yangzengtao/frontend_runs/utage_current_campaign_20261111_162712/README.md)；[最终模块报告](/nfs/home/zhoudongdong/yangzengtao/frontend_runs/utage_current_campaign_20261111_162712/round_03/module_report.html)；[最终证据复核](/nfs/home/zhoudongdong/yangzengtao/frontend_runs/utage_current_campaign_20261111_162712/final_acceptance.json)。
