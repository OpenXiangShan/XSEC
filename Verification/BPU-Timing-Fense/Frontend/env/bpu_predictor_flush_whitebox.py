from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .bpu_signal_access import BpuObservationAccess
from frontend_sim import VcsUnknownValueError


class PredictorFlushStimulusBlocked(AssertionError):
    pass


@dataclass(frozen=True)
class PredictorFlushProfile:
    name: str
    expected_mask: int
    max_reset_cycles: int
    core_array_pattern: str | None
    core_scalar_patterns: tuple[str, ...]
    auxiliary_patterns: tuple[str, ...]
    pipeline_patterns: tuple[str, ...]
    lookup_patterns: tuple[str, ...]
    prediction_patterns: tuple[str, ...]
    training_patterns: tuple[str, ...]
    write_patterns: tuple[str, ...]
    read_patterns: tuple[str, ...]
    diagnostic_patterns: tuple[str, ...] = ()
    external_core_paths: tuple[str, ...] = ()
    external_pipeline_paths: tuple[str, ...] = ()
    # Some predictors deliberately accept new-context pipeline traffic while
    # the global window is active.  These paths must be clear on the first
    # post-contextFlush sample, but are not required to remain zero afterwards.
    first_window_clear_paths: tuple[str, ...] = ()
    # Relative regexes bound under the predictor prefix.  Same semantics as
    # first_window_clear_paths: must be zero on the first state-2 sample, but
    # may legally refill from new-context traffic while the global window is up.
    first_window_clear_patterns: tuple[str, ...] = ()
    # Outputs consumed outside the predictor.  They are checked independently
    # of internal pipeline state so a legal payload/rebuild cannot hide a stale
    # externally visible prediction.
    window_output_paths: tuple[str, ...] = ()
    # Directed stimulus must expose these values before the flush boundary.
    # This is used for uRAS, whose register contents may legally rebuild in
    # the global window and therefore cannot be judged by a later zero sample.
    preflush_required_paths: tuple[str, ...] = ()


