# UCAgent 单边增量覆盖率工作流

## 目标

该工作流使用 baseline 和 modified 两套冻结 RTL 静态定义验证范围，但只运行 modified DUT。
baseline 不生成动态覆盖率，也不参与逐周期结果比较。

当前实现位于 `src/test/python/Frontend/ucagent_delta/`，UCAgent 后续通过外部工具接口调用这些确定性能力。
哈希、差分、覆盖率分母和签核判定不能由语言模型自由计算。

## 当前权威输入（2026-08-25）

当前最新流程固定使用：

```text
静态 baseline 源码：ff4720da42bf8a3a6eef996b0a712cf029523578
modified 源码：9055517ab380b65b80a8b4fff4a744da43da1558
RTL-SPEC 仓库：6516102fc9153281bf05618f40b33ea842417b1d
approved snapshot：candidate_ff4720_9055517_reviewed_v5_20260825
modified DUT：/nfs/home/liuquanchen/XiangShan-modified-9055517/build-frontend-9055517
```

权威设计文档目录为
`/nfs/home/liuquanchen/xs-env/XiangShan/XiangShan-BPU/SPEC/RTL-SPEC`。baseline
始终只用于静态差分，不运行测试。每次 modified 源码或 RTL-SPEC 更新后必须生成新 DUT、
新 snapshot 和新回归；旧 `.dat` 不得跨 modified build 复用。

本轮 `20260825_full_modified_9055517_reviewed_v5` 结果：

```text
pytest：164 passed, 1 skipped
增量 line：216 / 217 = 99.54%（正式主指标）
增量 branch：534 / 946 = 56.45%（辅助）
增量 expression：1273 / 1622 = 78.48%（辅助）
增量 toggle：1069 / 1116 = 95.79%（辅助）
正式功能点：4 VERIFIED / 10 INCOMPLETE
semantic checker：9 PASS / 19 VACUOUS
不变性断言：4 PASS / 4 VACUOUS
可观测性审计：14 DIRECT / 3 STATIC / 33 NEEDS_SIGNAL_MAPPING
HasBpuFlush=false 结构审计：PASS
```

报告文件：

```text
src/test/python/Frontend/data/delta/candidate_ff4720_9055517_reviewed_v5_20260825/bpu_flush_strategy_coverage.html
```

早期报告的 `225/665 = 33.83%` 把 firtool 自动生成的 `_GEN_n` 编号漂移当成真实修改，
分母被大量伪差异放大。当前正式差分对单行 `_GEN_n` 做局部 alpha-renaming，同时独立递归
计算逻辑锥 hash，避免编号重排污染正式行分母，又不会静默隐藏跨逻辑锥改线。审计结果为：

```text
严格文本差分单元：7151
正式归一化差分单元：6307
排除纯临时编号噪声：844
独立逻辑锥影响单元：7385
超出直接新增代码的传递影响：1078（只审计，不扩充正式行分母）
```

open06 上的只读服务使用 `127.0.0.1:18766`。本地先建立隧道：

```bash
ssh -N -L 18766:127.0.0.1:18766 liuquanchen@open06
```

再打开 `http://127.0.0.1:18766/bpu_flush_strategy_coverage.html`。

## BPU 刷新 SPEC 01 旧专项范围

以下命令只用于复现早期 `d31e012` 的 SPEC 01 范围，不是当前正式入口。当验证目标是
单独的 `01-BPU刷新方案概览.md` 时，不得继续使用整个
Frontend 的 `6959/14533` 作为专项行覆盖率。先从同版本特性基线源码静态定义范围：

```bash
PAIR=<legacy-pair-id>
SNAPSHOT=src/test/python/Frontend/data/delta/$PAIR
OUT=$SNAPSHOT/bpu_flush_spec01

python src/test/python/Frontend/scripts/ucagent_delta.py create-bpu-flush-scope \
  --snapshot "$SNAPSHOT" \
  --modified-source /nfs/home/liuquanchen/xs-env/XiangShan \
  --spec '/nfs/home/liuquanchen/xs-env/XiangShan/XiangShan-BPU/SPEC/RTL-SPEC/01-BPU刷新方案概览.md' \
  --feature-baseline-ref ff4720da4 \
  --modified-ref d31e01221d2777d5249b26478270edaa8519946b \
  --output "$OUT/bpu_flush_scope.json" \
  --delta-spec-output "$OUT/delta_spec.json"
```

