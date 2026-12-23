# BPU 刷新策略增量验证环境迁移指南

## 1. 目的和结论

本文说明如何把
`/nfs/home/liuquanchen/XiangShan/src/test/python/Frontend` 中的 BPU 刷新策略增量验证环境，迁移到
`/nfs/home/zhoudongdong/yangzengtao` 下，并在目标机器重新建立可信的构建身份、增量范围、动态证据、测试清单和可视化报告。

建议采用下列分工，不要把三个目录当作同一个工作树：

| 角色 | 推荐路径 | 说明 |
| --- | --- | --- |
| 验证控制面 | `/nfs/home/zhoudongdong/yangzengtao/XiangShan` | 已有较完整的 `Frontend` Python 环境、测试、脚本和 `.venv-ucagent` |
| modified RTL 源仓库 | `/nfs/home/zhoudongdong/yangzengtao/XiangShan-frontend` | 当前 BPU RTL 中实际存在 `contextFlush`/`bpuFlushing`，应从这里建立 RTL 工作树和 DUT |
| SPEC 仓库 | `/nfs/home/zhoudongdong/yangzengtao/XiangShan/XiangShan-BPU` | 使用其 `SPEC/RTL-SPEC`，正式运行时应建立干净、冻结的 SPEC worktree |

目标目录当前不能直接视为正式验证就绪：

- `XiangShan` 当前分支为 `frontend-bt`，HEAD 为 `0b8d49b374591fb82346ee6ece1dc084f5781b6e`，验证环境较完整，但工作区有大量已有修改；不能整目录覆盖。
- `XiangShan-frontend` 当前分支为 `timing-fense`，HEAD 为 `e6ab2df445c9bfdb5ae41ffe1bbdd5ac2c371438`，包含刷新 RTL，但工作区也不干净。
- `XiangShan-frontend/build-frontend` 的 manifest 声明 `dut_source_sha=e6ab2df...` 且 `source_tree_dirty=true`，只适合做加载连通性检查，不能直接作为迁移后的正式覆盖率证据。
- `XiangShan` 自身的 `src/main/.../bpu` 没有 `contextFlush` RTL；它应作为验证控制面，不应误作 modified RTL 源。
- 原验证对 `ff4720...` 和 `9055517...` 在 `XiangShan-frontend` 中都可解析，但 `9055517...` 不是当前 `e6ab2df...` 的祖先。复现原 pair 和验证目标最新 RTL 必须分成两次独立工作流。

## 2. 可信证据链

```text
干净 baseline 源码 ──> baseline Frontend RTL 构建 ─┐
                                                    ├─> snapshot + RTL delta + 人工审批
冻结 modified 源码 ──> modified Frontend DUT 构建 ─┘                  │
             │                                                        │
冻结 RTL-SPEC ──> 刷新功能 scope + 人工审批                           │
             │                                                        │
             └──────────────> 只运行 modified DUT ──> .dat + funcov + run manifest
                                                        │
完整 Frontend 白盒探针 ──> 各预测器刷新契约 ──> PASS 或 RTL_*_BLOCKED  │
                                                        └─> 覆盖率 JSON/HTML + 测试清单
```

必须遵守以下规则：

1. baseline 只参与静态差分，不运行动态测试。
2. modified DUT 是唯一动态运行对象；每次 RTL、构建选项或 harness 变化后都要建立新 snapshot。
3. `resetDone` 只能证明完成握手，不能单独证明表项、计数器、历史、流水线和替换状态已清零。
4. 真实 DUT、harness 单测、工具链单测必须分开统计；后两类不能进入 RTL 功能覆盖证据。
5. 刷新 RTL 未实现时报告 `RTL_IMPLEMENTATION_BLOCKED`；内部信号未导出时报告 `RTL_OBSERVABILITY_BLOCKED`。二者均不能记成 PASS 或普通 skip。
6. 旧环境的 `.dat`、HTML、pair/hash、run manifest 和覆盖率数字不得迁移成目标环境的正式结果。

## 3. 两种迁移运行模式

### 3.1 模式 A：先复现原冻结 pair

此模式用于确认“环境和流程迁移正确”，输入固定为：

