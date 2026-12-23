from __future__ import annotations

import difflib
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from .approval import require_approved_snapshot
from .schema import file_sha256, read_json, utc_now, write_json


SPEC01_SCOPE_ID = "SPEC01_BPU_FLUSH"
STRATEGY_SCOPE_ID = "BPU_FLUSH_STRATEGY"
SPEC01_SOURCE_FILES = (
    "src/main/scala/top/Configs.scala",
    "src/main/scala/top/YamlParser.scala",
    "src/main/scala/xiangshan/Parameters.scala",
    "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala",
    "src/main/scala/xiangshan/backend/fu/NewCSR/NewCSR.scala",
    "src/main/scala/xiangshan/frontend/Frontend.scala",
    "src/main/scala/xiangshan/frontend/bpu/Abstracts.scala",
    "src/main/scala/xiangshan/frontend/bpu/Bpu.scala",
    "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala",
    "src/main/scala/xiangshan/frontend/bpu/Bundles.scala",
)
SPEC01_RTL_PATHS = {
    "rtl/Bpu.sv",
    "rtl/BpuFlushCtrl.sv",
    "rtl/DelayN.sv",
    "rtl/DelayN_2.sv",
    "rtl/Frontend.sv",
    "rtl/FrontendTop.sv",
}
_FEATURE_RTL_RE = re.compile(
    r"(?:bpuFlush|FlushEnable|contextFlush|bpuFlushing|activeFlushMask|"
    r"flushMask|flushState|resetDone|io_flush|acceptFlush|redirectEn)",
    re.IGNORECASE,
)
_HUNK_RE = re.compile(r"^@@ -(?P<old>\d+)(?:,(?P<old_count>\d+))? "
                      r"\+(?P<new>\d+)(?:,(?P<new_count>\d+))? @@")
_SPEC_PATH_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("00-BPU刷新机制编译开关实现方案.md", ("/top/Configs.scala", "/top/YamlParser.scala", "/xiangshan/Parameters.scala")),
    ("02-uBTB设计分析与刷新方案.md", ("/bpu/ubtb/",)),
    ("03-aBTB设计分析与刷新方案.md", ("/bpu/abtb/",)),
    ("04-mBTB设计分析与刷新方案.md", ("/bpu/mbtb/",)),
    ("05-uTAGE设计分析与刷新方案.md", ("/bpu/utage/",)),
    ("06-RAS设计分析与刷新方案.md", ("/bpu/ras/Ras.scala",)),
    ("07-uRAS设计分析与刷新方案.md", ("/bpu/ras/MicroRas.scala",)),
    ("08-TAGE设计分析与刷新方案.md", ("/bpu/tage/",)),
    ("09-SC设计分析与刷新方案.md", ("/bpu/sc/",)),
    ("10-ITTAGE设计分析与刷新方案.md", ("/bpu/ittage/",)),
    ("11-PHR设计分析与刷新方案.md", ("/bpu/history/phr/",)),
    ("12-CommonHR设计分析与刷新方案.md", ("/bpu/history/commonhr/",)),
)


FEATURES: tuple[dict[str, Any], ...] = (
    {
        "fc_id": "FC-BPU-FLUSH-01",
        "title": "HasBpuFlush 编译配置生效",
        "section": "§2.2/§5.1",
        "occurrence": {"event": "elaboration", "signals": ["HasBpuFlush"]},
        "checker": "启用时生成刷新端口和控制器，关闭时结构消除",
    },
    {
        "fc_id": "FC-BPU-FLUSH-02",
        "title": "sbpctl 总刷新使能位",
        "section": "§3.1",
        "occurrence": {"event": "CSR read/write", "signals": ["BPU_FLUSH_EN"]},
        "checker": "bit7 可读写且复位值符合规格",
    },
    {
        "fc_id": "FC-BPU-FLUSH-03",
        "title": "七个子预测器刷新使能传递",
        "section": "§3.1/§3.2/§5.3.1",
        "occurrence": {"event": "flush mask configuration", "signals": ["*FlushEnable"]},
        "checker": "bit[14:8] 逐位到达 BPU，未发生错位或丢失",
    },
    {
        "fc_id": "FC-BPU-FLUSH-04",
        "title": "fence.i phase-1 触发 waiting",
        "section": "§4.2.1/§5.2",
        "occurrence": {"event": "fencei", "signals": ["io.fencei", "bpu.io.flush"]},
        "checker": "总使能打开时只接受一次 phase-1，并进入 waiting",
    },
    {
        "fc_id": "FC-BPU-FLUSH-05",
        "title": "redirect phase-2 触发 flushing",
        "section": "§4.2.2/§5.2",
        "occurrence": {"event": "redirect.valid after phase-1", "signals": ["redirectEn"]},
        "checker": "waiting 中首个 redirect 触发 flushing，其他状态不误触发",
    },
    {
        "fc_id": "FC-BPU-FLUSH-06",
        "title": "四状态刷新 FSM 完整迁移",
        "section": "§5.2",
        "occurrence": {"event": "accepted flush transaction", "signals": ["flushState"]},
        "checker": "idle->waiting->flushing->done->idle 顺序和驻留周期正确",
    },
    {
        "fc_id": "FC-BPU-FLUSH-07",
        "title": "activeFlushMask 事务开始锁存并保持",
        "section": "§5.3.1",
        "occurrence": {"event": "acceptFlush", "signals": ["flushMask", "activeFlushMask"]},
        "checker": "事务中途 CSR 改写不改变本轮 activeFlushMask",
    },
    {
        "fc_id": "FC-BPU-FLUSH-08",
        "title": "contextFlush 仅拉高一拍",
        "section": "§2.3/§5.2.2",
        "occurrence": {"event": "waiting to flushing", "signals": ["contextFlush"]},
        "checker": "每个已接受事务恰好一个 contextFlush 脉冲",
    },
    {
        "fc_id": "FC-BPU-FLUSH-09",
        "title": "bpuFlushing 覆盖完整刷新窗口",
        "section": "§2.3/§5.2.2/§5.4",
        "occurrence": {"event": "flush window", "signals": ["bpuFlushing"]},
        "checker": "从 contextFlush 到完成迁移期间持续为高，之后及时解除",
    },
    {
        "fc_id": "FC-BPU-FLUSH-10",
        "title": "仅聚合本轮选中预测器的 resetDone",
        "section": "§5.3.2/§5.3.3",
        "occurrence": {"event": "selected predictor completion", "signals": ["resetDone"]},
        "checker": "未选中预测器不阻塞，选中预测器全部完成后才结束",
    },
    {
        "fc_id": "FC-BPU-FLUSH-11",
        "title": "刷新禁用时不得改变原有行为",
        "section": "§3.1/§5.2",
        "occurrence": {"event": "fencei with bpuFlushEn=0", "signals": ["bpuFlushEn"]},
        "checker": "FSM 保持 idle，子预测器不收到刷新或训练阻塞",
    },
    {
        "fc_id": "FC-BPU-FLUSH-12",
        "title": "刷新完成后预测与训练恢复且不重复触发",
        "section": "§4.3/§5.4",
        "occurrence": {"event": "post-flush lookup and train", "signals": ["bpuFlushing"]},
        "checker": "完成后可继续提交，后续 redirect 不重复产生 contextFlush",
    },
)