已有完整 modified-DUT 回归报告时，无需重读全部 `.dat`，可以直接重建专项报告：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py rescope-delta-coverage \
  --snapshot "$SNAPSHOT" \
  --input-report "$SNAPSHOT/runs/20260818_delta_full/delta_coverage.json" \
  --scope "$OUT/bpu_flush_scope.json" \
  --spec "$OUT/delta_spec.json" \
  --output "$OUT/bpu_flush_coverage.json" \
  --html "$OUT/bpu_flush_coverage.html"
```

SPEC 01 主分母只包括配置、CSR、phase-1/phase-2 触发、BPU 顶层 FSM 和刷新握手。
SPEC 02-12 的子预测器内部清零不混入主分母，而是在依赖审计中显示。当前冻结 baseline
RTL 早于 `ff4720da4`，所以信号级裁剪报告标为 `BLOCKED_SCOPE_MAPPING`；正式签核前仍须
用 `ff4720da4` 同配置生成静态 baseline RTL，重新建立精确 RTL 差分。baseline DUT 不运行。

## BPU 刷新策略全模块范围

正式刷新策略范围取以下并集，不再局限于 SPEC 01 顶层信号：

- 固定源码 baseline 到当前 modified 之间所有发生内容修改的 BPU 子模块；
- `XiangShan-BPU/SPEC` 设计文档引用且实际发生修改的外部模块。

UCAgent 最初产生的 `12 个顶层语义点 + 31 个文件点 = 43 个` 候选已完成人工复核，
按设计职责合并为 14 个正式功能点，并按控制协议、已接入状态家族、待实现预测器家族三组展示。
控制、事务协议、mask 和恢复具有独立失败模式；各预测器具有独立使能、状态与清零 checker，
因此不再继续合并。功能点只有事件发生且全部 checker 实际触发并通过才算完成。

当前人工复核还明确降级了两处过度结论：

- uBTB 的 useful 计数清零只是部分白盒证据，未证明 entry、replacer、旧流水及 stale prediction；
- Frontend DUT 直接驱动 bp_ctrl 边界不能证明上游 NewCSR 字段编码全链路，因此 CONTROL-I 保持 VACUOUS。

`MicroBtb.sv` 原先剩余的 6 个 line points 中，5 个合法可达点已通过冻结 modified RTL 的
生产 `MicroBtb` 模块级定向测试命中。该测试直接驱动模块公开的 `fastTrain` 接口，构造同 PC
连续 allocate、内容 mismatch、useful 递减至零、重新初始化和非饱和恢复；它不修改 RTL，
也不运行 baseline。补充 `.dat` 只有在 pair、delta、modified build、RTL set、RTL 文件和
coverage 文件哈希全部匹配时才能合并，并且只能提升 full-Frontend 报告中已经存在的 point，
不能扩大正式分母。

唯一剩余红点为 `rtl/MicroBtb.sv:1490 if`。合法协议下
`!t1_hitNotUseful` 要求寄存器 useful 非零；唯一把组合 useful 强制为零的 `contextFlush`
同时蕴含 `bpuFlushing`，而 `bpuFlushing` 会阻断 `t0_fire`，因此该点协议不可达。报告继续按
Verilator 原生口径把它保留为红色和正式分母，不 waive、不改写为已覆盖。

可单独复现 uBTB 行闭合：

```bash
src/test/python/Frontend/scripts/run_ubtb_line_closure.sh
```

已有 approved snapshot 时生成全模块范围：

```bash
SNAPSHOT=src/test/python/Frontend/data/delta/candidate_ff4720_9055517_reviewed_v5_20260825