```text
baseline: ff4720da42bf8a3a6eef996b0a712cf029523578
modified: 9055517ab380b65b80a8b4fff4a744da43da1558
原权威 RTL-SPEC: 6516102fc9153281bf05618f40b33ea842417b1d
```

前两个提交在目标 `XiangShan-frontend` 对象库中存在。目标 SPEC 仓库当前没有 `6516102...` 对象，因此若要严格复现，应从源环境的 SPEC 仓库建立独立 clone/worktree；不能拿目标当前 SPEC 静默替换。

即使源码提交相同，也必须在目标环境重新构建并重新生成所有身份和报告。迁移验收比较的是范围、测试结果和行为是否一致，不要求沿用旧 pair_id。

### 3.2 模式 B：验证目标当前或后续 RTL

模式 A 通过后，再为目标最新 RTL 建立全新 pair。此时需要：

- 由 RTL 负责人确认当前分支上“刷新功能引入前”的 feature baseline。
- 将待验证 modified RTL 固定为一个 commit；如必须携带工作区 patch，要保存并审核 patch hash。
- 从同一开发 lineage 选择 baseline，不得直接套用原 `9055517...` 的 scope、实现状态或报告。
- 重新审查 TAGE、SC、ITTAGE、RAS。原框架将它们标为 `BLOCKED_IMPLEMENTATION` 是针对原冻结 RTL 的判断；目标新 RTL 有变化时，只有在完整状态探针、刷新期 activity 探针和完整 Frontend 白盒流程都补齐后才能改为可验证。

## 4. 迁移验证代码

先定义路径：

```bash
export BPU_MIG_ROOT=/nfs/home/zhoudongdong/yangzengtao
export BPU_VERIFY_ROOT=$BPU_MIG_ROOT/XiangShan
export BPU_TARGET_FE=$BPU_VERIFY_ROOT/src/test/python/Frontend
export BPU_SOURCE_FE=/nfs/home/liuquanchen/XiangShan/src/test/python/Frontend
export BPU_TRANSFER_STAGE=$BPU_MIG_ROOT/bpu-flush-validation-transfer
mkdir -p "$BPU_TRANSFER_STAGE/Frontend"
```

### 4.1 先生成无运行产物的 staging 副本

```bash
rsync -a "$BPU_SOURCE_FE/" "$BPU_TRANSFER_STAGE/Frontend/" \
  --exclude '/data/' \
  --exclude '/logs/' \
  --exclude '/.pytest_cache/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '*.dat' \
  --exclude '*.fst' \
  --exclude '*.vcd' \
  --exclude '*.fsdb' \
  --exclude '*.log' \
  --exclude '*.html'
```

`data/` 默认全部排除。测试来源基线是静态源文件快照，可以单独迁移：

```bash
mkdir -p "$BPU_TRANSFER_STAGE/Frontend/data/test_baselines"
rsync -a \
  "$BPU_SOURCE_FE/data/test_baselines/ucagent_preexisting/" \
  "$BPU_TRANSFER_STAGE/Frontend/data/test_baselines/ucagent_preexisting/"
```

禁止迁移下列内容：

- `data/delta/candidate_ff4720_...` 及其全部 run。
- 任何 `.dat`、`.fst`、`.vcd`、`.fsdb`、日志、HTML/JSON 结果。
- `build-frontend*`、`build-ubtb-line-closure`、编译好的 DUT 动态库。
- 原环境的 `build_identity.json`、`source_identity.json`、`rtl_delta.json`、approval、scope approval 和 module build manifest。

### 4.2 先预览，再合并

```bash
rsync -ani "$BPU_TRANSFER_STAGE/Frontend/" "$BPU_TARGET_FE/" \
  | tee "$BPU_TRANSFER_STAGE/rsync-preview.txt"
```

以下目录/文件在目标环境中是新增资产，可以直接从 staging 加入：

