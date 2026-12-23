# BPU 新版开启配置验证（2026-11-11）

最终完成：第八轮完整入口22项测试全部通过，21/21功能点映射通过，严格训练排空审计PASS，相关单测65项通过。范围固定HasBpuFlush=true，未验证关闭配置。没有确认新版RTL缺陷，生产RTL未修改。

归档：[总结报告](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/REPORT.md)、[每轮结果与修改](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/INDEX.md)、[设计/Checklist/RTL位置](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/requirements-mapping.md)、[最终功能报告](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/run_08/module_report.html)、[真实训练语义审计](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/run_08/bpu_training_audit.json)、[累计修改](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/cumulative-test-changes.patch)。

真实训练证据包括ResolveQueue最大14条积压、窗口内TAGE反压20拍/SC反压767拍、实际train.fire 1641次、迟到旧resolve 4次；19个集成事务均满足最小257拍，慢SRAM事务514拍后释放。释放后按来源代次追踪32拍，无旧训练违例。数据及来源校验见[final_checks.json](/nfs/home/zhoudongdong/yangzengtao/out/bpu-current-enabled-closure-20261111_125050/final_checks.json)。

测试修正：新版Frontend观察库及来源/库哈希绑定；裁剪调试PC端口时从真实FTQ PC RAM恢复地址，并保留跨上下文镜像；phase-1采样时序；全开mask、bpuFlush及双源触发；真实训练压力、迟到resolve与FTQ代次审计。BPU-09/11重复编号及BPU-16～21检查器义务的验收口径见总结报告。