python src/test/python/Frontend/scripts/ucagent_delta.py create-bpu-flush-strategy-scope \
  --snapshot "$SNAPSHOT" \
  --modified-source /nfs/home/liuquanchen/xs-env/XiangShan \
  --spec-dir /nfs/home/liuquanchen/xs-env/XiangShan/XiangShan-BPU/SPEC/RTL-SPEC \
  --feature-baseline-ref ff4720da42bf8a3a6eef996b0a712cf029523578 \
  --modified-ref 9055517ab380b65b80a8b4fff4a744da43da1558 \
  --output "$SNAPSHOT/bpu_flush_strategy_scope.json" \
  --delta-spec-output "$SNAPSHOT/bpu_flush_strategy_delta_spec.json"
```

modified DUT 更新并完成新 snapshot 审批后，可用统一入口只运行 modified DUT、提取覆盖率并
更新最新 HTML：

```bash
src/test/python/Frontend/scripts/run_bpu_flush_strategy.sh \
  --snapshot src/test/python/Frontend/data/delta/<new-pair-id>
```

该入口不编译 DUT，也不自动批准静态差分。DUT 编译、snapshot 审核和 `approve` 仍是显式门禁。

`HasBpuFlush=false` 只生成 RTL 做结构裁剪审计，不运行动态测试。生成关闭配置 RTL 后执行：

```bash
python src/test/python/Frontend/scripts/audit_bpu_flush_disabled_rtl.py \
  --rtl-dir /nfs/home/liuquanchen/XiangShan-modified-9055517/build-frontend-9055517-disabled/rtl \
  --baseline-rtl-dir /nfs/home/liuquanchen/XiangShan-baseline-ff4720/build-frontend/rtl \
  --output src/test/python/Frontend/data/delta/candidate_ff4720_9055517_reviewed_v5_20260825/bpu_flush_disabled_rtl_audit.json
```

随后重新运行 `rescope-delta-coverage` 即可把结构审计表加入 HTML，无需重读覆盖率 `.dat`。

当前 Frontend Verilator pylib 支持 `GetInternalSignal`，策略回归会直接采样：

```text
Frontend_top.Frontend.inner_bpu.fc.flushState
Frontend_top.Frontend.inner_bpu.fc.activeFlushMask
Frontend_top.Frontend.inner_bpu.fc.io_flushMask
Frontend_top.Frontend.inner_bpu.fc.io_contextFlush
Frontend_top.Frontend.inner_bpu.fc.io_bpuFlushing
```

每个功能覆盖 JSON 会保存 `bpu_flush_semantic_evidence`。完整回归结束后统一入口会生成
build-bound `bpu_flush_strategy_evidence.json`，并执行以下约束：

- checker/断言必须 `attempts > 0` 且没有 failure 才能为 `PASS`；
- `attempts == 0` 固定为 `VACUOUS`，不能计入通过；
- 全部七个可配置子预测器 mask 位必须逐位观察到，mask 传递功能点才算 HIT；
- 临时或没有 run binding 的单测结果不会合并进正式报告。

## 测试来源基线

UCAgent 接入前的 Frontend 测试/环境源码快照保存在：

```text
src/test/python/Frontend/data/test_baselines/ucagent_preexisting/
```

`manifest.json` 记录重建提交、补充的接入前本地测试和所有文件哈希，不包含 `.dat`、波形、
日志或 HTML。当前测试来源清单为：

```text
src/test/python/Frontend/data/test_baselines/current_test_catalog.json
```

重新分类命令：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py classify-tests \
  --baseline src/test/python/Frontend/data/test_baselines/ucagent_preexisting \
  --current src/test/python/Frontend \
  --output src/test/python/Frontend/data/test_baselines/current_test_catalog.json
```

## 第一阶段命令

生成候选构建身份和 RTL 差分：

```bash
cd /nfs/home/liuquanchen/XiangShan
PATH="$PWD/.venv-ucagent/bin:$PATH" \
python src/test/python/Frontend/scripts/ucagent_delta.py snapshot \
  --baseline-build /nfs/home/liuquanchen/XiangShan-baseline/build-frontend \
  --modified-build /nfs/home/liuquanchen/XiangShan/build-frontend \
  --output src/test/python/Frontend/data/delta/<candidate-name>
```