```text
ucagent_delta/
config/bpu_flush_compile_disabled.yaml
config/bpu_flush_internal.yaml
config/bpu_flush_internal_v2.yaml
env/bpu_flush_observer.py
env/bpu_predictor_flush_whitebox.py
scripts/audit_bpu_flush_disabled_rtl.py
scripts/build_bpu_refresh_test_review.py
scripts/run_bpu_flush_strategy.sh
scripts/run_ubtb_line_closure.sh
scripts/run_ucagent_delta_regression.sh
scripts/run_ucagent_delta_semantics.sh
scripts/setup_ucagent_delta_env.sh
scripts/ucagent_delta.py
tests/test_bpu_predictor_flush_whitebox.py
tests/test_ucagent_delta_unit.py
tools/run_ubtb_line_closure.py
docs/08_ucagent_delta/
data/test_baselines/ucagent_preexisting/
```

可按白名单复制：

```bash
cd "$BPU_TRANSFER_STAGE/Frontend"
rsync -aR \
  ./ucagent_delta \
  ./config/bpu_flush_compile_disabled.yaml \
  ./config/bpu_flush_internal.yaml \
  ./config/bpu_flush_internal_v2.yaml \
  ./env/bpu_flush_observer.py \
  ./env/bpu_predictor_flush_whitebox.py \
  ./scripts/audit_bpu_flush_disabled_rtl.py \
  ./scripts/build_bpu_refresh_test_review.py \
  ./scripts/run_bpu_flush_strategy.sh \
  ./scripts/run_ubtb_line_closure.sh \
  ./scripts/run_ucagent_delta_regression.sh \
  ./scripts/run_ucagent_delta_semantics.sh \
  ./scripts/setup_ucagent_delta_env.sh \
  ./scripts/ucagent_delta.py \
  ./tests/test_bpu_predictor_flush_whitebox.py \
  ./tests/test_ucagent_delta_unit.py \
  ./tools/run_ubtb_line_closure.py \
  ./docs/08_ucagent_delta \
  ./data/test_baselines/ucagent_preexisting \
  "$BPU_TARGET_FE/"
```

以下目标文件已有本地版本，必须逐项三方审查/合并，不能整文件盲目覆盖：

```text
conftest.py
Frontend_api.py
Frontend_env.py
env/api.py
env/bundles/csr_control.py
env/dut_factory.py
env/fixtures.py
env/frontend_env.py
env/functional_coverage.py
tests/conftest.py
tests/test_api_unit.py
tests/test_bpu_context_flush.py
tests/test_frontend_env_unit.py
```

逐项查看差异的示例：

```bash
diff -u \
  "$BPU_TARGET_FE/tests/test_bpu_context_flush.py" \
  "$BPU_TRANSFER_STAGE/Frontend/tests/test_bpu_context_flush.py"
```

合并时必须保留目标环境原有改动，同时确保以下能力全部存在：

- `TB_DUT_BUILD_ROOT` 指向 snapshot 中的 modified build。
- `TB_DELTA_PAIR_ID`、`TB_MODIFIED_BUILD_ID`、`TB_DELTA_RUN_ID` 三项绑定同时生效。
- context flush CSR/mask 驱动、内部 observer 和 functional evidence 能写入本次 run 目录。
- `tests/conftest.py` 能把未实现和不可观测的完整 Frontend 契约分别报告为 `RTL_IMPLEMENTATION_BLOCKED`、`RTL_OBSERVABILITY_BLOCKED`。
- `test_bpu_context_flush.py` 只保留 4 个测试函数、5 个实际 item；七位 mask 在一个 DUT 会话中完成，避免七个重复 item。

## 5. Python 和工具预检

目标已有 `.venv-ucagent`，当前只读检查已确认 Python 3.12、pytest 9.1.1、toffee-test、PyYAML、Jinja2、jsonschema 和 UCAgent 可导入。迁移后仍应执行：

```bash
source "$BPU_VERIFY_ROOT/.venv-ucagent/bin/activate"
python -c 'import pytest, toffee, yaml, jinja2, jsonschema; print("python deps: PASS")'
verilator --version
picker --version
```

正式构建使用的 Verilator 版本、Picker 版本和命令必须写入交接记录。当前可见 Verilator 为 `5.048`；若版本变化，应视为新的构建条件。

先运行不依赖 DUT 的框架测试：