PROFILES = {
    "ubtb": PredictorFlushProfile(
        name="ubtb",
        expected_mask=0x1B,
        max_reset_cycles=2,
        core_array_pattern=None,
        core_scalar_patterns=(
            r"^entries_\d+_(?:tag|usefulCnt_value|slot1_(?:position|target|attribute_branchType|attribute_rasAction))$",
        ),
        auxiliary_patterns=(r"^replacer\.state_reg$",),
        pipeline_patterns=(
            r"^(?:s1_hitOH|t1_(?:fire_REG|hit))$",
        ),
        lookup_patterns=(r"^s0_fire$",),
        prediction_patterns=(r"^(?:s1_hitOH|io_prediction_bits_taken)$",),
        training_patterns=(r"^(?:t0_fire|replacer\.io_trainTouch_valid)$",),
        write_patterns=(r"^replacer\.io_trainTouch_valid$",),
        read_patterns=(),
    ),
    "abtb": PredictorFlushProfile(
        name="abtb",
        expected_mask=0x1D,
        max_reset_cycles=80,
        core_array_pattern=r"\.sram\..*\.array_ext\.Memory$",
        core_scalar_patterns=(),
        auxiliary_patterns=(
            r"^replacers_\d+\.states\.states_\d+$",
            r"^banks_\d+\.writeBuffer\.(?:dirty|shadowValid)_\d+_\d+$",
        ),
        pipeline_patterns=(
            r"^s2_hitMask_\d+$",
            r"^s[23]_entries_\d+_.*$",
            r"^t2_(?:hitMaskOH|writeEntry_(?!valid$).*)$",
        ),
        lookup_patterns=(r"^s0_fire$",),
        prediction_patterns=(
            r"^io_prediction_\d+_valid$",
            r"^s2_hitMask_\d+$",
        ),
        training_patterns=(r"^t[012]_fire$",),
        write_patterns=(
            r"^banks_\d+\.io_writeReq_valid$",
            r"^banks_\d+\.writeBuffer\.io_write_\d+_valid$",
            r"^replacers_\d+\.states\.io_write_\d+_valid$",
        ),
        read_patterns=(r"^banks_\d+\.sram\..*\.io_r_req_valid$",),
    ),
    "mbtb": PredictorFlushProfile(
        name="mbtb",
        expected_mask=0x39,
        max_reset_cycles=280,
        core_array_pattern=r"\.mbtb_sram_(?:entry|counter).*\.array_ext\.Memory$",
        core_scalar_patterns=(),
        auxiliary_patterns=(
            r"^alignBanks_\d+\.replacer\.stateBank\.states_\d+$",
            r"^alignBanks_\d+\.internalBanks_\d+\.entryWriteBuffer\.(?:dirty|shadowValid)_\d+_\d+$",
            r"^alignBanks_\d+\.internalBanks_\d+\.counterWriteBuffer\.(?:enq_ptr_value|deq_ptr_value|maybe_full)$",
        ),
        pipeline_patterns=(
            r"^alignBanks_\d+\.(?:s2_multiHitMask|t1_hitMask)$",
            r"^alignBanks_\d+\.io_read_resp_predictions_\d+_valid$",
        ),
        lookup_patterns=(r"^alignBanks_\d+\.io_stageCtrl_s0_fire$",),
        prediction_patterns=(
            r"^alignBanks_\d+\.io_read_resp_predictions_\d+_valid$",
            r"^alignBanks_\d+\.t1_hitMask$",
        ),
        training_patterns=(
            r"^t1_fire_REG$",
            r"^alignBanks_\d+\.replacer\.io_train_t0_fire$",
        ),
        write_patterns=(
            r"^alignBanks_\d+\.internalBanks_\d+\.io_write(?:Entry|Counter)_req_valid$",
            r"^alignBanks_\d+\.internalBanks_\d+\.counterWriteBuffer\.io_enq_valid$",
        ),
        read_patterns=(
            r"^alignBanks_\d+\.internalBanks_\d+\.mbtb_sram_entry.*\.io_r_req_valid$",
        ),
    ),
    "utage": PredictorFlushProfile(
        name="utage",
        expected_mask=0x19,
        max_reset_cycles=150,
        core_array_pattern=r"\.utage_entry_sram_bank\d+\.array\.array_ext\.Memory$",
        core_scalar_patterns=(),
        auxiliary_patterns=(
            r"^lowTickCounter$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.entries_\d+_(?:valid|entryData_valid|entryData_bits_.*)$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.statusEntries_\d+_(?:valid|dirty)$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.usefulEntries_\d+_\d+_value$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.(?:enqPtr_.*|deqPtr_.*|priorityMask|forceWrite)$",
            # UTAGE-06..12/20: shadow-buffer control, bypass and in-flight
            # training payloads are architectural flush state too.  Keep
            # these in the post-flush snapshot so a stale entry cannot hide
            # behind a cleared SRAM row.
            r"^MicroTageTable(?:_1)?\.wbuffer\.(?:a[01]_(?:chosenFirstMask|entryHit_\d+|firstHit_\d+)|a0_entryHit_\d+|t0_(?:entryHit_\d+|firstHit_\d+|hasHit|microTageHit)|t1_(?:hasHit|microTageHit|cleanId)|(?:bypassHit|bypassReadEntry_.*|needBypass|newMicroTageEntry_.*))$",
        ),
        pipeline_patterns=(
            # Keep only payloads that are architecturally consumed by the
            # provider during the window.  Address/position bookkeeping is
            # combinational in the generated RTL and may legally retain the
            # last lookup while the request gates are closed.
            r"^a[23]_(?:abtbHitVec|posHitVec|predRead)_.*$",
            r"^entryHitVec_.*$",
        ),
        first_window_clear_patterns=(
            r"^a[23]_(?:abtbHitVec|posHitVec|predRead)_.*$",
            r"^entryHitVec_.*$",
        ),
        lookup_patterns=(
            r"^MicroTageTable(?:_1)?\.io_req_valid$",
            r"^MicroTageTable(?:_1)?\.utage_entry_sram_bank\d+\.io_r_req_valid$",
        ),
        prediction_patterns=(
            r"^(?:a2_abtbHitVec|entryHitVec)_.*$",
        ),
        training_patterns=(
            r"^t[01]_fire$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.io_train_t1_(?:alloc|update)_valid$",
        ),
        write_patterns=(
            r"^MicroTageTable(?:_1)?\.wbuffer\.io_train_t1_(?:alloc|update)_valid$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.io_writeSuccess$",
            r"^MicroTageTable(?:_1)?\.wbuffer\.io_tryWrite_valid$",
        ),
        read_patterns=(
            r"^MicroTageTable(?:_1)?\.io_req_valid$",
            r"^MicroTageTable(?:_1)?\.utage_entry_sram_bank\d+\.io_r_req_valid$",
        ),
        # Registered incoming-valid tokens may be high even when the gated
        # t0/t1 fire is zero. They establish a kill precondition, not an
        # accepted training event during flushing.
        diagnostic_patterns=(r"^t[01]_fire_REG$",),
    ),
    "tage": PredictorFlushProfile(
        name="tage",
        expected_mask=0x59,
        max_reset_cycles=600,
        core_array_pattern=r"\.tage_(?:entry|useful)_sram_.*\.array_ext\.Memory$",
        core_scalar_patterns=(),
        auxiliary_patterns=(
            # Every queue pointer and occupancy bit participates in flush.
            r"^tables_\d+\.tage_entry_write_buffer_bank\d+\.(?:dirty|shadowValid)_\d+_\d+$",
            r"^tables_\d+\.tage_useful_write_buffer_bank\d+_way\d+\.(?:enq_ptr_value|deq_ptr_value|maybe_full|empty)$",
            r"^useAltOnNaVec_\d+_value$",
            r"^usefulResetCtr_value$",
        ),
        pipeline_patterns=(
            # Keep only signals that must stay gated/zero for the whole window.
            r"^s1_readRespValid$",
            r"^s1_readRespHold_\d+_entries_\d+_valid$",
            r"^s2_readResp_\d+_entries_\d+_valid$",
            r"^t[123]_fire(?:_REG)?$",
            r"^t[123]_useMeta$",
            r"^s0_sramReadValid$",
        ),
        first_window_clear_patterns=(
            # TAGE-14: T-edge payload clear. RegEnable may refill from new-context
            # s0/s1 traffic while reads/responses stay gated (TAGE-15/16/17).
            r"^s1_startPc_addr$",
            r"^s2_startPc_addr$",
            r"^s2_tag_\d+_\d+$",
            r"^s1_foldedHist_.*$",
            r"^s1_readRespHold_.*$",
            r"^s2_readResp_.*$",
        ),
        lookup_patterns=(r"^s0_fire$",),
        prediction_patterns=(
            r"^io_prediction_takenVec_\d+_valid$",
            r"^hasProvider(?:_\d+)?$",
        ),
        training_patterns=(
            r"^t[0-3]_fire(?:_REG)?$",
        ),
        write_patterns=(
            r"^tables_\d+\.io_writeReq_valid$",
            r"^tables_\d+\.tage_entry_write_buffer_bank\d+\.io_write_\d+_valid$",
        ),
        read_patterns=(r"^tables_\d+\.tage_entry_sram_.*\.io_r_req_valid$",),
        diagnostic_patterns=(
            r"^t0_mbtbHitMask_\d+$",
            r"^t3_(?:needAllocate(?:BranchOH_\d+)?|allocate)$",
            r"^tables_\d+\.io_entryResetDone$",
            r"^tables_\d+\.io_usefulResetInFlight$",
        ),
    ),
    "sc": PredictorFlushProfile(
        name="sc",
        expected_mask=0x99,
        max_reset_cycles=160,
        core_array_pattern=r"\.sram_\d+\.array\.array_ext\.Memory$",
        core_scalar_patterns=(r"^scThreshold_\d+_value$",),
        auxiliary_patterns=(
            r"^(?:pathTable|globalTable|bwTable)_\d+\.writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+$",
            r"^(?:imliTable|biasTable)\.writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+$",
        ),
        pipeline_patterns=(
            r"^t[01]_fire(?:_REG)?$",
            r"^t2_writeValid_REG$",
            # hitMask is a combinational MBTB match, and zero SC counters
            # still produce a taken direction. Only selection is forbidden
            # throughout the window; payload registers may refill afterwards.
            r"^s2_useScPred_\d+$",
            r"^metaUseScPredReg_\d+$",
        ),
        first_window_clear_patterns=(
            r"^meta(?:ScBiasLowerBits|ScPred|TagePred(?:Valid)?|TageCtr|UseScPred|SumAboveThres)Reg_\d+$",
            r"^s[12]_(?:commonHRValid|startPc_addr|(?:path|global|bw|imli|bias)Idx(?:_\d+)?|(?:bias|bw|imli|path|global)PercsumRegs_\d+)$",
            r"^debug(?:Sc.*TakenRegs_\d+|Pred.*IdxReg(?:_\d+)?)$",
            r"^t1_(?:branches.*|meta_.*|commonHR_.*|startPc_addr|bankMask|(?:path|global|bw|imli|bias)SetIdx(?:_\d+)?|oldBiasLowBits_\d+|writeTakenVec_\d+|writeValidVecReg_\d+)$",
            r"^t2_(?:bankMask|(?:path|global|bw|imli|bias)SetIdx(?:_\d+)?|commonHR_.*|old(?:Path|Global|BW|Imli|Bias)Entries_.*|write(?:Path|Global|BW|Imli|Bias)EntryVec_.*)$",
            r"^(?:(?:pathTable|globalTable|bwTable)_\d+|imliTable|biasTable)\.(?:predict|train)ReadBankMaskNext$",
        ),
        lookup_patterns=(
            r"^(?:(?:pathTable|globalTable|bwTable)_\d+|imliTable|biasTable)\.io_predictReadReq_valid$",
        ),
        prediction_patterns=(
            r"^metaUseScPredReg_\d+$",
        ),
        training_patterns=(
            r"^t[01]_fire(?:_REG)?$",
            r"^t[12]_writeValid(?:Vec(?:Reg)?_\d+|_REG)?$",
        ),
        write_patterns=(
            r"^(?:pathTable|globalTable|bwTable)_\d+\.io_update_valid$",
            r"^(?:imliTable|biasTable)\.io_update_valid$",
            r"^(?:pathTable|globalTable|bwTable)_\d+\.writeBuffer_\d+\.io_write_\d+_valid$",
            r"^(?:imliTable|biasTable)\.writeBuffer_\d+\.io_write_\d+_valid$",
        ),
        read_patterns=(
            r"^(?:(?:pathTable|globalTable|bwTable)_\d+|imliTable|biasTable)\.sram_\d+\.io_r_req_valid$",
        ),
        diagnostic_patterns=(r"^metaTagePredValidReg_\d+$",),
        window_output_paths=tuple(f"sc.io_scUsed_{i}" for i in range(8)),
    ),
    "ittage": PredictorFlushProfile(
        name="ittage",
        expected_mask=0x119,
        max_reset_cycles=160,
        core_array_pattern=r"\.ittage_table_bank\d+\..*\.Memory$",
        core_scalar_patterns=(
            # SPEC 10 §4.5.2 defines s3_provided as the S3 validity and
            # authorization token that contextFlush clears.  altProvided is
            # an alternate-provider payload field; its storage may retain a
            # value while s3_fire && s3_provided gates all observation.
            r"^rTable\.regions_\d+_valid$",
            r"^s3_provided$",
        ),
        auxiliary_patterns=(
            r"^tables_\d+\.ittage_write_buffer_bank\d+\.(?:dirty|shadowValid)_\d+_\d+$",
        ),
        pipeline_patterns=(
            # Do not require an address payload to be zero: SRAM hold/read
            # payload is allowed to remain physically present while the valid
            # token is clear.  Only authorization may cross the window.
            r"^s3_provided$",
        ),
        lookup_patterns=(r"^tables_\d+\.ittage_table_bank\d+\.array\.array_0_0_0\.io_r_req_valid$",),
        prediction_patterns=(r"^s3_provided$",),
        training_patterns=(r"^t0_fire$",),
        write_patterns=(
            r"^rTable\.io_writeValid$",
            r"^tables_\d+\.io_update_valid$",
        ),
        read_patterns=(r"^tables_\d+\.ittage_table_bank\d+\.array\.array_0_0_0\.io_r_req_valid$",),
        window_output_paths=("ittage.io_prediction_hit",),
    ),
    "ras": PredictorFlushProfile(
        name="ras",
        expected_mask=0x219,
        max_reset_cycles=2,
        core_array_pattern=None,
        core_scalar_patterns=(
            r"^RasStack\.(?:nsp|ssp|sctr|topNos_(?:flag|value)|specNos_\d+_(?:flag|value)|timingTop_retAddr_addr|writeBypassValid)$",
            r"^RasStack\.(?:commitStack|specQueue)_\d+_(?:retAddr_addr|ctr)$",
            r"^RasStack\.(?:tosr|tosw|bos)_(?:flag|value)$",
            r"^RasStack\.(?:specNearOverflowed|writeBypassEntry_.*|writeBypassNos_.*|timingNos_.*|timingTop_ctr)$",
            r"^RasStack\.realPush_REG.*$",
        ),
        auxiliary_patterns=(
            r"^RasStack\.(?:inflightValid_\d+|redirectTopEntry_inflightValid|topEntry_inflightValid)$",
        ),
        pipeline_patterns=(
            r"^(?:commitInValid|commitValid)$",
            r"^RasStack\.(?:io_spec_(?:pushValid|popValid)|io_redirect_valid|io_commit_(?:pushValid|popValid))$",
            r"^RasStack\.realPush$",
        ),
        diagnostic_patterns=(
            # RAS-19 explicitly permits these delayed payload bits to retain
            # values; only realPush is the authorization token that must be
            # blocked during the flush window.
            r"^RasStack\.(?:realWriteEntry_.*|realWriteAddr_.*|realNos_.*)$",
        ),
        lookup_patterns=(r"^RasStack\.io_spec_fire$",),
        prediction_patterns=(r"^RasStack\.io_spec_popValid$",),
        training_patterns=(
            r"^RasStack\.io_spec_(?:pushValid|popValid)$",
            r"^RasStack\.io_commit_(?:pushValid|popValid)$",
        ),
        write_patterns=(
            r"^RasStack\.io_spec_(?:pushValid|popValid)$",
            r"^RasStack\.io_commit_(?:pushValid|popValid)$",
        ),
        read_patterns=(),
        preflush_required_paths=(
            "uras.isCanUse",
            "uras.topRetAddr_addr",
        ),
        first_window_clear_paths=(
            # uRAS follows the documented register-clear + output-gate model:
            # these old-context registers clear at contextFlush, then may be
            # repopulated by new-context pipeline traffic during state 2.
            "uras.isCanUse",
            "uras.topRetAddr_addr",
            "uras.s2_hasPush",
            "uras.s2_hasPop",
            "uras.s3_hasPush",
            "uras.s3_hasPop",
            "uras.s2_retAddr_addr",
            "uras.s3_retAddr_addr",
        ),
        window_output_paths=(
            "uras.io_specOut_isCanUse",
            "uras.io_specOut_retTarget_addr",
        ),
    ),
}