INVARIANTS: tuple[dict[str, Any], ...] = (
    {
        "assertion_id": "AS-BPU-FLUSH-01",
        "scope": "BpuFlushCtrl",
        "attempt_condition": "bpuFlushEn == 0",
        "property": "io.flush 不得使 flushState 离开 idle",
        "required_signals": ["bpuFlushEn", "flushState", "flush"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-02",
        "scope": "BpuFlushCtrl",
        "attempt_condition": "flushState != idle",
        "property": "新的 io.flush 不得重启或覆盖当前刷新事务",
        "required_signals": ["flushState", "activeFlushMask", "flush"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-03",
        "scope": "BpuFlushCtrl",
        "attempt_condition": "flushState == waiting && !redirectEn",
        "property": "contextFlush 必须保持低",
        "required_signals": ["flushState", "contextFlush"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-04",
        "scope": "Bpu",
        "attempt_condition": "刷新事务进行中",
        "property": "activeFlushMask 在整个事务内稳定",
        "required_signals": ["flushState", "activeFlushMask"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-05",
        "scope": "Bpu",
        "attempt_condition": "预测器未被 activeFlushMask 选中",
        "property": "该预测器 contextFlush 和 bpuFlushing 始终为低",
        "required_signals": ["activeFlushMask", "predictor contextFlush", "predictor bpuFlushing"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-06",
        "scope": "Bpu",
        "attempt_condition": "bpuFlushing",
        "property": "旧上下文训练不得写入已清理的预测器状态",
        "required_signals": ["bpuFlushing", "predictor train", "predictor SRAM write"],
    },
)


STRATEGY_FEATURE_DEFS: tuple[dict[str, Any], ...] = (
    {
        "fg_id": "FG-BPU-FLUSH-CONTROL",
        "fc_id": "FC-BPU-FLUSH-COMPILE",
        "title": "编译期开关与结构裁剪",
        "source_paths": (
            "src/main/scala/top/Configs.scala",
            "src/main/scala/top/YamlParser.scala",
            "src/main/scala/xiangshan/Parameters.scala",
        ),
        "occurrence": {"event": "HasBpuFlush 双配置 elaboration", "signals": ["HasBpuFlush"]},
        "internal": "HasBpuFlush=true 生成刷新结构，false 时刷新端口、FSM 和专用状态消失",
        "external": "关闭配置保持未引入刷新机制时的接口和数据通路结构",
        "external_signals": ["HasBpuFlush"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-CONTROL",
        "fc_id": "FC-BPU-FLUSH-CONTROL",
        "title": "刷新控制字段与 Frontend 运行时使能",
        "source_paths": (
            "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala",
            "src/main/scala/xiangshan/backend/fu/NewCSR/NewCSR.scala",
            "src/main/scala/xiangshan/frontend/bpu/Abstracts.scala",
            "src/main/scala/xiangshan/frontend/bpu/Bundles.scala",
        ),
        "occurrence": {
            "event": "配置 BPU flush 控制字段",
            "signals": [
                "bpuFlushEn",
                "ubtbFlushEnable",
                "abtbFlushEnable",
                "mbtbFlushEnable",
                "tageFlushEnable",
                "scFlushEnable",
                "ittageFlushEnable",
                "rasFlushEnable",
            ],
        },
        "internal": "CSR 字段编码及 Frontend 边界八个控制位均无错位地到达 activeFlushMask",
        "external": "总使能关闭时 fence.i 不启动刷新且原取指行为继续",
        "internal_signals": [
            "NewCSR sbpctl fields",
            "bpuFlushEn",
            "ubtbFlushEnable",
            "abtbFlushEnable",
            "mbtbFlushEnable",
            "tageFlushEnable",
            "scFlushEnable",
            "ittageFlushEnable",
            "rasFlushEnable",
        ],
        "external_signals": ["bpuFlushEn", "flushState", "toFtq_commit_valid"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-CONTROL",
        "fc_id": "FC-BPU-FLUSH-PROTOCOL",
        "title": "fence.i/redirect 两阶段刷新事务协议",
        "source_paths": (
            "src/main/scala/xiangshan/frontend/bpu/Bpu.scala",
            "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala",
            "src/main/scala/xiangshan/frontend/bpu/FallThroughPredictor.scala",
        ),
        "occurrence": {"event": "完整刷新事务", "signals": ["flushState", "contextFlush", "bpuFlushing"]},
        "internal": "idle->waiting->flushing->done->idle，contextFlush 恰好一拍且 bpuFlushing 覆盖窗口",
        "external": "事务完成后取指/提交恢复，且同一事务不被额外 redirect 重复启动",
        "external_signals": ["flushState", "contextFlush", "toFtq_commit_valid"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-FENCE-TIME",
        "fc_id": "FC-BPU-FLUSH-FENCE-TIME",
        "title": "FENCE.TIME 译码、顺序化与 BPU phase-1 请求",
        "source_paths": (
            "src/main/scala/xiangshan/backend/decode/DecodeUnit.scala",
            "src/main/scala/xiangshan/backend/fu/Fence.scala",
            "src/main/scala/xiangshan/backend/fu/FuConfig.scala",
            "src/main/scala/xiangshan/backend/rename/Rename.scala",
            "src/main/scala/xiangshan/XSCore.scala",
            "src/main/scala/xiangshan/frontend/Frontend.scala",
            "src/main/scala/xiangshan/package.scala",
        ),
        "occurrence": {
            "event": "HasBpuFlush=true 时执行带 AS/SD/VM 标志的 FENCE.TIME",
            "signals": ["FENCE_TIME", "fencetime", "bpuFlush", "io.bpuFlush"],
        },
        "internal": "译码、Fence FU 专用状态和 XSCore 到 Frontend 的 bpuFlush 通路仅在 HasBpuFlush=true 时存在",
        "external": "AS/SD/VM 任一置位时仅发起 BPU phase-1 请求；不触发 ICache 失效，随后由 ROB redirect 进入既有 phase-2 刷新",
        "external_signals": ["bpuFlush", "fencei", "BpuFlushCtrl"],
        "spec_documents": ["13-FENCE.TIME指令实现方案.md"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-CONTROL",
        "fc_id": "FC-BPU-FLUSH-MASK",
        "title": "activeFlushMask 锁存与完成聚合",
        "source_paths": (),
        "occurrence": {"event": "七个预测器 mask 位逐位刷新", "signals": ["flushMask", "activeFlushMask", "resetDone"]},
        "internal": "七个可配置位逐位进入 activeFlushMask，且 activeFlushMask 在事务期间稳定",
        "external": "每种 mask 均能按当前 resetDone 聚合结果结束事务；具体子预测器清零由各自功能点签核",
        "external_signals": ["activeFlushMask", "resetDone", "flushState"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-CONTROL",
        "fc_id": "FC-BPU-FLUSH-RECOVERY",
        "title": "刷新禁用、忙时请求与重复事务恢复",
        "source_paths": (),
        "occurrence": {"event": "禁用场景及连续两次刷新", "signals": ["bpuFlushEn", "flushState", "bpuFlushing"]},
        "internal": "busy 期间忽略新请求，下一次 idle 事务使用新 mask",
        "external": "刷新后 lookup/commit 恢复；旧预测器状态不泄漏由 AS-BPU-FLUSH-07 单独签核",
        "external_signals": ["flushState", "bpuFlushing", "toFtq_commit_valid"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-IMPLEMENTED",
        "fc_id": "FC-BPU-FLUSH-UBTB",
        "title": "uBTB 状态、流水与替换器刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/ubtb/",),
        "occurrence": {
            "event": "uBTB 训练后执行刷新",
            "signals": ["entries_0_usefulCnt_value", "uBTB entries", "uBTB replacer"],
        },
        "internal": "entries/useful/replacer 和旧流水状态清零，窗口内不接受旧训练",
        "external": "刷新前训练状态不再影响刷新后预测并可重新训练",
        "external_signals": ["uBTB lookup", "uBTB train", "uBTB prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-IMPLEMENTED",
        "fc_id": "FC-BPU-FLUSH-ABTB",
        "title": "aBTB SRAM、流水与替换器刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/abtb/",),
        "occurrence": {"event": "aBTB 非空后执行刷新", "signals": ["aBTB SRAM", "aBTB pipeline", "aBTB replacer"]},
        "internal": "SRAM、流水和替换状态完成清零且 resetDone 时序正确",
        "external": "刷新前 aBTB entry 不再命中，刷新后可重新训练",
        "external_signals": ["aBTB lookup", "aBTB train", "aBTB prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-IMPLEMENTED",
        "fc_id": "FC-BPU-FLUSH-MBTB",
        "title": "mBTB SRAM、计数器与替换器刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/mbtb/",),
        "occurrence": {"event": "mBTB 非空后执行刷新", "signals": ["mBTB entry SRAM", "mBTB counter SRAM", "mBTB replacer"]},
        "internal": "entry/counter SRAM、流水和替换状态完成清零且无旧写回",
        "external": "刷新前 mBTB entry 不再命中，刷新后可重新训练",
        "external_signals": ["mBTB lookup", "mBTB train", "mBTB prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-IMPLEMENTED",
        "fc_id": "FC-BPU-FLUSH-SHARED-STATE",
        "title": "共享 WriteBuffer 与 ReplacerState 刷新",
        "source_paths": (
            "src/main/scala/xiangshan/frontend/bpu/WriteBuffer.scala",
            "src/main/scala/xiangshan/frontend/bpu/replacer/ReplacerState.scala",
        ),
        "occurrence": {"event": "dirty/shadowValid/replacer 非空后刷新", "signals": ["WriteBuffer dirty", "WriteBuffer shadowValid", "ReplacerState"]},
        "internal": "contextFlush 清 dirty/shadowValid/replacer，窗口内无 enqueue 或 SRAM write",
        "external": "刷新后旧 shadow entry 不抑制新训练写入",
        "external_signals": ["WriteBuffer enqueue", "WriteBuffer SRAM write", "ReplacerState"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-IMPLEMENTED",
        "fc_id": "FC-BPU-FLUSH-UTAGE",
        "title": "uTAGE 表、bypass 与训练流水刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/utage/",),
        "occurrence": {"event": "uTAGE provider/bypass 非空后刷新", "signals": ["uTAGE table", "BypassShadowBuffer", "uTAGE pipeline"]},
        "internal": "表、useful、bypass 和流水状态清零，窗口内阻断旧训练",
        "external": "刷新前 provider 不再影响方向预测并可重新训练",
        "external_signals": ["uTAGE lookup", "uTAGE train", "uTAGE prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-TAGE",
        "title": "TAGE 刷新实现与验证",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/tage/",),
        "occurrence": {"event": "TAGE 非空后刷新", "signals": ["TAGE tables", "TAGE useful", "TAGE pipeline"]},
        "internal": "所有表和 useful 状态真实清零后才 resetDone",
        "external": "刷新前 TAGE provider 不再影响预测",
        "external_signals": ["TAGE lookup", "TAGE train", "TAGE prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-SC",
        "title": "SC 刷新实现与验证",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/sc/",),
        "occurrence": {"event": "SC 表和阈值非初值后刷新", "signals": ["SC tables", "scThreshold", "SC pipeline"]},
        "internal": "SC 表、阈值和流水真实清零后才 resetDone",
        "external": "刷新前 SC 修正状态不再影响预测",
        "external_signals": ["SC lookup", "SC train", "SC prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-ITTAGE",
        "title": "ITTAGE 表、RegionWays 与目标流水刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/ittage/",),
        "occurrence": {"event": "ITTAGE target 状态非空后刷新", "signals": ["ITTAGE tables", "RegionWays", "s3_provided"]},
        "internal": "target 表、region、buffer 和有效流水清零后才 resetDone",
        "external": "刷新前间接目标不能在刷新后泄漏",
        "external_signals": ["ITTAGE lookup", "ITTAGE train", "ITTAGE prediction"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-PHR",
        "title": "PHR 折叠路径历史与流水刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/history/phr/",),
        "occurrence": {
            "event": "PHR 非初始路径历史后刷新",
            "signals": ["PHR ring history", "phrPtr", "folded PHR pipeline"],
        },
        "internal": "PHR 环形历史、指针、pending update 和 folded-history 流水清零后才允许恢复",
        "external": "刷新前 PHR 不得继续影响 TAGE/uTAGE/ITTAGE/SC/aBTB 的新上下文索引",
        "external_signals": ["PHR history", "folded PHR consumers"],
        "spec_documents": ["11-PHR设计分析与刷新方案.md"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-COMMONHR",
        "title": "CommonHR 全局历史与流水刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/history/commonhr/",),
        "occurrence": {
            "event": "CommonHR GHR/BW/IMLI 非初始后刷新",
            "signals": ["GHR", "BW history", "IMLI", "CommonHR pipeline"],
        },
        "internal": "GHR、BW、IMLI、历史队列、指针和 CommonHR 流水清零后才允许恢复",
        "external": "刷新前 CommonHR 不得继续影响 SC 的新上下文预测和训练",
        "external_signals": ["CommonHR history", "SC lookup/train"],
        "spec_documents": ["12-CommonHR设计分析与刷新方案.md"],
    },
    {
        "fg_id": "FG-BPU-FLUSH-REMAINING",
        "fc_id": "FC-BPU-FLUSH-RAS",
        "title": "RAS/uRAS 栈与推测流水刷新",
        "source_paths": ("src/main/scala/xiangshan/frontend/bpu/ras/",),
        "occurrence": {"event": "RAS/uRAS 非空后刷新", "signals": ["RAS stack", "uRAS stack", "RAS pipeline"]},
        "internal": "栈、栈指针和 pending push/pop 清零，窗口内阻断旧训练",
        "external": "刷新前返回地址不能在刷新后成为预测目标",
        "external_signals": ["RAS lookup", "RAS train", "RAS prediction"],
    },
)


STRATEGY_INVARIANTS: tuple[dict[str, Any], ...] = INVARIANTS + (
    {
        "assertion_id": "AS-BPU-FLUSH-07",
        "scope": "BPU predictors",
        "attempt_condition": "刷新完成后的首次 lookup/train",
        "property": "任何刷新前有效状态不得影响预测、替换或写回",
        "required_signals": ["predictor lookup", "predictor train", "predictor state", "predictor writeback"],
    },
    {
        "assertion_id": "AS-BPU-FLUSH-08",
        "scope": "selected predictor resetDone",
        "attempt_condition": "选中预测器 resetDone 上升",
        "property": "对应表、buffer、replacer 和流水清理条件均已满足",
        "required_signals": ["resetDone", "predictor table", "predictor buffer", "predictor replacer", "predictor pipeline"],
    },
)


def _strategy_feature_id_for_source(path: str) -> str | None:
    for feature in STRATEGY_FEATURE_DEFS:
        for prefix in feature["source_paths"]:
            if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                return str(feature["fc_id"])
    return None


def _strategy_verification_readiness(source_root: Path, paths: list[str]) -> str:
    placeholder = any(
        re.search(
            r"io\.resetDone\.get\s*:=\s*true\.B",
            (source_root / path).read_text(encoding="utf-8", errors="replace"),
        )
        for path in paths
        if (source_root / path).is_file()
    )
    return "BLOCKED_IMPLEMENTATION" if placeholder else "ACTIVE_VERIFICATION"


def _strategy_feature_model_review(
    source_root: Path,
    source_files: list[str],
    features: list[dict[str, Any]],
    selected_ids: list[str],
    invariants: list[dict[str, Any]],
) -> dict[str, Any]:
    expected_feature_ids = {str(item["fc_id"]) for item in STRATEGY_FEATURE_DEFS}
    actual_feature_ids = {str(item["fc_id"]) for item in features}
    assigned_ids = [
        str(point_id)
        for feature in features
        for point_id in feature.get("delta_point_ids", [])
    ]
    source_file_set = set(map(str, source_files))
    assigned_sources = [
        str(path)
        for feature in features
        for path in feature.get("source_paths", [])
        if str(path) in source_file_set
    ]
    errors: list[str] = []
    if actual_feature_ids != expected_feature_ids:
        errors.append("feature-id-set")
    if any("AUTO" in feature_id for feature_id in actual_feature_ids):
        errors.append("auto-feature-remains")
    if len(assigned_ids) != len(set(assigned_ids)) or set(assigned_ids) != set(selected_ids):
        errors.append("delta-point-ownership")
    if len(assigned_sources) != len(set(assigned_sources)) or set(assigned_sources) != set(source_files):
        errors.append("source-ownership")
    for feature in features:
        layers = {str(item.get("layer", "")) for item in feature.get("semantic_checkers", [])}
        if layers != {"INTERNAL_PROTOCOL", "EXTERNAL_BEHAVIOR"}:
            errors.append(f"checker-layers:{feature.get('fc_id')}")
    if len(invariants) != len(STRATEGY_INVARIANTS) or any(
        "AUTO" in str(item.get("assertion_id", "")) for item in invariants
    ):
        errors.append("invariant-consolidation")

    feature_rows: list[dict[str, Any]] = []
    state_checker_pending = {
        "FC-BPU-FLUSH-ABTB",
        "FC-BPU-FLUSH-MBTB",
        "FC-BPU-FLUSH-UTAGE",
    }
    for feature in features:
        feature_id = str(feature["fc_id"])
        paths = list(map(str, feature.get("source_paths", [])))
        placeholder_paths = []
        for path in paths:
            source = source_root / path
            text = source.read_text(encoding="utf-8", errors="replace") if source.is_file() else ""
            if re.search(r"io\.resetDone\.get\s*:=\s*true\.B", text):
                placeholder_paths.append(path)
        if feature.get("planned_implementation_blocked"):
            disposition = "BLOCKED_PLACEHOLDER_IMPLEMENTATION"
            rationale = "当前 DUT 未提供 contextFlush/resetDone 刷新接口；保留未来白盒契约，不进入当前分母"
        elif placeholder_paths and feature_id in {
            "FC-BPU-FLUSH-TAGE",
            "FC-BPU-FLUSH-SC",
            "FC-BPU-FLUSH-ITTAGE",
            "FC-BPU-FLUSH-RAS",
        }:
            disposition = "BLOCKED_PLACEHOLDER_IMPLEMENTATION"
            rationale = "当前源码仍以 resetDone=true.B 占位，不能产生真实清零签核"
        elif feature_id == "FC-BPU-FLUSH-SHARED-STATE":
            disposition = "ACCEPTED_REQUIRES_WHITEBOX_OBSERVER"
            rationale = "WriteBuffer/ReplacerState 为多预测器共享状态，单列且需直接观察 dirty/shadowValid/replacer"
        elif feature_id in state_checker_pending:
            disposition = "ACCEPTED_REQUIRES_STATE_CLEAR_CHECKER"
            rationale = "resetDone 握手可见，但表项清零和 stale-state reprobe 尚无直接证据"
        elif feature_id == "FC-BPU-FLUSH-UBTB":
            disposition = "ACCEPTED_PARTIAL_WHITEBOX_EVIDENCE"
            rationale = "已有 useful 计数清零证据，但 entry/replacer/流水清理及 train-flush-reprobe 尚未证明，不能签核"
        else:
            disposition = "ACCEPTED"
            rationale = "职责边界、SPEC 依据和 checker 层次完整"
        feature_rows.append(
            {
                "fc_id": feature_id,
                "title": feature["title"],
                "disposition": disposition,
                "rationale": rationale,
            "source_paths": paths,
            "delta_point_count": len(feature.get("delta_point_ids", [])),
                "checker_ids": [
                    str(item["checker_id"])
                    for item in feature.get("semantic_checkers", [])
                ],
            "placeholder_paths": placeholder_paths,
            "planned_implementation_blocked": bool(
                feature.get("planned_implementation_blocked", False)
            ),
        }
        )
    active_feature_count = sum(
        feature.get("verification_readiness") != "BLOCKED_IMPLEMENTATION"
        for feature in features
    )
    blocked_feature_count = len(features) - active_feature_count
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "policy": "SEMANTIC_RESPONSIBILITY_NOT_FILE_COUNT",
        "merge_decision": (
            f"文件派生候选已合并为 {len(features)} 个语义职责点；其中 "
            f"{active_feature_count} 个实现就绪职责进入当前验证分母，"
            f"{blocked_feature_count} 个 resetDone 占位实现职责保留为未来计划且不进入当前分母。"
        ),
        "original_file_derived_feature_count": len(FEATURES) + len(source_files),
        "consolidated_feature_count": len(features),
        "source_file_count": len(source_files),
        "delta_point_count": len(selected_ids),
        "invariant_count": len(invariants),
        "errors": errors,
        "features": feature_rows,
    }


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.stdout.strip()


def _compress(lines: list[int]) -> list[dict[str, int]]:
    if not lines:
        return []
    result: list[dict[str, int]] = []
    start = previous = lines[0]
    for line in lines[1:]:
        if line == previous + 1:
            previous = line
            continue
        result.append({"start": start, "end": previous})
        start = previous = line
    result.append({"start": start, "end": previous})
    return result


def _source_changes(source_root: Path, baseline_ref: str, modified_ref: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return _source_changes_for_files(source_root, baseline_ref, modified_ref, list(SPEC01_SOURCE_FILES))


def _source_changes_for_files(
    source_root: Path,
    baseline_ref: str,
    modified_ref: str,
    source_files: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    command = ["diff", "--unified=0", f"{baseline_ref}..{modified_ref}", "--", *source_files]
    patch = _git(source_root, *command)
    ranges: dict[str, list[int]] = defaultdict(list)
    current_path = ""
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            current_path = line[6:]
            continue
        match = _HUNK_RE.match(line)
        if not match or not current_path:
            continue
        start = int(match.group("new"))
        count = int(match.group("new_count") or "1")
        ranges[current_path].extend(range(start, start + count))

    changes = [
        {"path": path, "modified_ranges": _compress(sorted(set(ranges.get(path, []))))}
        for path in source_files
        if ranges.get(path)
    ]
    display: list[dict[str, Any]] = []
    for item in changes:
        path = item["path"]
        try:
            before = _git(source_root, "show", f"{baseline_ref}:{path}").splitlines()
        except subprocess.CalledProcessError:
            before = []
        after_path = source_root / path
        after = after_path.read_text(encoding="utf-8", errors="replace").splitlines() if after_path.is_file() else []
        diff = list(difflib.unified_diff(before, after, fromfile="baseline", tofile="modified", n=2))
        baseline_lines = [line[1:] for line in diff if line.startswith("-") and not line.startswith("---")]
        modified_lines = [line[1:] for line in diff if line.startswith("+") and not line.startswith("+++")]
        display.append(
            {
                "path": path,
                "domain": "BPU/Flush",
                "rtl_paths": [],
                "hunks": [
                    {
                        "baseline_lines": baseline_lines,
                        "modified_lines": modified_lines,
                    }
                ],
                "modified_ranges": item["modified_ranges"],
            }
        )
    return changes, display


def _spec_source_references(spec_dir: Path) -> dict[str, list[str]]:
    """Extract explicit Scala file/directory references from every SPEC document."""
    references: dict[str, list[str]] = {}
    pattern = re.compile(r"src/main/scala/[A-Za-z0-9_./]+")
    for path in sorted(spec_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        references[path.name] = sorted(
            set(match.group(0).rstrip("`.,;:，。；") for match in pattern.finditer(text))
        )
    return references


def _changed_source_files(source_root: Path, baseline_ref: str, modified_ref: str) -> list[str]:
    output = _git(
        source_root, "diff", "--name-only", f"{baseline_ref}..{modified_ref}", "--", "src/main/scala"
    )
    return [line for line in output.splitlines() if line.endswith(".scala")]


def _strategy_source_selection(
    source_root: Path,
    baseline_ref: str,
    modified_ref: str,
    spec_references: dict[str, list[str]],
) -> tuple[list[str], dict[str, str], dict[str, list[str]]]:
    changed = _changed_source_files(source_root, baseline_ref, modified_ref)
    selected: list[str] = []
    reasons: dict[str, str] = {}
    documents: dict[str, list[str]] = {}
    for path in changed:
        is_bpu = "/frontend/bpu/" in f"/{path}/"
        matched_docs = [
            name
            for name, refs in spec_references.items()
            if any(path == ref or path.startswith(ref.rstrip("/") + "/") for ref in refs)
        ]
        for document, needles in _SPEC_PATH_RULES:
            if any(needle in path for needle in needles):
                matched_docs.append(document)
        if path in SPEC01_SOURCE_FILES:
            matched_docs.append("01-BPU刷新方案概览.md")
        if not is_bpu and not matched_docs:
            continue
        selected.append(path)
        reasons[path] = (
            "BPU_DIFF_AND_SPEC_REFERENCED" if is_bpu and matched_docs else
            "BPU_DIFF" if is_bpu else "SPEC_REFERENCED_EXTERNAL_MODULE"
        )
        documents[path] = sorted(set(matched_docs))
    return sorted(set(selected)), reasons, documents


def _strategy_rtl_scope(delta: dict[str, Any], source_files: set[str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for point in delta.get("delta_points", []):
        if not point.get("eligible_for_coverage_mapping") or not point.get("modified_lines"):
            continue
        mapped_sources = {
            "src/main/scala/" + str(mapping.get("source", "")).split("/src/main/scala/", 1)[-1]
            for mapping in point.get("source_mappings", [])
            if "/src/main/scala/" in str(mapping.get("source", ""))
        }
        selected_sources = sorted(mapped_sources & source_files)
        if not selected_sources:
            if point.get("exclusion_reason") != "bpu-flush-generated-specialization":
                continue
            selected_sources = ["<generated-from-bpu-flush-protocol>"]
        result.append(
            {
                "point_id": str(point["point_id"]),
                "path": str(point["path"]),
                "start": int(point["modified_lines"]["start"]),
                "end": int(point["modified_lines"]["end"]),
                "source_files": selected_sources,
            }
        )
    return sorted(result, key=lambda row: (row["path"], row["start"], row["point_id"]))


def _strategy_implementation_audit(
    source_root: Path,
    source_files: list[str],
    spec_dir: Path,
) -> list[dict[str, str]]:
    def source_text(relative: str) -> str:
        path = source_root / relative
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def evidence_line(relative: str, text: str, needle: str) -> str:
        line = next(
            (index for index, value in enumerate(text.splitlines(), 1) if needle in value),
            0,
        )
        return f"{relative}:{line}" if line else relative

    overview_path = spec_dir / "01-BPU刷新方案概览.md"
    overview = (
        overview_path.read_text(encoding="utf-8", errors="replace")
        if overview_path.is_file()
        else ""
    )
    reset_match = re.search(
        r"\|\s*\*\*BPU_FLUSH_EN\*\*\s*\|\s*7\s*\|\s*([01])\s*\|",
        overview,
    )
    required_reset = reset_match.group(1) if reset_match else "unknown"
    requires_latched_done = not bool(
        re.search(r"不(?:再)?增加\s*`?allResetDone`?\s*锁存", overview)
    )

    csr_path = "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala"
    csr_text = source_text(csr_path)
    csr_match = re.search(
        r"BPU_FLUSH_EN[^\n]*withReset\((true|false)\.B\)",
        csr_text,
    )
    csr_reset = csr_match.group(1) if csr_match else "unknown"
    ctrl_path = "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala"
    ctrl_text = source_text(ctrl_path)
    latched_done = bool(
        re.search(r"val\s+allResetDone\s*=\s*Reg", ctrl_text)
        or re.search(r"Reg\w*\([^\n]*resetDone", ctrl_text)
    )
    rows = [
        {
            "item": "BPU_FLUSH_EN 复位值",
            "status": (
                "IMPLEMENTED"
                if required_reset != "unknown"
                and csr_reset != "unknown"
                and int(csr_reset == "true") == int(required_reset)
                else "SPEC_MISMATCH"
            ),
            "spec_requirement": (
                f"复位值为 {required_reset}"
                if required_reset != "unknown"
                else "当前 RTL-SPEC 未解析到明确复位值"
            ),
            "implementation": (
                f"当前为 withReset({csr_reset}.B)"
                if csr_reset != "unknown"
                else "未能从当前源码解析复位值"
            ),
            "evidence": evidence_line(csr_path, csr_text, "BPU_FLUSH_EN"),
        },
        {
            "item": "allResetDone 锁存语义",
            "status": "IMPLEMENTED" if latched_done == requires_latched_done else "SPEC_MISMATCH",
            "spec_requirement": (
                "锁存 allResetDone 后驱动 FSM"
                if requires_latched_done
                else "直接使用聚合 resetDone，不增加 allResetDone 锁存"
            ),
            "implementation": (
                "已检测到 resetDone 锁存寄存器"
                if latched_done
                else "当前组合 resetDone 直接驱动状态迁移"
            ),
            "evidence": evidence_line(ctrl_path, ctrl_text, "resetDone"),
        },
    ]
    implemented_predictors: list[str] = []
    for path in source_files:
        if "/frontend/bpu/" not in path:
            continue
        source = source_root / path
        text = source.read_text(encoding="utf-8", errors="replace") if source.is_file() else ""
        placeholder = bool(
            re.search(r"io\.resetDone\.get\s*:=\s*true\.B", text)
        )
        consumes_flush = "contextFlush" in text or "bpuFlushing" in text
        clears_state = bool(
            re.search(
                r"when\s*\([^\n]*(?:contextFlush|bpuFlushing)[^\n]*\)[^{]*\{",
                text,
            )
            or "extra_reset.get :=" in text
            or "extraReset = HasBpuFlush" in text
        )
        reports_completion = bool(
            re.search(r"io\.resetDone\.get\s*:=\s*(?!true\.B)", text)
        )
        if placeholder:
            status = "PLACEHOLDER"
            implementation = "仅返回 resetDone=true，未实现模块内部状态清理"
        elif consumes_flush and (clears_state or reports_completion):
            status = "IMPLEMENTED"
            implementation = "已有 contextFlush 清理、bpuFlushing 门控或真实完成条件"
            implemented_predictors.append(Path(path).stem)
        elif consumes_flush:
            status = "PARTIAL_IMPLEMENTATION"
            implementation = "已接入刷新信号，但未检测到完整清零与完成条件"
        else:
            status = "INFRASTRUCTURE"
            implementation = "刷新配置、接口、分发或控制路径"
        rows.append(
            {"item": Path(path).stem, "status": status, "spec_requirement": "按对应 SPEC 清理状态并阻断旧训练", "implementation": implementation, "evidence": path}
        )
    placeholder_claim = bool(
        re.search(r"当前落地阶段暂不实现\s*02\s*[～~-]\s*10", overview)
        or re.search(r"02\s*[～~-]\s*10[^\n]*真实刷新[^\n]*留待后续", overview)
    )
    if placeholder_claim and implemented_predictors:
        rows.insert(
            2,
            {
                "item": "RTL-SPEC 当前阶段描述一致性",
                "status": "SPEC_INCONSISTENCY",
                "spec_requirement": "00/01 的落地阶段说明应与 02～05、Checklist 和当前源码一致",
                "implementation": (
                    "00/01 仍声明 02～10 为占位/后续；源码已检测到真实刷新实现："
                    + "、".join(sorted(set(implemented_predictors)))
                ),
                "evidence": str(overview_path),
            },
        )
    return rows


def _strategy_observability_audit(build_root: Path) -> list[dict[str, str]]:
    offset = build_root / "pylib/Frontend/Frontend_offset.yaml"
    text = offset.read_text(encoding="utf-8", errors="replace") if offset.is_file() else ""
    paths = (
        "Frontend_top.Frontend.inner_bpu.fc.flushState",
        "Frontend_top.Frontend.inner_bpu.fc.activeFlushMask",
        "Frontend_top.Frontend.inner_bpu.fc.io_flushMask",
        "Frontend_top.Frontend.inner_bpu.fc.io_contextFlush",
        "Frontend_top.Frontend.inner_bpu.fc.io_bpuFlushing",
    )
    rows = [
        {"signal": path, "status": "INTERNAL_BOUND" if f"name: {path}" in text else "NOT_OBSERVABLE", "method": "DUTFrontend.GetInternalSignal"}
        for path in paths
    ]
    rows.append(
        {"signal": "各子预测器内部 table/write-buffer/replacer 清零结果", "status": "NOT_OBSERVABLE", "method": "需随子模块实现增加稳定层次信号或 checker"}
    )
    return rows


def create_bpu_flush_strategy_scope(
    snapshot_dir: Path,
    source_root: Path,
    spec_dir: Path,
    output_path: Path,
    spec_output_path: Path,
    *,
    feature_baseline_ref: str,
    modified_ref: str,
) -> dict[str, Any]:
    """Build a cumulative scope for all changed BPU and SPEC-referenced modules."""
    delta = read_json(snapshot_dir / "rtl_delta.json")
    identity = read_json(snapshot_dir / "build_identity.json")
    actual_modified = _git(source_root, "rev-parse", "HEAD")
    resolved_baseline = _git(source_root, "rev-parse", feature_baseline_ref)
    resolved_modified = _git(source_root, "rev-parse", modified_ref)
    if actual_modified != resolved_modified:
        raise ValueError(f"modified source HEAD mismatch: expected {resolved_modified}, got {actual_modified}")
    if not spec_dir.is_dir():
        raise ValueError(f"SPEC directory does not exist: {spec_dir}")
    references = _spec_source_references(spec_dir)
    source_files, reasons, documents = _strategy_source_selection(
        source_root, resolved_baseline, resolved_modified, references
    )
    source_changes, source_deltas = _source_changes_for_files(
        source_root, resolved_baseline, resolved_modified, source_files
    )
    rtl_ranges = _strategy_rtl_scope(delta, set(source_files))
    selected_ids = sorted({row["point_id"] for row in rtl_ranges})
    by_id = {str(point["point_id"]): point for point in delta.get("delta_points", [])}
    source_to_rtl: dict[str, set[str]] = defaultdict(set)
    for point_id in selected_ids:
        for mapping in by_id[point_id].get("source_mappings", []):
            source = str(mapping.get("source", ""))
            if "/src/main/scala/" in source:
                relative = "src/main/scala/" + source.split("/src/main/scala/", 1)[-1]
                source_to_rtl[relative].add(by_id[point_id]["path"])
    for row in source_deltas:
        row["rtl_paths"] = sorted(source_to_rtl.get(row["path"], set()))
        row["domain"] = "BPU/刷新策略" if "/frontend/bpu/" in row["path"] else "SPEC引用外部模块"

    spec_commit = _git(spec_dir, "rev-parse", "HEAD")
    source_identity_path = snapshot_dir / "source_identity.json"
    source_identity = read_json(source_identity_path) if source_identity_path.is_file() else {}
    exact_mapping = (
        source_identity.get("status") == "PASS"
        and (source_identity.get("baseline") or {}).get("head") == resolved_baseline
        and (source_identity.get("modified") or {}).get("head") == resolved_modified
    )
    generated_protocol_ids = sorted(
        {
            row["point_id"]
            for row in rtl_ranges
            if "<generated-from-bpu-flush-protocol>" in row.get("source_files", [])
        }
    )
    feature_points: dict[str, set[str]] = defaultdict(set)
    source_feature_ids: dict[str, str] = {}
    for path in source_files:
        feature_id = _strategy_feature_id_for_source(path)
        if feature_id is None:
            raise ValueError(f"changed strategy source has no semantic feature owner: {path}")
        source_feature_ids[path] = feature_id
    for point_id in selected_ids:
        owners: set[str] = set()
        for mapping in by_id[point_id].get("source_mappings", []):
            source = str(mapping.get("source", ""))
            if "/src/main/scala/" not in source:
                continue
            relative = "src/main/scala/" + source.split("/src/main/scala/", 1)[-1]
            if relative in source_feature_ids:
                owners.add(source_feature_ids[relative])
        if not owners and point_id in generated_protocol_ids:
            owners.add("FC-BPU-FLUSH-MASK")
        if len(owners) != 1:
            raise ValueError(
                f"delta point requires exactly one consolidated feature owner: {point_id} owners={sorted(owners)}"
            )
        feature_points[next(iter(owners))].add(point_id)

    feature_sources: dict[str, list[str]] = defaultdict(list)
    for path, feature_id in source_feature_ids.items():
        feature_sources[feature_id].append(path)
    features: list[dict[str, Any]] = []
    feature_groups: list[dict[str, Any]] = []
    group_titles = {
        "FG-BPU-FLUSH-CONTROL": "配置、事务与恢复协议",
        "FG-BPU-FLUSH-FENCE-TIME": "FENCE.TIME BPU 子集",
        "FG-BPU-FLUSH-IMPLEMENTED": "已接入的状态刷新家族",
        "FG-BPU-FLUSH-REMAINING": "扩展预测器刷新家族",
    }
    for definition in STRATEGY_FEATURE_DEFS:
        feature_id = str(definition["fc_id"])
        point_ids = sorted(feature_points.get(feature_id, set()))
        paths = sorted(
            feature_sources.get(feature_id, [])
            or definition.get("source_paths", [])
        )
        spec_documents = sorted(
            {
                document
                for source_path in paths
                for document in documents.get(source_path, [])
            }
        )
        if definition.get("spec_documents"):
            spec_documents = sorted(
                set(spec_documents) | set(definition["spec_documents"])
            )
        if definition["fg_id"] == "FG-BPU-FLUSH-CONTROL":
            spec_documents = sorted(set(spec_documents) | {"00-BPU刷新机制编译开关实现方案.md", "01-BPU刷新方案概览.md"})
        checker_base = feature_id.replace("FC-", "CK-")
        feature = {
            "fc_id": feature_id,
            "title": definition["title"],
            "intent_status": "REVIEWED_CONSOLIDATION",
            "critical": True,
            "observability": "STATIC_ONLY" if feature_id == "FC-BPU-FLUSH-COMPILE" else "PARTIALLY_OBSERVABLE",
            "verification_readiness": (
                "BLOCKED_IMPLEMENTATION"
                if definition.get("planned_implementation_blocked")
                else _strategy_verification_readiness(source_root, paths)
                if definition["fg_id"] == "FG-BPU-FLUSH-REMAINING"
                else "ACTIVE_VERIFICATION"
            ),
            "delta_point_ids": point_ids,
            "occurrence": definition["occurrence"],
            "semantic_checkers": [
                {
                    "checker_id": checker_base + "-I",
                    "layer": "INTERNAL_PROTOCOL",
                    "attempt_condition": definition["occurrence"]["event"],
                    "pass_condition": definition["internal"],
                    "required_signals": list(
                        definition.get(
                            "internal_signals",
                            definition["occurrence"].get("signals", []),
                        )
                    ),
                },
                {
                    "checker_id": checker_base + "-E",
                    "layer": "EXTERNAL_BEHAVIOR",
                    "attempt_condition": "内部功能发生后执行外部 lookup/train/commit 或结构对比",
                    "pass_condition": definition["external"],
                    "required_signals": list(definition.get("external_signals", [])),
                },
            ],
            "spec_documents": spec_documents,
            "source_path": paths[0] if len(paths) == 1 else None,
            "source_paths": paths,
            "coverage_mapping_status": "MAPPED" if point_ids else "SEMANTIC_ONLY",
            "planned_implementation_blocked": bool(
                definition.get("planned_implementation_blocked", False)
            ),
        }
        features.append(feature)
    for group_id, title in group_titles.items():
        feature_groups.append(
            {
                "fg_id": group_id,
                "title": title,
                "features": [
                    feature
                    for definition, feature in zip(STRATEGY_FEATURE_DEFS, features)
                    if definition["fg_id"] == group_id
                ],
            }
        )
    invariants = [dict(item) for item in STRATEGY_INVARIANTS]
    model_review = _strategy_feature_model_review(
        source_root, source_files, features, selected_ids, invariants
    )

    scope = {
        "schema": "frontend-delta-verification-scope/v1",
        "created_at": utc_now(),
        "scope_id": STRATEGY_SCOPE_ID,
        "title": "BPU 刷新策略累计增量验证范围",
        "description": "固定 baseline，动态只运行最新 modified DUT；范围为全部修改 BPU 子模块与 SPEC 引用的修改外部模块并集。",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "spec": {"directory": str(spec_dir.resolve()), "repository_commit": spec_commit, "documents": [{"name": name, "sha256": file_sha256(spec_dir / name), "references": refs} for name, refs in sorted(references.items())]},
        "feature_source_baseline": {"mode": "STATIC_ONLY", "ref": resolved_baseline, "root": str(source_root.resolve())},
        "modified_source": {"ref": resolved_modified, "root": str(source_root.resolve())},
        "frozen_rtl_reference": {"baseline_root": identity["baseline"]["rtl_root"], "modified_root": identity["modified"]["rtl_root"], "baseline_dynamic_run": False, "modified_legacy_diff": str(Path(identity["modified"]["rtl_root"]) / ".__diff__")},
        "scope_boundary": {"primary": "所有发生修改的 BPU 子模块", "external_union": "SPEC 文档引用且发生修改的非 BPU 模块，以及由刷新字段扩展产生的协议特化 RTL", "excluded": "未发生内容修改、与刷新无关的 SRAM/MBIST/clock wrapper 和验证 harness RTL"},
        "selection_method": "ALL_CHANGED_BPU_PLUS_CHANGED_SPEC_REFERENCED_SOURCES_PLUS_FLUSH_GENERATED_SPECIALIZATIONS",
        "rtl_diff_normalization": delta.get("summary", {}).get("firtool_temp_alignment", {}),
        "mapping_status": "EXACT_SAME_BASELINE_RTL" if exact_mapping else "PRELIMINARY_NO_SAME_BASELINE_RTL",
        "mapping_note": (
            "冻结 RTL 已与本轮源码 baseline/modified 身份精确绑定。"
            if exact_mapping
            else "冻结 baseline RTL 的源码身份与 feature baseline ref 不一致；当前结果仅用于范围预审，不能签核。"
        ),
        "source_selection": [{"path": path, "reason": reasons[path], "spec_documents": documents.get(path, []), "feature_id": source_feature_ids[path]} for path in source_files],
        "source_changes": source_changes,
        "source_deltas": source_deltas,
        "rtl_line_ranges": rtl_ranges,
        "selected_delta_point_ids": selected_ids,
        "selected_modules": sorted({module for point_id in selected_ids for module in by_id[point_id].get("modules", [])}),
        "features": features,
        "invariants": invariants,
        "implementation_audit": _strategy_implementation_audit(
            source_root, source_files, spec_dir
        ),
        "observability_audit": _strategy_observability_audit(Path(str(identity["modified"]["build_root"]))),
        "ucagent_model_review": model_review,
        "feature_review": {"status": "AWAITING_REVIEW", "basis": "自动扫描全部 SPEC 与源码差异；需 UCAgent/人工审阅"},
    }
    write_json(output_path, scope)
    write_json(
        spec_output_path,
        {"schema": "frontend-delta-spec/v1", "pair_id": delta["pair_id"], "delta_sha256": delta["delta_sha256"], "scope_id": STRATEGY_SCOPE_ID, "feature_groups": feature_groups, "invariants": invariants, "unresolved_delta_point_ids": []},
    )
    return scope


def approve_bpu_flush_strategy_scope(
    snapshot_dir: Path,
    scope_path: Path,
    spec_path: Path,
    *,
    approver: str,
    note: str = "",
) -> dict[str, Any]:
    """Approve an exact, complete strategy scope after explicit technical review."""
    require_approved_snapshot(snapshot_dir)
    delta = read_json(snapshot_dir / "rtl_delta.json")
    source_identity = read_json(snapshot_dir / "source_identity.json")
    scope = read_json(scope_path)
    spec = read_json(spec_path)
    errors: list[str] = []
    for name, payload in (("scope", scope), ("spec", spec)):
        if payload.get("pair_id") != delta.get("pair_id"):
            errors.append(f"{name}:pair-id-mismatch")
        if payload.get("delta_sha256") != delta.get("delta_sha256"):
            errors.append(f"{name}:delta-sha256-mismatch")
    if source_identity.get("status") != "PASS":
        errors.append("source-identity-not-pass")
    if scope.get("mapping_status") != "EXACT_SAME_BASELINE_RTL":
        errors.append("scope-mapping-not-exact")
    if (scope.get("ucagent_model_review") or {}).get("status") != "PASS":
        errors.append("ucagent-model-review-not-pass")

    expected_ids = {
        str(point["point_id"])
        for point in delta.get("delta_points", [])
        if point.get("eligible_for_coverage_mapping") and point.get("modified_lines")
    }
    selected = list(map(str, scope.get("selected_delta_point_ids", [])))
    if len(selected) != len(set(selected)) or set(selected) != expected_ids:
        errors.append("scope-does-not-select-each-eligible-point-once")
    assigned = [
        str(point_id)
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
        for point_id in feature.get("delta_point_ids", [])
    ] + list(map(str, spec.get("unresolved_delta_point_ids", [])))
    if len(assigned) != len(set(assigned)) or set(assigned) != expected_ids:
        errors.append("spec-does-not-assign-each-eligible-point-once")
    if errors:
        raise ValueError("strategy scope approval blocked: " + ", ".join(errors))

    review = {
        "status": "APPROVED",
        "approver": str(approver),
        "approved_at": utc_now(),
        "note": str(note),
        "basis": "explicit technical review of the exact source/RTL/spec binding",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "approved_feature_ids": [
            str(feature["fc_id"])
            for group in spec.get("feature_groups", [])
            for feature in group.get("features", [])
        ],
        "approved_delta_point_count": len(expected_ids),
    }
    scope["feature_review"] = review
    write_json(scope_path, scope)
    approval = {
        "schema": "frontend-bpu-flush-scope-approval/v1",
        **review,
        "scope_path": str(scope_path.resolve()),
        "scope_sha256": file_sha256(scope_path),
        "spec_path": str(spec_path.resolve()),
        "spec_sha256": file_sha256(spec_path),
    }
    write_json(snapshot_dir / "bpu_flush_strategy_scope_approval.json", approval)
    return approval


def _changed_line_owners(delta: dict[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for point in delta.get("delta_points", []):
        if not point.get("eligible_for_coverage_mapping") or point.get("path") not in SPEC01_RTL_PATHS:
            continue
        modified = point.get("modified_lines")
        if not modified:
            continue
        for line in range(int(modified["start"]), int(modified["end"]) + 1):
            result[(str(point["path"]), line)] = point
    return result


def _rtl_scope(delta: dict[str, Any], rtl_root: Path) -> list[dict[str, Any]]:
    owners = _changed_line_owners(delta)
    selected: dict[tuple[str, str], list[int]] = defaultdict(list)
    for path in sorted(SPEC01_RTL_PATHS):
        source = rtl_root.parent / path
        if not source.is_file():
            continue
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        in_flush_instance = False
        for line_number, text in enumerate(lines, 1):
            owner = owners.get((path, line_number))
            if owner is None:
                continue
            if path == "rtl/BpuFlushCtrl.sv":
                include = True
            else:
                if "BpuFlushCtrl fc (" in text:
                    in_flush_instance = True
                include = bool(_FEATURE_RTL_RE.search(text)) or in_flush_instance
                if in_flush_instance and text.strip() == ");":
                    in_flush_instance = False
            if include:
                selected[(str(owner["point_id"]), path)].append(line_number)

    result: list[dict[str, Any]] = []
    for (point_id, path), lines in sorted(selected.items(), key=lambda item: (item[0][1], item[1][0])):
        for interval in _compress(sorted(set(lines))):
            result.append({"point_id": point_id, "path": path, **interval})
    return result


def _point_feature(point: dict[str, Any]) -> str:
    path = str(point.get("path", ""))
    text = " ".join(map(str, point.get("after_units", []))).lower()
    if path == "rtl/BpuFlushCtrl.sv":
        return "FC-BPU-FLUSH-06"
    if "contextflush" in text:
        return "FC-BPU-FLUSH-08"
    if "bpuflushing" in text:
        return "FC-BPU-FLUSH-09"
    if "resetdone" in text:
        return "FC-BPU-FLUSH-10"
    if "activeflushmask" in text or "flushmask" in text:
        return "FC-BPU-FLUSH-07"
    if "io_flush" in text and path in {"rtl/Frontend.sv", "rtl/Bpu.sv"}:
        return "FC-BPU-FLUSH-04"
    return "FC-BPU-FLUSH-03"


def build_scoped_delta(delta: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    if scope.get("pair_id") != delta.get("pair_id") or scope.get("delta_sha256") != delta.get("delta_sha256"):
        raise ValueError("scope is not bound to this approved RTL delta")
    by_id = {str(item["point_id"]): item for item in delta.get("delta_points", [])}
    points = []
    for row in scope.get("rtl_line_ranges", []):
        original = by_id.get(str(row.get("point_id", "")))
        if original is None:
            raise ValueError(f"scope references unknown delta point: {row.get('point_id')}")
        scoped = dict(original)
        scoped["modified_lines"] = {"start": int(row["start"]), "end": int(row["end"])}
        scoped["scope_id"] = scope["scope_id"]
        points.append(scoped)
    result = dict(delta)
    result["delta_points"] = points
    result["summary"] = {
        "scope_id": scope["scope_id"],
        "delta_point_count": len(set(item["point_id"] for item in points)),
        "modified_in_scope_hunk_count": len(points),
    }
    return result


def create_bpu_flush_scope(
    snapshot_dir: Path,
    source_root: Path,
    spec_path: Path,
    output_path: Path,
    spec_output_path: Path,
    *,
    feature_baseline_ref: str,
    modified_ref: str,
) -> dict[str, Any]:
    delta = read_json(snapshot_dir / "rtl_delta.json")
    identity = read_json(snapshot_dir / "build_identity.json")
    actual_modified = _git(source_root, "rev-parse", "HEAD")
    resolved_baseline = _git(source_root, "rev-parse", feature_baseline_ref)
    resolved_modified = _git(source_root, "rev-parse", modified_ref)
    if actual_modified != resolved_modified:
        raise ValueError(f"modified source HEAD mismatch: expected {resolved_modified}, got {actual_modified}")
    if not spec_path.is_file():
        raise ValueError(f"SPEC 01 does not exist: {spec_path}")
    spec_repo = spec_path.parents[1]
    spec_commit = _git(spec_repo, "rev-parse", "HEAD")
    source_changes, source_deltas = _source_changes(source_root, resolved_baseline, resolved_modified)
    rtl_ranges = _rtl_scope(delta, Path(str(identity["modified"]["rtl_root"])))
    selected_ids = sorted({str(item["point_id"]) for item in rtl_ranges})
    source_to_rtl: dict[str, set[str]] = defaultdict(set)
    by_id = {str(item["point_id"]): item for item in delta.get("delta_points", [])}
    for point_id in selected_ids:
        point = by_id[point_id]
        for mapping in point.get("source_mappings", []):
            source_to_rtl[Path(str(mapping.get("source", ""))).name].add(str(point["path"]))
    for row in source_deltas:
        row["rtl_paths"] = sorted(source_to_rtl.get(Path(row["path"]).name, set()))

    audit = [
        {
            "item": "BPU_FLUSH_EN 复位值",
            "status": "SPEC_MISMATCH",
            "spec_requirement": "复位值为 0",
            "implementation": "withReset(true.B)",
            "evidence": "src/main/scala/xiangshan/backend/fu/NewCSR/CSRCustom.scala:79",
        },
        {
            "item": "fence.i phase-1 抄送",
            "status": "IMPLEMENTED",
            "spec_requirement": "RegNext(fencei) 同时送 iCache 和 BPU",
            "implementation": "fencei_reg 同源连接",
            "evidence": "src/main/scala/xiangshan/frontend/Frontend.scala:242",
        },
        {
            "item": "四状态刷新控制器",
            "status": "IMPLEMENTED",
            "spec_requirement": "idle/waiting/flushing/done",
            "implementation": "独立 BpuFlushCtrl 模块",
            "evidence": "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala:36",
        },
        {
            "item": "allResetDone 锁存语义",
            "status": "SPEC_MISMATCH",
            "spec_requirement": "resetDone 先锁存为 allResetDone 再驱动迁移",
            "implementation": "组合 io.resetDone 直接驱动 flushing->done",
            "evidence": "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala:51",
        },
        {
            "item": "刷新 mask 事务内稳定",
            "status": "IMPLEMENTED",
            "spec_requirement": "逐预测器使能门控",
            "implementation": "phase-1 接受时锁存 activeFlushMask",
            "evidence": "src/main/scala/xiangshan/frontend/bpu/BpuFlushCtrl.scala:40",
        },
        {
            "item": "子预测器清零完成依赖",
            "status": "PARTIAL_IMPLEMENTATION",
            "spec_requirement": "选中预测器实际清零后 resetDone",
            "implementation": "当前仅 uBTB 实际清零；其余有状态预测器 resetDone 恒真",
            "evidence": "src/main/scala/xiangshan/frontend/bpu/*",
        },
    ]
    scope = {
        "schema": "frontend-delta-verification-scope/v1",
        "created_at": utc_now(),
        "scope_id": SPEC01_SCOPE_ID,
        "title": "BPU 上下文刷新 SPEC 01 专项验证",
        "description": "静态范围由 SPEC 01 和同版本源码差分定义；动态证据只来自 modified Frontend DUT。",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "spec": {
            "path": str(spec_path.resolve()),
            "sha256": file_sha256(spec_path),
            "repository_commit": spec_commit,
            "primary_sections": ["§2", "§3", "§4", "§5"],
        },
        "feature_source_baseline": {
            "mode": "STATIC_ONLY",
            "ref": resolved_baseline,
            "root": str(source_root.resolve()),
        },
        "modified_source": {"ref": resolved_modified, "root": str(source_root.resolve())},
        "frozen_rtl_reference": {
            "baseline_root": identity["baseline"]["rtl_root"],
            "modified_root": identity["modified"]["rtl_root"],
            "baseline_dynamic_run": False,
        },
        "scope_boundary": {
            "primary": "SPEC 01 顶层配置、CSR、触发通路和刷新握手",
            "excluded_from_primary_denominator": "SPEC 02-12 子预测器内部状态清零实现",
            "dependency_audit": "子预测器 resetDone 和实际清零能力作为依赖状态单列",
        },
        "selection_method": "FEATURE_SIGNAL_LINES_WITHIN_APPROVED_FROZEN_RTL_DELTA",
        "mapping_status": "PRELIMINARY_NO_SAME_BASELINE_RTL",
        "mapping_note": (
            "当前冻结 RTL baseline 对应较早源码；本报告用 ff4720da4..d31e01221 源码差分和 flush 信号"
            "裁剪批准的 RTL 差分。正式精确 RTL 分母仍需生成 ff4720da4 的同配置静态 RTL。"
        ),
        "source_changes": source_changes,
        "source_deltas": source_deltas,
        "rtl_line_ranges": rtl_ranges,
        "selected_delta_point_ids": selected_ids,
        "features": [dict(item) for item in FEATURES],
        "invariants": [dict(item) for item in INVARIANTS],
        "implementation_audit": audit,
        "feature_review": {
            "status": "APPROVED",
            "basis": "user explicitly selected SPEC/01-BPU刷新方案概览.md as primary verification scope",
            "approved_feature_ids": [item["fc_id"] for item in FEATURES],
        },
    }
    write_json(output_path, scope)

    assignments: dict[str, list[str]] = defaultdict(list)
    for point_id in selected_ids:
        assignments[_point_feature(by_id[point_id])].append(point_id)
    feature_groups = [
        {
            "fg_id": "FG-BPU-FLUSH-SPEC01",
            "title": "BPU 上下文刷新 SPEC 01",
            "features": [
                {
                    "fc_id": item["fc_id"],
                    "title": item["title"],
                    "intent_status": "INFERRED",
                    "critical": True,
                    "observability": (
                        "STATIC_ONLY"
                        if item["fc_id"] in {"FC-BPU-FLUSH-01", "FC-BPU-FLUSH-02"}
                        else "PARTIALLY_OBSERVABLE"
                    ),
                    "delta_point_ids": sorted(assignments.get(item["fc_id"], [])),
                    "occurrence": item["occurrence"],
                    "semantic_checkers": [
                        {
                            "checker_id": item["fc_id"].replace("FC-", "CK-") + "-I",
                            "layer": "INTERNAL_PROTOCOL",
                            "attempt_condition": str(item["occurrence"]["event"]),
                            "pass_condition": item["checker"],
                            "required_signals": list(item["occurrence"].get("signals", [])),
                        }
                    ],
                    "spec_section": item["section"],
                }
                for item in FEATURES
            ],
        }
    ]
    delta_spec = {
        "schema": "frontend-delta-spec/v1",
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "scope_id": SPEC01_SCOPE_ID,
        "feature_groups": feature_groups,
        "invariants": [dict(item) for item in INVARIANTS],
        "unresolved_delta_point_ids": [],
    }
    write_json(spec_output_path, delta_spec)
    return scope