```bash
cd "$BPU_VERIFY_ROOT"
PYTHONPATH="$BPU_TARGET_FE" python -m pytest -q \
  "$BPU_TARGET_FE/tests/test_ucagent_delta_unit.py" \
  "$BPU_TARGET_FE/tests/test_bpu_predictor_flush_whitebox.py" \
  "$BPU_TARGET_FE/tests/test_api_unit.py" \
  "$BPU_TARGET_FE/tests/test_frontend_env_unit.py"
```

验收条件是无失败。FakeDUT/harness 结果只证明验证代码可工作，不计入刷新 RTL 功能覆盖率。

## 6. 准备 baseline 和 modified 构建

以下以模式 A 为例。模式 B 只替换 `BPU_BASE_REF`、`BPU_MOD_REF` 和冻结 SPEC，不改变后续门禁。

```bash
export BPU_RTL_REPO=$BPU_MIG_ROOT/XiangShan-frontend
export BPU_BASE_REF=ff4720da42bf8a3a6eef996b0a712cf029523578
export BPU_MOD_REF=9055517ab380b65b80a8b4fff4a744da43da1558
export BPU_BASE_SRC=$BPU_MIG_ROOT/XiangShan-bpu-flush-baseline-ff4720
export BPU_MOD_SRC=$BPU_MIG_ROOT/XiangShan-bpu-flush-modified-9055517

git -C "$BPU_RTL_REPO" cat-file -e "$BPU_BASE_REF^{commit}"
git -C "$BPU_RTL_REPO" cat-file -e "$BPU_MOD_REF^{commit}"
git -C "$BPU_RTL_REPO" worktree add --detach "$BPU_BASE_SRC" "$BPU_BASE_REF"
git -C "$BPU_RTL_REPO" worktree add --detach "$BPU_MOD_SRC" "$BPU_MOD_REF"
git -C "$BPU_BASE_SRC" submodule update --init --recursive
git -C "$BPU_MOD_SRC" submodule update --init --recursive
```

目标提交内没有当前 Frontend DUT 构建入口，因此先把目标现有 Makefile、`FrontendTop.scala` 和 manifest writer 冻结成一份只读构建 overlay，再让两侧共用它。不要让两次构建直接读取仍可能变化的目标脏工作树文件：

```bash
export BPU_BUILD_OVERLAY=$BPU_TRANSFER_STAGE/frontend-build-overlay
mkdir -p "$BPU_BUILD_OVERLAY"
cp "$BPU_RTL_REPO/Makefile" "$BPU_BUILD_OVERLAY/Makefile"
cp "$BPU_RTL_REPO/src/main/scala/top/FrontendTop.scala" \
  "$BPU_BUILD_OVERLAY/FrontendTop.scala"
cp "$BPU_RTL_REPO/src/test/python/Frontend/tools/write_frontend_build_manifest.py" \
  "$BPU_BUILD_OVERLAY/write_frontend_build_manifest.py"

for src in "$BPU_BASE_SRC" "$BPU_MOD_SRC"; do
  mkdir -p "$src/src/main/scala/top" "$src/src/test/python/Frontend/tools"
  cp "$BPU_BUILD_OVERLAY/FrontendTop.scala" \
    "$src/src/main/scala/top/FrontendTop.scala"
  cp "$BPU_BUILD_OVERLAY/write_frontend_build_manifest.py" \
    "$src/src/test/python/Frontend/tools/write_frontend_build_manifest.py"
done

sha256sum "$BPU_BUILD_OVERLAY"/* \
  | tee "$BPU_TRANSFER_STAGE/frontend-build-overlay.sha256"
```

两侧使用完全相同的配置构建：

```bash
make -C "$BPU_BASE_SRC" -f "$BPU_BUILD_OVERLAY/Makefile" frontend \
  CONFIG=DefaultConfig ISSUE=E.b NUM_CORES=1 CHISEL_TARGET=systemverilog \
  FRONTEND_SIM=verilator FRONTEND_WAVEFORM_FORMAT=fst

make -C "$BPU_MOD_SRC" -f "$BPU_BUILD_OVERLAY/Makefile" frontend \
  CONFIG=DefaultConfig ISSUE=E.b NUM_CORES=1 CHISEL_TARGET=systemverilog \
  FRONTEND_SIM=verilator FRONTEND_WAVEFORM_FORMAT=fst
```