`snapshot` 会完成以下工作：

- 计算两侧 RTL、FIRRTL、filelist、signals 和 DUT 动态库哈希。
- 使用 Verilator JSON AST 对两侧 `Frontend` 结构进行解析校验。
- 排除注释、空白和纯格式变化，生成 modified 侧 coverage 映射范围候选。
- 使用 `FrontendTop.fir` 的 source locator 关联 Scala/Chisel 模块。
- 把 SRAM、MBIST、clock wrapper、测试 wrapper 和非 XiangShan 辅助逻辑标记为 `EXCLUDED`。
- 输出当前候选相对上一版本的 `impact.json`。

候选输出在人工审批前始终是 `AWAITING_DIFF_APPROVAL`，后续 UCAgent 阶段必须拒绝使用。

审核 `rtl_delta.json` 和 `rtl_delta.patch` 后执行：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py approve \
  --snapshot src/test/python/Frontend/data/delta/<candidate-name> \
  --approver '<reviewer>' \
  --note '<review evidence>'
```

审批会重新哈希两套构建。如果审批期间任一 RTL 或 DUT 产物发生变化，命令直接失败。

执行后续阶段前必须运行：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py check \
  --snapshot src/test/python/Frontend/data/delta/<candidate-name>
```

只有返回 `status=PASS` 才允许生成 `delta_spec`、插桩 DUT、测试或覆盖率报告。

## 冻结 RTL 与源码身份门禁

`build_identity.json` 只证明两套冻结 RTL 的构建身份。正式报告还必须把冻结 RTL
绑定到生成它们的权威源码树：baseline 只允许干净 Git 工作树，modified 可以有已记录
的工作树补丁。该步骤不会运行 baseline DUT，也不会恢复或重置 baseline 源码。

当前环境的权威源码为：

```text
baseline: /nfs/home/liuquanchen/XiangShan-baseline
modified: /nfs/home/liuquanchen/xs-env/XiangShan
```

生成身份记录：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py source-identity \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --baseline-source /nfs/home/liuquanchen/XiangShan-baseline \
  --modified-source /nfs/home/liuquanchen/xs-env/XiangShan \
  --output src/test/python/Frontend/data/delta/<pair-id>/source_identity.json
```

如果输出 `BLOCKED`，先处理 `errors`。例如当前冻结 baseline 的
`src/main/scala/top/FrontendTop.scala` 有未提交修改，因此正式报告会显示
`源码身份阻塞`；不能用 `--no-recompute` 或手工改 JSON 绕过该门禁。

批准后导出 UCAgent 静态分析上下文：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py export-agent-context \
  --snapshot src/test/python/Frontend/data/delta/<candidate-name> \
  --output src/test/python/Frontend/data/delta/<candidate-name>/ucagent_context.json
```

导出内容会强制记录 `baseline.mode=STATIC_ONLY` 和
`modified.mode=ONLY_DYNAMIC_DUT`。未批准或已经过期的 snapshot 无法导出。
UCAgent 生成 `delta_spec.json` 后必须执行完整性校验：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py validate-delta-spec \
  --snapshot src/test/python/Frontend/data/delta/<candidate-name> \
  --spec /path/to/delta_spec.json
```

每个 in-scope hunk 必须唯一映射到一个功能点，或者明确列入
`unresolved_delta_point_ids`。功能点缺少 occurrence 或 semantic checker、点位遗漏、重复映射、
错误 build pair 都会阻止后续阶段。

## UCAgent 语义分析

当前内网模型网关只提供 OpenAI Responses API。必须先加载 Frontend 专用环境；
`semantic_chunk.yaml` 已设置 `use_responses_api: true`，不能改回 Chat Completions。

```bash
cd /nfs/home/liuquanchen/XiangShan
source src/test/python/Frontend/scripts/setup_ucagent_delta_env.sh
```

先运行一个指定 chunk，适合调试或重跑失败项：

```bash
src/test/python/Frontend/scripts/run_ucagent_delta_semantics.sh \
  --chunk-id 0003_BpuFlushCtrl_001 \
  --no-merge