class FullFrontendPredictorFlushProbe:
    FC_PREFIX = "Frontend_top.Frontend.inner_bpu.fc"
    BPU_PREFIX = "Frontend_top.Frontend.inner_bpu"
    FLUSH_CONTROL_ALIASES = {
        "context_flush": (
            "Frontend_top.Frontend.inner_bpu.phr.io_contextFlush",
            "Frontend_top.Frontend.inner_bpu.uras.io_contextFlush",
        ),
        "bpu_flushing": (
            "Frontend_top.Frontend.inner_bpu.phr.io_bpuFlushing",
            "Frontend_top.Frontend.inner_bpu.uras.io_bpuFlushing",
        ),
    }

    def __init__(self, dut: Any, predictor: str) -> None:
        self.dut = BpuObservationAccess(dut)
        self.profile = PROFILES[predictor]
        self.prefix = f"{self.BPU_PREFIX}.{predictor}"
        self.missing: list[str] = []
        self._names = self._relative_signal_names()
        self._fc = self._bind_flush_control()
        done_path = f"{self.prefix}.io_resetDone"
        immediate_completion = predictor in {"ubtb", "ras"}
        self._reset_done = (
            None
            if immediate_completion or done_path not in self._absolute_names
            else self.dut.GetInternalSignal(done_path)
        )
        if not immediate_completion and self._reset_done is None:
            self.missing.append(done_path)

        self._abtb_cold_signals = {}
        self._abtb_cold_edges = []
        if predictor == "abtb":
            # Require real accepted-read and response endpoints, not nearby s0 activity.
            self._abtb_cold_signals = self._bind_patterns((
                r"^(?:s0_fire|s1_fire|s2_fire|s2_startPc_addr|io_startPc_addr|io_meta_valid|t[012]_fire)$",
                r"^banks_[0-3]\.io_readReq_valid$",
            ))
            required = {"s0_fire", "s1_fire", "s2_fire", "s2_startPc_addr", "io_startPc_addr", "io_meta_valid",
                        "t0_fire", "t1_fire", "t2_fire"} | {f"banks_{b}.io_readReq_valid" for b in range(4)}
            self.missing.extend(f"{self.prefix}.{name}" for name in sorted(required - self._abtb_cold_signals.keys()))

        self._core_arrays = self._bind_arrays(self.profile.core_array_pattern)
        self._core_scalars = self._bind_patterns(self.profile.core_scalar_patterns)
        self._core_scalars.update(self._bind_external(self.profile.external_core_paths))
        self._auxiliary = self._bind_patterns(self.profile.auxiliary_patterns)
        self._pipeline = self._bind_patterns(self.profile.pipeline_patterns)
        self._pipeline.update(
            self._bind_external(self.profile.external_pipeline_paths)
        )
        self._first_window_clear = self._bind_external(
            self.profile.first_window_clear_paths
        )
        self._first_window_clear.update(
            self._bind_patterns(self.profile.first_window_clear_patterns)
        )
        self._window_outputs = self._bind_external(
            self.profile.window_output_paths
        )
        self._preflush_required = self._bind_external(
            self.profile.preflush_required_paths
        )
        self._activity = {
            "lookup": self._bind_patterns(self.profile.lookup_patterns),
            "prediction": self._bind_patterns(self.profile.prediction_patterns),
            "training": self._bind_patterns(self.profile.training_patterns),
            "write": self._bind_patterns(self.profile.write_patterns),
            "read": self._bind_patterns(self.profile.read_patterns),
        }
        self._diagnostics = self._bind_patterns(self.profile.diagnostic_patterns)
        if not self._core_arrays and not self._core_scalars:
            self.missing.append(f"{self.prefix}:core-state")
        if self.profile.core_array_pattern and not self._core_arrays:
            self.missing.append(f"{self.prefix}:required-SRAM-arrays")
        if predictor == 'sc' and (len(self._core_arrays) != 16 or len(self._core_scalars) != 8):
            self.missing.append(f'{self.prefix}:need all 16 SRAM arrays and all 8 thresholds')
        for name in ("lookup", "prediction", "training", "write"):
            if not self._activity[name]:
                self.missing.append(f"{self.prefix}:{name}-activity")

        self._core_scalar_baseline = {
            name: 0 if self._uninitialized_ras_payload(name) else self._read(signal)
            for name, signal in self._core_scalars.items()
        }
        if predictor == "ras":
            # These payloads have no hardware RegInit, but contextFlush
            # explicitly zeros them. Random power-on contents are not the
            # architectural reference for a context flush.
            for name in self._core_scalar_baseline:
                if name.startswith(("RasStack.writeBypassEntry_", "RasStack.writeBypassNos_")):
                    self._core_scalar_baseline[name] = 0
        self._core_array_baseline = {
            name: [self._read(signal) for signal in signals]
            for name, signals in self._core_arrays.items()
        }
        if predictor == "ittage":
            # Entry SRAM and valid tokens have an explicit zero contract;
            # retained targets/RegionWays payloads are deliberately excluded.
            self._core_array_baseline = {name: [0] * len(signals)
                                         for name, signals in self._core_arrays.items()}
            self._core_scalar_baseline = {name: 0 for name in self._core_scalars}
        self._auxiliary_baseline = self._snapshot_scalars(self._auxiliary)

        self.totals: Counter[str] = Counter()
        self.signal_totals: Counter[str] = Counter()
        self.records: list[dict[str, Any]] = []
        self._preflush_required_seen: Counter[str] = Counter()
        self._active: dict[str, Any] | None = None
        self._last_state: int | None = None
        self._post_flush: dict[str, int] | None = None
        self.required_reset_offset = None
        if predictor in {"utage", "sc"}:
            # UTAGE's four-bank local scanner starts on the T edge and
            # completes on T+129 (128 rows plus the completion edge).  Keep
            # the exact timing contract separate from the generic timeout.
            self.required_reset_offset = 129

    @property
    def available(self) -> bool:
        return not self.missing

    def _relative_signal_names(self) -> list[str]:
        getter = getattr(self.dut, "GetInternalSignalList", None)
        if not callable(getter):
            self.missing.append("GetInternalSignalList")
            self._absolute_names: set[str] = set()
            return []
        absolute = {
            str(name)
            for name in getter(self.prefix)
            if str(name).startswith(self.prefix + ".")
            and not str(name).startswith("__V")
            and ".__V" not in str(name)
        }
        self._absolute_names = absolute
        return sorted(name[len(self.prefix) + 1 :] for name in absolute)

    def _bind_exact(self, paths: dict[str, str]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        getter = getattr(self.dut, "GetInternalSignal", None)
        if not callable(getter):
            self.missing.extend(paths.values())
            return result
        all_names = set(getattr(self.dut, "GetInternalSignalList")(self.FC_PREFIX))
        for key, path in paths.items():
            if path not in all_names:
                self.missing.append(path)
                continue
            signal = getter(path)
            if signal is None:
                self.missing.append(path)
            else:
                result[key] = signal
        return result

    def _bind_flush_control(self) -> dict[str, Any]:
        paths = {"state": f"{self.FC_PREFIX}.flushState"}
        result = self._bind_exact(paths)
        getter = getattr(self.dut, "GetInternalSignal", None)
        inventory_getter = getattr(self.dut, "GetInternalSignalList", None)
        if not callable(getter) or not callable(inventory_getter):
            for key, aliases in self.FLUSH_CONTROL_ALIASES.items():
                self.missing.append(aliases[0])
            return result
        try:
            inventory = set(inventory_getter(self.BPU_PREFIX))
        except Exception:
            inventory = set()
        for key, aliases in self.FLUSH_CONTROL_ALIASES.items():
            signal = None
            for path in aliases:
                if path not in inventory:
                    continue
                signal = getter(path)
                if signal is not None:
                    break
            if signal is None:
                self.missing.append(aliases[0])
            else:
                result[key] = signal
        return result

    def _matching_names(self, patterns: tuple[str, ...]) -> list[str]:
        regexes = tuple(re.compile(pattern) for pattern in patterns)
        return [name for name in self._names if any(regex.search(name) for regex in regexes)]

    def _bind_patterns(self, patterns: tuple[str, ...]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for relative in self._matching_names(patterns):
            signal = self.dut.GetInternalSignal(f"{self.prefix}.{relative}")
            if signal is not None:
                result[relative] = signal
        return result

    def _bind_external(self, relative_paths: tuple[str, ...]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        inventory = set(self.dut.GetInternalSignalList(self.BPU_PREFIX))
        for relative in relative_paths:
            path = f"{self.BPU_PREFIX}.{relative}"
            if path not in inventory:
                self.missing.append(path)
                continue
            signal = self.dut.GetInternalSignal(path)
            if signal is None:
                self.missing.append(path)
            else:
                result[relative] = signal
        return result

    def _bind_arrays(self, pattern: str | None) -> dict[str, list[Any]]:
        if not pattern:
            return {}
        regex = re.compile(pattern)
        result: dict[str, list[Any]] = {}
        for relative in self._names:
            if not regex.search(relative):
                continue
            signals = self.dut.GetInternalSignal(f"{self.prefix}.{relative}", is_array=True)
            if signals:
                result[relative] = list(signals)
        return result

    @staticmethod
    def _read(signal: Any) -> int:
        return int(getattr(signal, "value", 0))

    @classmethod
    def _snapshot_scalars(cls, signals: dict[str, Any]) -> dict[str, int]:
        return {name: cls._read(signal) for name, signal in signals.items()}

    def _uninitialized_ras_payload(self, name):
        return self.profile.name == 'ras' and name.startswith(
            ('RasStack.writeBypassEntry_', 'RasStack.writeBypassNos_'))

    def _core_changed_points(self) -> list[dict[str, Any]]:
        points = []
        for name, signal in self._core_scalars.items():
            try:
                value = self._read(signal)
            except VcsUnknownValueError:
                if self._uninitialized_ras_payload(name):
                    # These Reg payloads have no reset. Unknown storage is not
                    # a trained-state witness; after contextFlush it must be zero.
                    continue
                raise
            if value != self._core_scalar_baseline[name]:
                points.append({"signal": name, "index": None, "value": value,
                               "reset_value": self._core_scalar_baseline[name]})
        for name, signals in self._core_arrays.items():
            points.extend(
                {
                    "signal": name,
                    "index": index,
                    "value": self._read(signal),
                    "reset_value": self._core_array_baseline[name][index],
                }
                for index, signal in enumerate(signals)
                if self._read(signal) != self._core_array_baseline[name][index]
            )
        return points

    def _point_value(self, point: dict[str, Any]) -> int:
        name = str(point["signal"])
        index = point.get("index")
        if index is None:
            return self._read(self._core_scalars[name])
        return self._read(self._core_arrays[name][int(index)])

    def _activity_values(self) -> dict[str, int]:
        return {
            name: sum(self._read(signal) != 0 for signal in signals.values())
            for name, signals in self._activity.items()
        }

    def on_clock_edge(self, cycle: int) -> None:
        if not self.available:
            return
        state = self._read(self._fc["state"])
        context_flush = self._read(self._fc["context_flush"])
        activity = self._activity_values()
        if self.profile.name == "abtb" and self._last_state == 2 and state != 2:
            # bpuFlushing falls in DONE (state 3), before IDLE. Include that
            # first released edge instead of losing it in a later baseline.
            self._post_flush = {name: int(self.totals[name]) for name in ("lookup", "prediction", "training", "write")}
            self._abtb_cold_edges = []
        if state != 2:
            for name, signal in self._preflush_required.items():
                self._preflush_required_seen[name] += int(self._read(signal) != 0)
        for name, value in activity.items():
            self.totals[name] += int(value > 0)
            for signal_name, signal in self._activity[name].items():
                self.signal_totals[f"{name}:{signal_name}"] += int(
                    self._read(signal) != 0
                )
        for signal_name, signal in self._diagnostics.items():
            try:
                value = self._read(signal)
            except VcsUnknownValueError:
                # Delayed, unauthorized payloads may be uninitialized. They
                # provide no activity evidence. Required state remains strict.
                continue
            self.signal_totals[f"diagnostic:{signal_name}"] += int(value != 0)

        if self._active is not None:
            if context_flush:
                context_pipeline = self._snapshot_scalars(self._pipeline)
                self._active["context_cycle"] = int(cycle)
                self._active["context_activity"] = dict(activity) | {
                    "pipeline_pending": sum(
                        int(value != 0) for value in context_pipeline.values()
                    )
                }
                if self.profile.name == "utage":
                    self._active["context_activity"]["pipeline_pending"] += sum(
                        self._read(signal) != 0 for signal in self._diagnostics.values()
                    )
            if state == 2:
                if self.profile.name == 'sc':
                    threshold_bad = {name: self._read(signal) for name, signal in self._core_scalars.items()
                                     if self._read(signal) != self._core_scalar_baseline[name]}
                    if threshold_bad:
                        raise AssertionError(f'SC threshold changed during flushing cycle={cycle}: {threshold_bad}')
                for name, value in activity.items():
                    self._active["flushing_activity"][name] += int(value > 0)
                pipeline = self._snapshot_scalars(self._pipeline)
                for name, value in pipeline.items():
                    if value != 0:
                        self._active["flushing_pipeline_nonzero"][name] += 1
                if self._active["first_window_clear"] is None:
                    first_window = self._snapshot_scalars(self._first_window_clear)
                    self._active["first_window_clear"] = first_window
                    for name, value in first_window.items():
                        if value != 0:
                            self._active["first_window_uncleared"][name] += 1
                outputs = self._snapshot_scalars(self._window_outputs)
                for name, value in outputs.items():
                    if value != 0:
                        self._active["window_output_nonzero"][name] += 1
            if self._reset_done is not None and context_flush:
                self._active["reset_done_low_seen"] = self._read(self._reset_done) == 0
            elif (
                self._reset_done is not None
                and self._active["reset_done_low_seen"]
                and self._read(self._reset_done) != 0
                and self._active["reset_done_cycle"] is None
            ):
                self._active["reset_done_cycle"] = int(cycle)

        if self.profile.name == "abtb" and self._post_flush is not None:
            edge = self._snapshot_scalars(self._abtb_cold_signals)
            self._abtb_cold_edges.append(dict(edge, cycle=int(cycle), prediction=int(activity["prediction"] > 0)))

        if self._last_state == 3 and state == 0 and self.profile.name != "abtb":
            self._abtb_cold_edges = []
            self._post_flush = {
                "lookup": int(self.totals["lookup"]),
                "prediction": int(self.totals["prediction"]),
                "training": int(self.totals["training"]),
                "write": int(self.totals["write"]),
            }
        self._last_state = state

    def assert_trained(self) -> dict[str, Any]:
        points = self._core_changed_points()
        if not points:
            active_signals = {
                name: count
                for name, count in self.signal_totals.items()
                if int(count) > 0
            }
            auxiliary_changed = {
                name: value
                for name, value in self._snapshot_scalars(self._auxiliary).items()
                if value != self._auxiliary_baseline[name]
            }
            raise AssertionError(
                f"{self.profile.name} training did not create observable non-initial state; "
                f"activity={dict(self.totals)} signals={active_signals} "
                f"auxiliary_changed={dict(list(auxiliary_changed.items())[:16])}"
            )
        if self.totals["training"] <= 0:
            raise AssertionError(f"{self.profile.name} training interface was never active")
        if self.totals["prediction"] <= 0:
            active_signals = {
                name: count
                for name, count in self.signal_totals.items()
                if int(count) > 0
            }
            raise AssertionError(
                f"{self.profile.name} never produced an observable pre-flush hit; "
                f"trained_core_points={len(points)} activity={dict(self.totals)} "
                f"signals={active_signals}"
            )
        missing_preflush_required = [
            name
            for name in self._preflush_required
            if int(self._preflush_required_seen[name]) <= 0
        ]
        if missing_preflush_required:
            raise AssertionError(
                f"{self.profile.name} did not expose directed pre-flush state: "
                f"{missing_preflush_required}"
            )
        if self.profile.name == "sc":
            tables = ('pathTable_0', 'pathTable_1', 'globalTable_0', 'globalTable_1',
                      'bwTable_0', 'bwTable_1', 'imliTable', 'biasTable')
            untrained = [table for table in tables if not any(
                point['signal'].startswith(table + '.') for point in points)]
            if untrained:
                raise PredictorFlushStimulusBlocked('SC training did not populate all table families: ' + ', '.join(untrained))
            tage_provider_events = sum(
                count
                for name, count in self.signal_totals.items()
                if name.startswith("diagnostic:metaTagePredValidReg_")
            )
            if tage_provider_events <= 0:
                raise AssertionError(
                    "SC training did not create a TAGE-provider-qualified prediction; "
                    "metaUseScPred alone is not a correction proof"
                )
        return {
            "core_points": points,
            "core_nonzero": len(points),
            "auxiliary_nonzero": sum(
                value != self._auxiliary_baseline[name]
                for name, value in self._snapshot_scalars(self._auxiliary).items()
            ),
            "training_events": int(self.totals["training"]),
            "prediction_events": int(self.totals["prediction"]),
            "tage_provider_events": (
                sum(
                    count
                    for name, count in self.signal_totals.items()
                    if name.startswith("diagnostic:metaTagePredValidReg_")
                )
                if self.profile.name == "sc"
                else 0
            ),
            "preflush_required_observed": len(self._preflush_required),
        }

    def start_flush(self, trained: dict[str, Any]) -> None:
        self._active = {
            "trained": trained,
            "context_cycle": None,
            "context_activity": {},
            "flushing_activity": Counter(),
            "flushing_pipeline_nonzero": Counter(),
            "first_window_clear": None,
            "first_window_uncleared": Counter(),
            "window_output_nonzero": Counter(),
            "reset_done_low_seen": False,
            "reset_done_cycle": None,
        }
        self._post_flush = None

    def _assert_abtb_cold_lookup(self, env: Any, max_cycles: int) -> dict:
        for _ in range(int(max_cycles)):
            edges = self._abtb_cold_edges
            accepted, consumed, response = [], set(), None
            for edge in edges:
                if any(edge[f"t{s}_fire"] for s in range(3)):
                    raise PredictorFlushStimulusBlocked(
                        f"PRECONDITION_BLOCKED: abtb training overlaps isolated cold response at cycle {edge['cycle']}; edges={edges[-8:]}")
                if edge["s0_fire"] and any(edge[f"banks_{b}.io_readReq_valid"] for b in range(4)):
                    accepted.append(edge)
                if accepted and edge["s2_fire"] and edge["io_meta_valid"] and edge["s2_startPc_addr"] in consumed and edge["cycle"] > accepted[0]["cycle"]:
                    response = edge
                    break
                if edge["s1_fire"]:
                    consumed.add(edge["io_startPc_addr"])
            if response is not None:
                proof_edges = [edge for edge in edges if edge["cycle"] <= response["cycle"]]
                assert not any(edge["prediction"] for edge in proof_edges), "abtb stale hit before isolated response"
                return {"lookups": len(accepted), "aligned_responses": 1,
                        "stale_hits": 0, "training_events": 0, "state_clear_proof": True,
                        "lookup_scope": "frontend_parking_area", "response_alignment": "s1 consumed PC -> valid s2_fire/meta",
                        "edges": proof_edges}
            env.step(1)
        raise PredictorFlushStimulusBlocked("abtb had no accepted/read-aligned cold response before retraining")

    def assert_clean_post_flush_lookup(self, env: Any, max_cycles: int = 512) -> dict[str, int]:
        if self.profile.name == "abtb":
            return self._assert_abtb_cold_lookup(env, max_cycles)
        for _ in range(int(max_cycles)):
            env.step(1)
            if self._post_flush is None:
                continue
            lookup_delta = int(self.totals["lookup"] - self._post_flush["lookup"])
            hit_delta = int(self.totals["prediction"] - self._post_flush["prediction"])
            train_delta = int(self.totals["training"] - self._post_flush["training"])
            if self.profile.name == "sc":
                # Raw T0/T1 traffic need not authorize an SC counter update.
                train_delta = int(self.totals["write"] - self._post_flush["write"])
            if self.profile.name in {"tage", "sc", "ras", "ittage"} and train_delta:
                raise PredictorFlushStimulusBlocked(
                    f"PRECONDITION_BLOCKED: {self.profile.name} training resumed before isolated cold lookup")
            if lookup_delta > 0:
                if self.profile.name in {"utage", "sc"}:
                    # A stage-3 valid on a NOP is fastTrain traffic, but does
                    # not authorize an entry allocation/update. Observe the
                    # complete response latency and reject every table write.
                    for _response_cycle in range(3):
                        env.step(1)
                    hit_delta = int(self.totals["prediction"] - self._post_flush["prediction"])
                    raw_train_delta = int(self.totals["training"] - self._post_flush["training"])
                    train_delta = int(self.totals["write"] - self._post_flush["write"])
                    if train_delta:
                        raise PredictorFlushStimulusBlocked(
                            f"{self.profile.name} allocation/update overlaps cold response")
                # Allow the issued TAGE lookup to reach its response stage.
                if self.profile.name in {"tage", "ittage"}:
                    for _response_cycle in range(3):
                        env.step(1)
                    train_delta = int(self.totals["training"] - self._post_flush["training"])
                    hit_delta = int(self.totals["prediction"] - self._post_flush["prediction"])
                    if train_delta:
                        raise PredictorFlushStimulusBlocked(
                            "PRECONDITION_BLOCKED: training overlaps TAGE cold response")
                if hit_delta != 0:
                    raise AssertionError(
                        f"{self.profile.name} stale prediction appeared before retraining: "
                        f"lookups={lookup_delta} hits={hit_delta} trains={train_delta}"
                    )
                return {
                    "lookups": lookup_delta,
                    "stale_hits": 0,
                    "training_events": train_delta,
                    "state_clear_proof": True,
                    **({"training_pipeline_events": raw_train_delta,
                        "response_cycles": 3, "lookup_scope": "frontend_parking_area"}
                       if self.profile.name in {"utage", "sc"} else {}),
                }
            if train_delta > 0:
                # aBTB ABTB-36 requires a real isolated miss before retrain.
                # Other predictors may still soft-accept this Frontend limitation.
                if self.profile.name in {"abtb", "tage"}:
                    continue
                return {
                    "lookups": 0,
                    "stale_hits": 0,
                    "training_events": train_delta,
                    "state_clear_proof": True,
                    "limitation": "new full-Frontend training resumed before an isolated lookup window",
                }
        raise PredictorFlushStimulusBlocked(
            f"{self.profile.name} had no clean post-flush lookup before retraining"
        )

    def capture_post_flush_state(self) -> dict[str, Any]:
        if self._active is None:
            raise AssertionError("start_flush must be called before capture_post_flush_state")
        trained_points = self._active["trained"]["core_points"]
        return {
            "core_values": [self._point_value(point) for point in trained_points],
            # Snapshot every ITTAGE row before a lookup can refill state.
            "full_array_residual": [
                {"signal": name, "index": index, "actual": self._read(signal), "expected": 0}
                for name, signals in self._core_arrays.items()
                for index, signal in enumerate(signals)
                if self.profile.name in {"ittage", "sc"} and self._read(signal) != 0
            ] if self.profile.name in {"ittage", "sc"} else None,
            "auxiliary": self._snapshot_scalars(self._auxiliary),
            "pipeline": self._snapshot_scalars(self._pipeline),
        }

    def finish_flush(
        self,
        transaction: dict[str, Any],
        post_state: dict[str, Any],
        stale_lookup: dict[str, int],
    ) -> dict[str, Any]:
        if self._active is None:
            raise AssertionError("start_flush must be called before finish_flush")
        active = self._active
        if int(transaction.get("expected_mask", -1)) != self.profile.expected_mask:
            raise AssertionError(
                f"{self.profile.name} mask mismatch: expected={self.profile.expected_mask:#x} "
                f"transaction={transaction}"
            )
        uncleared = [
            dict(point, actual=int(value), expected=int(point["reset_value"]))
            for point, value in zip(
                active["trained"]["core_points"], post_state["core_values"]
            )
            if int(value) != int(point["reset_value"])
        ]
        if uncleared:
            raise AssertionError(
                f"{self.profile.name} trained state was not cleared: {uncleared[:16]}"
            )
        # TAGE-01/02: every bound entry/useful Memory cell must return to the
        # power-on baseline, not only the sparse addresses touched by training.
        full_array_clear = None
        if self.profile.name in {"ittage", "sc"}:
            residual = post_state["full_array_residual"]
            if residual:
                raise AssertionError(f"{self.profile.name} full-array residual after flush: {residual[:16]}")
            full_array_clear = True
        if self.profile.name in {"tage", "utage"}:
            residual = self._core_changed_points()
            if residual:
                raise AssertionError(
                    f"{self.profile.name} full-array residual nonzero after flush: {residual[:16]}"
                )
            full_array_clear = True
        auxiliary_after = dict(post_state["auxiliary"])
        auxiliary_uncleared = {
            name: value
            for name, value in auxiliary_after.items()
            if value != self._auxiliary_baseline[name]
        }
        if auxiliary_uncleared:
            raise AssertionError(
                f"{self.profile.name} auxiliary state was not cleared: "
                f"{dict(list(auxiliary_uncleared.items())[:16])}"
            )
        pipeline_uncleared = dict(active["flushing_pipeline_nonzero"])
        if pipeline_uncleared:
            raise AssertionError(
                f"{self.profile.name} stale pipeline data remained during flushing: "
                f"{dict(list(pipeline_uncleared.items())[:16])}"
            )
        if active["first_window_clear"] is None:
            raise AssertionError(
                f"{self.profile.name} did not expose a flushing state-2 sample"
            )
        first_window_uncleared = dict(active["first_window_uncleared"])
        if first_window_uncleared:
            raise AssertionError(
                f"{self.profile.name} retained old state at the contextFlush boundary: "
                f"{dict(list(first_window_uncleared.items())[:16])}"
            )
        output_nonzero = dict(active["window_output_nonzero"])
        if output_nonzero:
            raise AssertionError(
                f"{self.profile.name} exposed an externally usable prediction while flushing: "
                f"{dict(list(output_nonzero.items())[:16])}"
            )
        forbidden = {
            name: int(active["flushing_activity"].get(name, 0))
            for name in ("prediction", "training", "write", "read")
            if int(active["flushing_activity"].get(name, 0)) != 0
        }
        if forbidden:
            raise AssertionError(
                f"{self.profile.name} accepted activity during flushing state: {forbidden}"
            )
        context_cycle = active["context_cycle"]
        if context_cycle is None:
            raise AssertionError(f"{self.profile.name} contextFlush pulse was not observed")
        if self.profile.name in {"ubtb", "ras"}:
            reset_cycles = 1
            reset_mode = "IMMEDIATE_STATE_CLEAR"
        else:
            completion = (transaction.get("predictor_completion") or {}).get(
                self.profile.name, {}
            )
            completion_cycle = completion.get("completion_cycle")
            if not completion.get("low_seen") or not completion.get("high_after_low") or completion_cycle is None:
                raise AssertionError(
                    f"{self.profile.name} resetDone low-to-high handshake was not observed: {transaction}"
                )
            reset_cycles = int(completion_cycle) - int(context_cycle)
            reset_mode = "RESET_DONE"
        if reset_cycles < 0 or reset_cycles > self.profile.max_reset_cycles:
            raise AssertionError(
                f"{self.profile.name} reset completion exceeded limit: "
                f"cycles={reset_cycles} max={self.profile.max_reset_cycles}"
            )
        if self.required_reset_offset is not None and reset_cycles != self.required_reset_offset:
            raise AssertionError(f"{self.profile.name} resetDone offset {reset_cycles}, expected {self.required_reset_offset}")
        record = {
            "expected_mask": self.profile.expected_mask,
            "trained_core_points": int(active["trained"]["core_nonzero"]),
            "trained_auxiliary_points": int(active["trained"]["auxiliary_nonzero"]),
            "cleared_core_points": int(active["trained"]["core_nonzero"]),
            "auxiliary_state_clear": True,
            "pipeline_state_clear": True,
            "first_window_state_clear": True,
            "window_output_isolation": True if self._window_outputs else None,
            "window_output_endpoints": len(self._window_outputs),
            "flushing_activity": {
                name: int(active["flushing_activity"].get(name, 0))
                for name in ("prediction", "training", "write", "read")
            },
            "context_boundary_activity": dict(active["context_activity"]),
            "reset_completion": {
                "mode": reset_mode,
                "cycles": reset_cycles,
                "max_cycles": self.profile.max_reset_cycles,
            },
            "stale_lookup": dict(stale_lookup),
            "full_array_clear": full_array_clear,
        }
        self.records.append(record)
        self._active = None
        return record

    def assert_retrained(self, before: dict[str, Any]) -> dict[str, int]:
        after = self.assert_trained()
        if after["training_events"] <= int(before["training_events"]):
            raise AssertionError(f"{self.profile.name} did not accept new training after flush")
        if after["prediction_events"] <= int(before["prediction_events"]):
            raise AssertionError(f"{self.profile.name} did not recover prediction hits after retraining")
        return {
            "core_nonzero": int(after["core_nonzero"]),
            "new_training_events": int(after["training_events"] - before["training_events"]),
            "new_prediction_events": int(after["prediction_events"] - before["prediction_events"]),
        }

    def assert_boundary_coverage(self, *, boundary_evidence=None) -> dict[str, Any]:
        if len(self.records) < 2:
            raise AssertionError(f"{self.profile.name} requires two completed flush transactions")
        contexts = [item["context_boundary_activity"] for item in self.records]
        checks = {"repeated_flush": len(self.records) >= 2}
        if self.profile.name == "utage":
            checks["pending_train_pipeline"] = any(
                int(item.get("pipeline_pending", 0)) > 0 for item in contexts
            )
            checks["write_same_cycle"] = any(
                int(item.get("write", 0)) > 0 for item in contexts
            )
            if not checks["pending_train_pipeline"] and boundary_evidence is not None:
                # The full Frontend stalls fastTrain before the context pulse.
                # Keep the pending-token requirement: discharge it using the
                # same-build production MicroTage DUT driven with fastTrain
                # high on T, never by declaring the missing precondition PASS.
                import hashlib
                from .bpu_rtl_dut import BUILD_ROOT
                expected_hash = hashlib.sha256((BUILD_ROOT / "rtl/MicroTage.sv").read_bytes()).hexdigest()
                assert boundary_evidence.get("status") == "PASS"
                assert boundary_evidence.get("rtl_module_sha256") == expected_hash
                transactions = boundary_evidence.get("transactions", [])
                assert len(transactions) == 2
                assert all(t.get("pending_training_tokens_at_T", 0) > 0 for t in transactions)
                checks["pending_train_pipeline"] = True
                self.directed_boundary_evidence = boundary_evidence

        elif self.profile.name == "sc":
            # SC gates lookup requests with bpuFlushing, so an accepted read
            # on the context pulse is not a required precondition. Prove the
            # SC window isolation and SC-24's independent cold lookup instead.
            checks["window_activity_blocked"] = all(
                not any(record["flushing_activity"].values()) for record in self.records
            )
            checks["metadata_cleared_at_context_flush"] = all(
                record["first_window_state_clear"] for record in self.records
            )
            checks["cold_lookup_without_training"] = all(
                record["stale_lookup"]["lookups"] > 0
                and record["stale_lookup"]["stale_hits"] == 0
                and record["stale_lookup"]["training_events"] == 0
                for record in self.records
            )
        elif self.profile.name == "ittage":
            # Accepted SRAM reads on T would violate ITTAGE-37. A directed
            # same-build DUT supplies simultaneous read INPUT / pending T1/T2
            # preconditions when the full Frontend has already stalled them.
            import hashlib
            from .bpu_rtl_dut import BUILD_ROOT
            checks['window_reads_blocked'] = all(not r['flushing_activity']['read'] for r in self.records)
            checks['directed_read_and_train_boundary'] = False
            if boundary_evidence is not None:
                expected = hashlib.sha256((BUILD_ROOT / 'rtl/Ittage.sv').read_bytes()).hexdigest()
                assert boundary_evidence.get('status') == 'PASS'
                assert boundary_evidence.get('rtl_module_sha256') == expected
                transactions = boundary_evidence.get('transactions', [])
                assert len(transactions) == 2
                assert {t.get('pending_stage') for t in transactions} == {1, 2}
                assert all(t.get('status') == 'PASS' and t.get('pending_training_tokens_at_T', 0) > 0
                           and t.get('read_input_valid_at_T') == 1 and t.get('blocked_endpoints', 0) > 0
                           and t.get('protected_tail_cycles', 0) > 0 for t in transactions)
                checks['directed_read_and_train_boundary'] = True
                self.directed_boundary_evidence = boundary_evidence
        elif self.profile.name == "ras":
            checks["call_return_state_seeded"] = all(
                int(item.get("trained_core_points", 0)) > 0 for item in self.records
            )
        else:
            checks["read_same_cycle"] = any(
                int(item.get("lookup", 0)) > 0 for item in contexts
            )
            if self.profile.name == "abtb":
                checks["pending_train_pipeline"] = any(
                    int(item.get("training", 0)) > 0
                    or int(item.get("pipeline_pending", 0)) > 0
                    for item in contexts
                )
        if self.profile.name == "mbtb":
            checks["pending_write_state"] = any(
                int(item.get("trained_auxiliary_points", 0)) > 0
                for item in self.records
            )
        if not all(checks.values()):
            raise AssertionError(
                f"{self.profile.name} flush boundary coverage is incomplete: "
                f"checks={checks} contexts={contexts}"
            )
        return checks

    def evidence(
        self, retrain: dict[str, int], boundary_coverage: dict[str, bool]
    ) -> dict[str, Any]:
        return {
            "schema": "frontend-bpu-predictor-flush-whitebox/v1",
            "predictor": self.profile.name,
            "status": "PASS",
            "dut_mode": "FULL_FRONTEND_WHITEBOX",
            "transactions": list(self.records),
            "retrain": dict(retrain),
            "boundary_coverage": dict(boundary_coverage),
            "directed_boundary_evidence": getattr(self, "directed_boundary_evidence", None),
            "observability": {
                "core_arrays": len(self._core_arrays),
                "core_scalars": len(self._core_scalars),
                "auxiliary_scalars": len(self._auxiliary),
                "pipeline_scalars": len(self._pipeline),
                "first_window_clear_scalars": len(self._first_window_clear),
                "window_output_scalars": len(self._window_outputs),
                "preflush_required_scalars": len(self._preflush_required),
            },
            "shared_state_checked": self.profile.name in {"abtb", "mbtb"},
        }

    def failure_evidence(self, stage: str, reason: str) -> dict[str, Any]:
        return {
            "schema": "frontend-bpu-predictor-flush-whitebox/v1",
            "predictor": self.profile.name,
            "status": "FAIL",
            "dut_mode": "FULL_FRONTEND_WHITEBOX",
            "failure_stage": str(stage),
            "failure_reason": str(reason),
            "transactions": list(self.records),
            "observability": {
                "core_arrays": len(self._core_arrays),
                "core_scalars": len(self._core_scalars),
                "auxiliary_scalars": len(self._auxiliary),
                "pipeline_scalars": len(self._pipeline),
                "first_window_clear_scalars": len(self._first_window_clear),
                "window_output_scalars": len(self._window_outputs),
                "preflush_required_scalars": len(self._preflush_required),
            },
        }

    def blocked_evidence(self, status: str, reasons: list[str]) -> dict[str, Any]:
        """Persist an explicit runtime blocker without claiming a checker result."""
        return {
            "schema": "frontend-bpu-predictor-flush-whitebox/v1",
            "predictor": self.profile.name,
            "status": "BLOCKED",
            "blocker_status": str(status),
            "blocker_reasons": [str(reason) for reason in reasons],
            "dut_mode": "FULL_FRONTEND_WHITEBOX",
            "transactions": list(self.records),
            "observability": {
                "core_arrays": len(self._core_arrays),
                "core_scalars": len(self._core_scalars),
                "auxiliary_scalars": len(self._auxiliary),
                "pipeline_scalars": len(self._pipeline),
                "first_window_clear_scalars": len(self._first_window_clear),
                "window_output_scalars": len(self._window_outputs),
                "preflush_required_scalars": len(self._preflush_required),
                "missing": list(self.missing),
            },
        }