当前 Makefile 可能把 pylib 输出到 `pylib-verilator`，而增量工具固定读取 `pylib`。若出现该布局，只建立兼容符号链接，不复制第二份动态库：

```bash
for src in "$BPU_BASE_SRC" "$BPU_MOD_SRC"; do
  if test -d "$src/build-frontend/pylib-verilator" \
     && ! test -e "$src/build-frontend/pylib"; then
    ln -s pylib-verilator "$src/build-frontend/pylib"
  fi
done
```

构建后检查：

```bash
for src in "$BPU_BASE_SRC" "$BPU_MOD_SRC"; do
  test -f "$src/build-frontend/rtl/filelist.f"
  test -f "$src/build-frontend/rtl/FrontendTop.fir"
  test -f "$src/build-frontend/pylib/Frontend/__init__.py"
  test -f "$src/build-frontend/pylib/Frontend/libUTFrontend.so"
done
```

baseline 除已记录 hash 的 `FrontendTop.scala` harness 外必须是 clean；modified 可以携带审核过的 patch，但推荐也固定为 commit。不要在目标当前脏工作树里直接做正式构建。

## 7. 重新建立 snapshot、source identity 和审批

```bash
export BPU_DELTA_CLI=$BPU_TARGET_FE/scripts/ucagent_delta.py
export BPU_SNAPSHOT=$BPU_TARGET_FE/data/delta/target_ff4720_9055517_$(date +%Y%m%d_%H%M%S)

python "$BPU_DELTA_CLI" snapshot \
  --baseline-build "$BPU_BASE_SRC/build-frontend" \
  --modified-build "$BPU_MOD_SRC/build-frontend" \
  --output "$BPU_SNAPSHOT"
```

先人工检查：

```text
$BPU_SNAPSHOT/review.md
$BPU_SNAPSHOT/rtl_delta.patch
$BPU_SNAPSHOT/build_identity.json
$BPU_SNAPSHOT/preflight.json
```

确认 baseline/modified 方向、配置、RTL 文件集合和差分均正确后再审批：

```bash
python "$BPU_DELTA_CLI" approve \
  --snapshot "$BPU_SNAPSHOT" \
  --approver zhoudongdong \
  --note 'Reviewed target-side frozen Frontend RTL pair and generated delta'
```

绑定 source identity：

```bash
BPU_HARNESS_HASH=$(sha256sum "$BPU_BASE_SRC/src/main/scala/top/FrontendTop.scala" | awk '{print $1}')

python "$BPU_DELTA_CLI" source-identity \
  --snapshot "$BPU_SNAPSHOT" \
  --baseline-source "$BPU_BASE_SRC" \
  --modified-source "$BPU_MOD_SRC" \
  --baseline-harness-overlay \
    "src/main/scala/top/FrontendTop.scala=$BPU_HARNESS_HASH" \
  --output "$BPU_SNAPSHOT/source_identity.json"

python "$BPU_DELTA_CLI" check --snapshot "$BPU_SNAPSHOT"
jq '.status,.errors' "$BPU_SNAPSHOT/source_identity.json"
```

只有 `check=PASS` 且 `source_identity.status=PASS` 才能继续。不要复制源环境的 identity JSON 来绕过该步骤。

## 8. 冻结 SPEC 并建立刷新 scope

模式 A 若要严格复现原 SPEC，可从源环境建立独立 clone：

```bash
export BPU_SPEC_REPO=$BPU_MIG_ROOT/XiangShan-BPU-spec-6516102
git clone \
  /nfs/home/liuquanchen/xs-env/XiangShan/XiangShan-BPU \
  "$BPU_SPEC_REPO"
git -C "$BPU_SPEC_REPO" switch --detach \
  6516102fc9153281bf05618f40b33ea842417b1d
export BPU_SPEC_DIR=$BPU_SPEC_REPO/SPEC/RTL-SPEC
```

模式 B 应从目标 `XiangShan-BPU` 建立干净 SPEC worktree，并把确认后的 commit 写入交接记录。不得直接使用带未审核修改的 SPEC 目录。