```

全量运行当前分片索引中的所有 chunk 并在末尾合并 `delta_spec.json`：

```bash
src/test/python/Frontend/scripts/run_ucagent_delta_semantics.sh
```

脚本具有以下门禁：

- 启动和最终合并前均完整重算 build pair/delta 哈希。
- 每个 chunk 输出到 `<snapshot>/semantic_partials/<chunk_id>/`。
- 已存在且通过校验的 `partial_spec.json` 自动跳过，因此中断后可直接续跑。
- UCAgent 进程返回码和 partial 校验分开判定；最终以 schema、pair 和 point 映射校验为准。
- 默认遇到失败 chunk 停止；`--keep-going` 可完成其余 chunk 并在末尾返回失败。
- `--limit N --no-merge` 可做小批量试运行，部分结果绝不会被合并成完整规格。
- `--after-chunk-id <id> --limit N --no-merge` 可从指定 chunk 之后继续分批运行。

单个 partial 的人工校验命令：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py validate-partial-spec \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --chunk src/test/python/Frontend/data/delta/<pair-id>/agent_chunks/chunks/<chunk-id>.json \
  --spec src/test/python/Frontend/data/delta/<pair-id>/semantic_partials/<chunk-id>/partial_spec.json
```

当所有 partial 已经存在时，也可单独执行确定性合并：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py merge-partial-specs \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --partial-dir src/test/python/Frontend/data/delta/<pair-id>/semantic_partials \
  --output src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json
```

缺少 chunk、重复 chunk、重复/遗漏 point、错误 pair/delta 或不完整 checker 都会阻止合并。

如果模型服务中断，不能把缺失结果当作分析成功。可以先把已经通过校验的 partial
复制到一个新的输出目录，并为其余 chunk 生成明确的 unresolved 占位：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py recover-missing-partials \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --chunk-index src/test/python/Frontend/data/delta/<pair-id>/agent_chunks_50/chunk_index.json \
  --source-dir src/test/python/Frontend/data/delta/<pair-id>/semantic_partials_50 \
  --output-dir src/test/python/Frontend/data/delta/<pair-id>/semantic_partials_50_final \
  --reason 'UCAgent interrupted; unresolved placeholders block signoff'

python src/test/python/Frontend/scripts/ucagent_delta.py merge-partial-specs \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --partial-dir src/test/python/Frontend/data/delta/<pair-id>/semantic_partials_50_final \
  --chunk-index src/test/python/Frontend/data/delta/<pair-id>/agent_chunks_50/chunk_index.json \
  --output src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json
```

该恢复路径不会生成虚假的功能点、checker 或 invariant；所有未完成 point 会留在
`unresolved_delta_point_ids`，最终报告必须保持阻断，直到 UCAgent 重新分析这些 chunk。

## 增量代码覆盖率与页面

只对 modified DUT 产生的 `.dat` 做提取；baseline 不需要运行。提取器按
`rtl_delta.json` 的 modified 行范围筛选真实 instrumented points，并独立计算
line/branch/expr/toggle，静态 hunk 数不会直接充当分母：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py extract-delta-coverage \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --coverage /path/to/modified/VFrontend_coverage.dat \
  --functional-dir src/test/python/Frontend/data/funcov \
  --spec src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json \
  --output src/test/python/Frontend/data/delta/<pair-id>/delta_coverage.json \
  --html src/test/python/Frontend/data/delta/<pair-id>/delta_coverage.html