生成 scope 和功能模型：

```bash
python "$BPU_DELTA_CLI" create-bpu-flush-strategy-scope \
  --snapshot "$BPU_SNAPSHOT" \
  --modified-source "$BPU_MOD_SRC" \
  --spec-dir "$BPU_SPEC_DIR" \
  --feature-baseline-ref "$BPU_BASE_REF" \
  --modified-ref "$BPU_MOD_REF" \
  --output "$BPU_SNAPSHOT/bpu_flush_strategy_scope.json" \
  --delta-spec-output "$BPU_SNAPSHOT/bpu_flush_strategy_delta_spec.json"
```

人工检查选中的源文件、SPEC 文档、功能点合并、分母以及 `BLOCKED_IMPLEMENTATION` 判断后审批：

```bash
python "$BPU_DELTA_CLI" approve-bpu-flush-strategy-scope \
  --snapshot "$BPU_SNAPSHOT" \
  --scope "$BPU_SNAPSHOT/bpu_flush_strategy_scope.json" \
  --spec "$BPU_SNAPSHOT/bpu_flush_strategy_delta_spec.json" \
  --approver zhoudongdong \
  --note 'Reviewed target BPU refresh source/SPEC scope and feature denominator'
```

## 9. 先运行 5 个真实 Frontend DUT item

当前经过去重后的刷新专项为 4 个测试函数、5 个实际 item：

| 测试文件 | 测试 item | 作用 |
| --- | --- | --- |
| `tests/test_bpu_context_flush.py` | `test_bpu_context_flush_after_fencei_and_redirect[fsm_only]` | 验证 fence.i/redirect 两阶段刷新、FSM 完成和提交恢复 |
| 同上 | `test_bpu_context_flush_after_fencei_and_redirect[with_ubtb_clear]` | 在上一项基础上检查已训练 uBTB useful 状态刷新，不夸大为全部 uBTB 状态已清零 |
| 同上 | `test_bpu_context_flush_mask_matrix_covers_control_encoding` | 一个 DUT 会话逐位检查七个 predictor mask 编码和事务完成 |
| 同上 | `test_bpu_context_flush_global_disable_preserves_idle_behavior` | 检查全局关闭时不启动刷新且 Frontend 继续前进 |
| 同上 | `test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats` | 检查 mask 锁存、忙时忽略、连续事务和恢复 |

执行：

```bash
export BPU_RUN_ID=$(date +%Y%m%d_%H%M%S)_bpu_refresh_dut

"$BPU_TARGET_FE/scripts/run_ucagent_delta_regression.sh" \
  --snapshot "$BPU_SNAPSHOT" \
  --run-id "$BPU_RUN_ID" \
  -- "$BPU_TARGET_FE/tests/test_bpu_context_flush.py"
```

必须得到 5 个真实 DUT item 的结果。若加载的是 FakeDUT、build ID 不一致、run binding 缺失或 observer 没有实际采样，结果不能进入正式功能证据。

## 10. 完整 Frontend 白盒预测器契约

白盒测试只加载 snapshot 中的完整 modified Frontend DUT，不再构建独立模块 DUT：

```bash
PYTHONPATH="$BPU_TARGET_FE" \
TB_ENABLE_DUT_TESTS=1 \
TB_DUT_BUILD_ROOT="$BPU_MOD_SRC/build-frontend" \
python -m pytest -q \
  "$BPU_TARGET_FE/tests/test_bpu_predictor_flush_whitebox.py"
```

每个可运行预测器执行：

```text
写入非初始状态
-> 证明刷新前状态真实存在
-> 触发 flush
-> 检查状态清零、刷新期无预测/训练/存储写
-> 检查 resetDone/完成时限
-> 检查旧状态不再命中
-> 重新训练并检查恢复
```

公共 SRAM、WriteBuffer、Queue 和 Replacer 作为所属预测器内部检查点，不单独设置测试 item。边界场景按真实接口选择：uBTB 验证 read 同拍和重复刷新；aBTB 验证 read 与 pending train 同拍；mBTB 验证 read 与 pending Queue/WriteBuffer；uTAGE 验证 train/write 同拍；所有已实现预测器均执行两次刷新。

当前分类：

```text
顶层测试：5 个实际 item
完整 Frontend 白盒预测器：ubtb、abtb、mbtb、utage，共 4 个实际 item
原冻结 RTL 实现阻塞：tage、sc、ittage、ras，共 4 个 RTL_IMPLEMENTATION_BLOCKED item
```

模式 B 中若后四项 RTL 已实现，应先逐项完成实现审计和完整 Frontend 白盒探针，再解除阻塞；不能只因源码出现 `contextFlush` 或 `resetDone` 就判定刷新正确。

## 11. 生成动态证据和可视化覆盖率报告

```bash
export BPU_RUN_ROOT=$BPU_SNAPSHOT/runs/$BPU_RUN_ID
export BPU_SCOPE=$BPU_SNAPSHOT/bpu_flush_strategy_scope.json
export BPU_SPEC=$BPU_SNAPSHOT/bpu_flush_strategy_delta_spec.json
export BPU_EVIDENCE=$BPU_RUN_ROOT/bpu_flush_strategy_evidence.json

python "$BPU_DELTA_CLI" build-bpu-flush-strategy-evidence \
  --snapshot "$BPU_SNAPSHOT" \
  --scope "$BPU_SCOPE" \
  --spec "$BPU_SPEC" \
  --functional-dir "$BPU_RUN_ROOT/funcov" \
  --run-manifest "$BPU_RUN_ROOT/run_manifest.json" \
  --output "$BPU_EVIDENCE"

python "$BPU_DELTA_CLI" validate-bpu-flush-strategy-evidence \
  --snapshot "$BPU_SNAPSHOT" \
  --scope "$BPU_SCOPE" \
  --spec "$BPU_SPEC" \
  --evidence "$BPU_EVIDENCE"
```

先生成不含 uBTB 补充模块覆盖的基础报告：

```bash
python "$BPU_DELTA_CLI" extract-delta-coverage \
  --snapshot "$BPU_SNAPSHOT" \
  --coverage-dir "$BPU_RUN_ROOT/coverage" \
  --functional-dir "$BPU_RUN_ROOT/funcov" \
  --spec "$BPU_SPEC" \
  --evidence "$BPU_EVIDENCE" \
  --run-manifest "$BPU_RUN_ROOT/run_manifest.json" \
  --output "$BPU_RUN_ROOT/delta_coverage.json" \
  --html "$BPU_RUN_ROOT/delta_coverage.html"

python "$BPU_DELTA_CLI" rescope-delta-coverage \
  --snapshot "$BPU_SNAPSHOT" \
  --input-report "$BPU_RUN_ROOT/delta_coverage.json" \
  --scope "$BPU_SCOPE" \
  --spec "$BPU_SPEC" \
  --evidence "$BPU_EVIDENCE" \
  --output "$BPU_SNAPSHOT/bpu_flush_strategy_coverage.json" \
  --html "$BPU_SNAPSHOT/bpu_flush_strategy_coverage.html"
```

若命令退出码为 2，但 HTML/JSON 已生成，表示报告中仍有显式 blocker；不能改写成 PASS。先阅读 blocker 再决定是补 RTL、补可观测信号、接模块 build，还是维持 `BLOCKED_IMPLEMENTATION`。

完整入口为：

```bash
"$BPU_TARGET_FE/scripts/run_bpu_flush_strategy.sh" \
  --snapshot "$BPU_SNAPSHOT" \
  --source-root "$BPU_MOD_SRC" \
  --spec-dir "$BPU_SPEC_DIR" \
  --feature-baseline-ref "$BPU_BASE_REF" \
  --modified-ref "$BPU_MOD_REF" \
  --run-id "$(date +%Y%m%d_%H%M%S)_full" \
  -- "$BPU_TARGET_FE/tests/test_bpu_context_flush.py"
```

该入口要求 scope 已经生成并审批，而且会运行 uBTB module line closure。目标环境必须能调用 Picker 并从本 snapshot 的 exact modified RTL 构建 `MicroBtbClosure`；不能复制源环境的 module 动态库或补充 `.dat`。当前脚本中的 `--source-root`、`--spec-dir` 和 ref 参数不会代替第 8 节的 scope 生成/审批步骤。