```

新版页面以增量 RTL 原生 line coverage 为主：首页只显示 line 覆盖率，左侧按功能域列出
发生修改的 RTL 文件，右侧采用 Verilator annotate / Verdi / DVE 风格逐行显示命中计数、
真实 RTL 行号和 modified 增量代码。branch/expression/toggle 仅保留在折叠的辅助指标中，
不计算或展示合并覆盖率。增量 RTL 源码颜色严格采用 Verilator 原生 line coverage point：该行
所有原生 line point 的计数均大于 0 时显示绿色；存在未命中的原生 line point 时显示红色；
没有原生 line point 的注释、声明、空行及未插桩执行语句显示白色或灰色。命中计数采用
Verilator annotate 的 `%000001` / `%000000` 形式；无 line point 显示 `-`。

Verilator branch statement range、expression 和 toggle 的命中情况只在详情中作为辅助证据，
不改变源码行的红绿灰颜色，也不改变原生 line coverage 的分子或分母。一条源码行可能对应多个
line point，因此页面行数与首页原生 line point 数不要求一一相等；点击行可查看各 point 的计数。

`extraction status=PASS` 只表示 `.dat` 成功解析且来自批准的 modified RTL；只有
`signoff_status` 不再是 `BLOCKED_INCOMPLETE_DYNAMIC_EVIDENCE`，并且功能输入已绑定
本轮 modified build、checker/invariant 已有 PASS/FAIL/VACUOUS 结果时，才可以进入签核。
功能 JSON 没有 build identity 时会标记 `INPUT_NOT_BUILD_BOUND`，不能与本轮结果直接合并。

覆盖率结果输出包含 `unmatched_static_point_ids`。这些点没有对应的 instrumented
coverage point，必须先解决编译/插桩或可观测性问题，不能把它们假设为已覆盖。

## RTL 后续修改

新 RTL 必须生成新 candidate，并通过 `--previous-snapshot` 指向上一轮：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py snapshot \
  --baseline-build /path/to/frozen-baseline/build-frontend \
  --modified-build /path/to/new-modified/build-frontend \
  --previous-snapshot /path/to/previous-approved-snapshot \
  --output /path/to/new-candidate
```

`impact.json` 将变化分为：

- 稳定 ID 未变：验证资产可直接复用。
- `REBASED`：旧变化被新 hunk 包含，旧资产仅作为候选，新点必须重新分析。
- 新增/退休点：生成新资产或审核旧资产退出原因。
- modified build 哈希变化：旧动态 coverage 一律 `STALE`，不能合并到新报告。

baseline 默认保持冻结。只有显式建立新的 baseline 快照并重新审批，才能晋升 baseline。

新 candidate 审批、导出和 split 完成后，使用同一个批处理脚本并通过 `--snapshot` 指向新目录：

```bash
src/test/python/Frontend/scripts/run_ucagent_delta_semantics.sh \
  --snapshot src/test/python/Frontend/data/delta/<new-pair-id>
```

`impact.json` 中稳定 point 对应的语义资产可以复用；`REBASED`、新增 point 和受影响模块
必须重新分析。即使静态资产可以复用，只要 modified build ID 改变，旧动态 coverage 都是
`STALE`，最终签核仍需只针对新 modified DUT 跑完整回归。

如果需要把上一轮 partial 快速迁移到新 snapshot，可执行：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py reuse-unchanged-partials \
  --snapshot src/test/python/Frontend/data/delta/<new-pair-id> \
  --previous-snapshot src/test/python/Frontend/data/delta/<old-pair-id> \
  --previous-partial-dir src/test/python/Frontend/data/delta/<old-pair-id>/semantic_partials \
  --output-dir src/test/python/Frontend/data/delta/<new-pair-id>/semantic_partials
```

它只接受 point 集合完全一致的 chunk，并重新绑定当前 pair/delta hash；`reuse_manifest.json`
会列出复用和待分析 chunk。任何新增、删除、rebase、拆分或合并的 chunk 都会保持 pending，
不能通过复制旧文本绕过 UCAgent 分析。

## 当前产物

| 文件 | 含义 |
|---|---|
| `build_identity.json` | 两套构建的内容身份 |
| `rtl_delta.json` | 规范化差分和增量分母候选 |
| `rtl_delta.patch` | 面向人工审核的完整统一差分 |
| `impact.json` | 相对前一 modified 版本的资产复用/失效信息 |
| `preflight.json` | 结构校验和流程门槛状态 |
| `diff_approval.json` | 与精确 pair/delta 哈希绑定的人工审批 |
| `review.md` | 构建哈希、范围分类和审批检查表 |

JSON schema 位于 `ucagent_delta/schemas/`。功能点和 semantic checker 的分片分析、校验与
确定性合并已经实现；SVA 插桩和多后端增量覆盖率仍属于下一阶段，必须在完整
`delta_spec.json` 通过校验后生成。
`modified_in_scope_hunk_count` 只是静态差分范围，不是代码覆盖率分母；最终四类分母必须由插桩/仿真后端的真实 coverage points 建立。

## 动态证据和可观测性门禁

完整 `delta_spec.json` 生成后，先审计每个 occurrence、checker 和 invariant 的信号：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py audit-observability \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --spec src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json \
  --output src/test/python/Frontend/data/delta/<pair-id>/observability_audit.json
```