## 12. 重新生成测试清单

先基于迁移的静态测试来源基线分类：

```bash
export BPU_TEST_BASELINE=$BPU_TARGET_FE/data/test_baselines/ucagent_preexisting
export BPU_TEST_CATALOG=$BPU_TARGET_FE/data/test_baselines/current_test_catalog.json

python "$BPU_DELTA_CLI" classify-tests \
  --baseline "$BPU_TEST_BASELINE" \
  --current "$BPU_TARGET_FE" \
  --output "$BPU_TEST_CATALOG"
```

生成审查清单：

```bash
python "$BPU_TARGET_FE/scripts/build_bpu_refresh_test_review.py" \
  --catalog "$BPU_TEST_CATALOG" \
  --pytest-log "$BPU_RUN_ROOT/pytest.log" \
  --scope "$BPU_SCOPE" \
  --spec "$BPU_SPEC" \
  --evidence "$BPU_EVIDENCE" \
  --output-json "$BPU_SNAPSHOT/bpu_refresh_test_review.json" \
  --output-markdown "$BPU_SNAPSHOT/bpu_refresh_test_review.md"
```

若另有 harness/tool/module contract 日志，可以重复传入 `--pytest-log`。最终清单固定按以下顺序展示：

```text
测试文件
-> 测试 item
-> 本次结果
-> 功能/作用
```

清单还必须显示测试来源、KEEP/EXCLUDE/KEEP_HARNESS_ONLY/KEEP_RTL_IMPLEMENTATION_BLOCKED 决策和对应功能点，避免重复测试或纯预测测试被计入刷新功能覆盖。

## 13. 打开可视化报告

在目标服务器运行只读 HTTP 服务：

```bash
python -m http.server 18767 \
  --bind 127.0.0.1 \
  --directory "$BPU_SNAPSHOT"
```

在本地建立 SSH 隧道：

```bash
ssh -N -L 18767:127.0.0.1:18767 zhoudongdong@<目标服务器名>
```

浏览器打开：

```text
http://127.0.0.1:18767/bpu_flush_strategy_coverage.html
```

## 14. 验收清单

- [ ] 验证控制面使用 `XiangShan`，RTL 构建来自 `XiangShan-frontend`，二者没有混淆。
- [ ] 目标现有工作区修改已保留，13 个冲突文件完成逐项合并。
- [ ] 没有迁移旧 `.dat`、波形、动态库、identity、approval、run manifest 或 HTML/JSON 结果。
- [ ] baseline/modified 使用相同构建 overlay、配置和工具版本。
- [ ] baseline source clean；modified commit/patch 和 SPEC commit 均已冻结并记录。
- [ ] 新 snapshot 的 diff 和 scope 分别完成人工审批，`check` 与 source identity 均 PASS。
- [ ] 5 个真实 Frontend DUT item 有本次 run binding 和非空动态证据。
- [ ] harness/tool 单测与真实 DUT 证据分开统计。
- [ ] 未实现预测器显示 `RTL_IMPLEMENTATION_BLOCKED`，缺内部信号显示 `RTL_OBSERVABILITY_BLOCKED`，没有伪装成 PASS/skip。
- [ ] 每个 VERIFIED 功能点都有 `attempts > 0` 的 checker/断言证据；无事件发生时保持 VACUOUS/INCOMPLETE。
- [ ] 测试清单按“文件 -> item -> 结果 -> 功能/作用”生成，并排除重复或与刷新无关的用例。
- [ ] 可视化 HTML 来自目标侧新 run，页面中的 pair、build、run 和 coverage 文件 hash 能相互对应。

## 15. 旧结果的正确用途

源环境的以下结果只能用于迁移前后趋势参考，不能作为目标验收阈值或直接签核：

```text
增量代码覆盖率：2856 / 3106 = 91.95%
当前可验证功能覆盖：4 / 10 = 40.00%
原生 Verilator line：216 / 217 = 99.54%
```

目标环境的正式数字必须由本指南生成的新 snapshot、新 modified DUT、新 run manifest 和新 evidence 重新计算。