审计结果中的 `DIRECTLY_OBSERVABLE` 才能直接接入 DUT 端口；
`NEEDS_INTERNAL_BIND`、`NEEDS_SIGNAL_MAPPING`、`BLOCKED_*` 都不能自动算通过。

动态结果使用明确的 build binding 和三态 checker/invariant 结果。先生成模板：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py create-evidence-template \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --spec src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json \
  --run-id <run-id> \
  --output src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/dynamic_evidence.json
```

模板中的 checker/invariant 只能使用 `PASS`、`FAIL`、`VACUOUS` 或 `NOT_RUN`，
且 `PASS`/`FAIL` 必须有至少一次 attempt；`VACUOUS` 必须明确为零 attempt。
修改版回归推荐使用包装脚本，它会把 `.dat`、功能覆盖 JSON、日志和 run manifest
全部放到同一 run 目录并绑定当前 modified build：

```bash
TB_ENABLE_DUT_TESTS=1 \
TB_ENABLE_DUT_COVERAGE=1 \
TB_ENABLE_FUNCTIONAL_COVERAGE=1 \
src/test/python/Frontend/scripts/run_ucagent_delta_regression.sh \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --run-id $(date +%Y%m%d_%H%M%S) \
  -- tests
```

回归结束后，把 checker/invariant 采集结果写入 `dynamic_evidence.json` 并校验：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py validate-dynamic-evidence \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --spec src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json \
  --evidence src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/dynamic_evidence.json
```

最终提取必须同时给出 run manifest 和动态证据。manifest 的 pair/build/RTL hash、回归返回码、
coverage 目录和功能覆盖目录任一不匹配，报告都会保持阻断：

```bash
python src/test/python/Frontend/scripts/ucagent_delta.py extract-delta-coverage \
  --snapshot src/test/python/Frontend/data/delta/<pair-id> \
  --coverage-dir src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/coverage \
  --functional-dir src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/funcov \
  --run-manifest src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/run_manifest.json \
  --spec src/test/python/Frontend/data/delta/<pair-id>/delta_spec.json \
  --evidence src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/dynamic_evidence.json \
  --output src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/delta_coverage.json \
  --html src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>/delta_coverage.html
```

报告生成后启动静态 HTTP 服务：

```bash
cd src/test/python/Frontend/data/delta/<pair-id>/runs/<run-id>
python3 -m http.server 18765 --bind 127.0.0.1
```

在本机浏览器打开 `http://127.0.0.1:18765/delta_coverage.html`。如果 DUT 环境在远程主机，
在本地建立隧道：

```bash
ssh -N -L 18765:127.0.0.1:18765 liuquanchen@172.28.9.106
```

当前完整回归 `20260818_delta_full` 的报告路径为：

```text
src/test/python/Frontend/data/delta/c64b5119f4eb7e759371e465fa30ac0418722906274eb93a1243d7cbccc382c9/runs/20260818_delta_full/delta_coverage.html
```

该报告的源码身份检查当前为 `PASS`，签核状态为 `BLOCKED_FEATURE_REVIEW`，并显示
line 47.88%、branch 58.74%、expr 73.83%、toggle 58.78%，以及 37,116 行未插桩、
4,319 个未匹配静态点。功能点仍需人工评审，动态 checker/assertion 仍需补齐；这些待处理项
意味着当前报告不能被解释为增量代码已完成验证。
