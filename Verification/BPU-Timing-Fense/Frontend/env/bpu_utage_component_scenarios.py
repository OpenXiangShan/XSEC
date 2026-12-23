"""Semantic and stress coverage for both production BypassShadowBuffer variants."""


from __future__ import annotations






import os


import random




from pathlib import Path


import pytest


# Compile the production specializations from the same RTL build as Frontend.
# This removes the dependency on obsolete picker component packages.
from .bpu_rtl_dut import BUILD_ROOT, ModuleDut, scalar_observations


@pytest.fixture(scope="module", params=("BypassShadowBuffer", "BypassShadowBuffer_1"),
                ids=("table0", "table1"))
def buffer_module(request, tmp_path_factory):
    observations = scalar_observations(request.param, (
        r"entries_.*", r"statusEntries_.*", r"(?:enqPtr|deqPtr)_.*",
        r"priorityMask|forceWrite", r"usefulEntries_.*",
        r"a1_.*", r"t1_(?:trainIndex|trainReadEntry_.*|hasHit|microTageHit|cleanId)",
    ))
    root = os.getenv("TB_UTAGE_MODULE_DIR")
    directory = (Path(root) / request.param if root else
                 tmp_path_factory.mktemp("utage_" + request.param))
    return ModuleDut(request.param, directory, observations)


class _Pin:
    def __init__(self, value=0):
        self.value = value


class BufferDriver:
    """Pin-compatible driver; every Step uses the actual compiled RTL."""
    def __init__(self, module):
        self.module = module
        self.session = module.session()
        self.inputs = {name: _Pin() for name in module.inputs}
        self.outputs = {name: _Pin() for name in module.outputs}
        for name, pin in (self.inputs | self.outputs).items():
            setattr(self, name, pin)

    def Step(self, cycles):
        for _ in range(cycles):
            _, sample = self.session.step({name: int(pin.value) for name, pin in self.inputs.items()})
            for name, pin in self.outputs.items():
                pin.value = sample[name]

    def Finish(self):
        self.session.close()


@pytest.fixture
def dut(buffer_module):
    instance = BufferDriver(buffer_module)
    instance.reset.value = 1
    instance.Step(2)
    instance.reset.value = 0
    instance.Step(4)
    try:
        yield instance
    finally:
        instance.Finish()


def _train(
    dut,
    *,
    index: int,
    tag: int,
    position: int,
    allocate: bool,
    taken: bool,
    useful_valid: bool = False,
    need_useful: bool = False,
    fallback_counter: int = 3,
) -> None:
    # The generated specializations tie t0 valid high, so t1 controls must be
    # presented one cycle after the requested index.
    dut.io_train_t0_trainIndex_bits.value = index
    dut.io_train_t1_alloc_valid.value = 0
    dut.io_train_t1_update_valid.value = 0
    dut.Step(1)
    dut.io_train_t1_tag.value = tag
    dut.io_train_t1_alloc_valid.value = int(allocate)
    dut.io_train_t1_alloc_bits_taken.value = int(taken)
    dut.io_train_t1_alloc_bits_cfiPosition.value = position
    dut.io_train_t1_update_valid.value = int(not allocate)
    dut.io_train_t1_update_bits_updateTaken.value = int(taken)
    dut.io_train_t1_update_bits_updateCfiPosition.value = position
    dut.io_train_t1_update_bits_updateTakenCtr_value.value = fallback_counter
    dut.io_train_t1_update_bits_usefulValid.value = int(useful_valid)
    dut.io_train_t1_update_bits_needUseful.value = int(need_useful)
    dut.Step(1)
    dut.io_train_t1_alloc_valid.value = 0
    dut.io_train_t1_update_valid.value = 0
    dut.Step(1)


def _read(dut, index: int) -> dict:
    dut.io_req_readIndex.value = index
    dut.Step(2)
    return {
        "hit": int(dut.io_resp_hit.value),
        "valid": int(dut.io_resp_readEntry_valid.value),
        "tag": int(dut.io_resp_readEntry_tag.value),
        "position": int(dut.io_resp_readEntry_cfiPosition.value),
        "counter": int(dut.io_resp_readEntry_takenCtr_value.value),
    }


def run_bypass_allocate_readback_update_and_same_index_forwarding(dut):
    index = 0x12A
    _train(dut, index=index, tag=0x35, position=7, allocate=True, taken=True)
    allocated = _read(dut, index)
    assert allocated == {"hit": 1, "valid": 1, "tag": 0x35, "position": 7, "counter": 4}

    previous_counter = allocated["counter"]
    for ordinal in range(6):
        _train(
            dut,
            index=index,
            tag=0x35,
            position=9 + ordinal,
            allocate=False,
            taken=ordinal < 3,
            useful_valid=True,
            need_useful=ordinal % 2 == 0,
        )
        updated = _read(dut, index)
        assert updated["hit"] == 1 and updated["tag"] == 0x35
        assert updated["position"] == 9 + ordinal
        assert 0 <= updated["counter"] <= 7
        previous_counter = updated["counter"]
    assert previous_counter < 7

    # Back-to-back same-index writes exercise the explicit needBypass path and
    # newest-copy priority selection.
    for tag in (0x41, 0x52, 0x63):
        _train(dut, index=index, tag=tag, position=tag & 0x1F, allocate=True, taken=bool(tag & 1))
    newest = _read(dut, index)
    assert newest["hit"] == 1 and newest["tag"] == 0x63


def run_bypass_dirty_queue_force_write_and_writeback_ack(dut):
    observed_force = False
    pending = []
    for entry in range(12):
        index = 0x40 + entry
        _train(dut, index=index, tag=0x80 + entry, position=entry, allocate=True, taken=entry % 2 == 0)
        pending.append(index)
        observed_force |= bool(int(dut.io_tryWrite_bits_forceWrite.value))
    assert int(dut.io_tryWrite_valid.value) == 1
    assert observed_force or int(dut.io_tryWrite_bits_forceWrite.value) == 1

    writes = 0
    for _ in range(20):
        valid = int(dut.io_tryWrite_valid.value)
        dut.io_writeSuccess.value = valid
        dut.Step(1)
        writes += valid
    dut.io_writeSuccess.value = 0
    dut.Step(2)
    assert writes >= 4


def run_bypass_useful_reset_banks_and_deterministic_random_stress(dut):
    rng = random.Random(0xB1A55)
    hits = 0
    writes = 0
    for cycle in range(6000):
        index = rng.randrange(512)
        dut.io_req_readIndex.value = index if cycle % 3 else rng.randrange(512)
        dut.io_train_t0_trainIndex_bits.value = index
        dut.io_train_t1_tag.value = rng.randrange(256)
        dut.io_train_t1_alloc_valid.value = int(cycle % 5 == 0)
        dut.io_train_t1_alloc_bits_taken.value = rng.randrange(2)
        dut.io_train_t1_alloc_bits_cfiPosition.value = rng.randrange(32)
        dut.io_train_t1_update_valid.value = int(cycle % 5 in (1, 2))
        dut.io_train_t1_update_bits_updateTaken.value = rng.randrange(2)
        dut.io_train_t1_update_bits_updateCfiPosition.value = rng.randrange(32)
        dut.io_train_t1_update_bits_updateTakenCtr_value.value = rng.randrange(8)
        dut.io_train_t1_update_bits_usefulValid.value = rng.randrange(2)
        dut.io_train_t1_update_bits_needUseful.value = rng.randrange(2)
        dut.io_usefulReset.value = int(cycle % 257 == 0)
        dut.io_writeSuccess.value = int(cycle % 7 in (0, 1) and int(dut.io_tryWrite_valid.value))
        dut.Step(1)
        hits += int(dut.io_resp_hit.value)
        writes += int(dut.io_tryWrite_valid.value)
    dut.io_train_t1_alloc_valid.value = 0
    dut.io_train_t1_update_valid.value = 0
    dut.io_usefulReset.value = 0
    dut.io_writeSuccess.value = 0
    assert writes > 100
    assert hits > 0


def run_bypass_exhaustive_useful_entry_update_and_aging(dut):
    """Touch every generated bank/offset register through both update arms."""
    for index in range(512):
        tag = (index * 29) & 0xFF
        _train(dut, index=index, tag=tag, position=index & 0x1F, allocate=True, taken=bool(index & 1))
        _train(
            dut,
            index=index,
            tag=tag,
            position=(index + 1) & 0x1F,
            allocate=False,
            taken=True,
            useful_valid=True,
            need_useful=True,
            fallback_counter=index & 7,
        )
        _train(
            dut,
            index=index,
            tag=tag,
            position=(index + 2) & 0x1F,
            allocate=False,
            taken=False,
            useful_valid=True,
            need_useful=False,
            fallback_counter=(7 - index) & 7,
        )
        if int(dut.io_tryWrite_valid.value):
            dut.io_writeSuccess.value = 1
            dut.Step(1)
            dut.io_writeSuccess.value = 0

        # Also hold controls across two edges. This explicitly covers both
        # alignments of the always-valid t0 specialization and consecutive
        # same-index bypass forwarding for every bank/offset.
        dut.io_train_t0_trainIndex_bits.value = index
        dut.Step(2)
        dut.io_train_t1_tag.value = tag
        dut.io_train_t1_alloc_valid.value = 1
        dut.io_train_t1_alloc_bits_taken.value = index & 1
        dut.io_train_t1_alloc_bits_cfiPosition.value = index & 0x1F
        dut.Step(2)
        dut.io_train_t1_alloc_valid.value = 0
        dut.io_train_t1_update_valid.value = 1
        dut.io_train_t1_update_bits_updateTaken.value = 1
        dut.io_train_t1_update_bits_usefulValid.value = 1
        dut.io_train_t1_update_bits_needUseful.value = 1
        dut.Step(3)
        dut.io_train_t1_update_bits_updateTaken.value = 0
        dut.io_train_t1_update_bits_needUseful.value = 0
        dut.Step(4)
        dut.io_train_t1_update_valid.value = 0

    for _ in range(4):
        dut.io_usefulReset.value = 1
        dut.Step(1)
    dut.io_usefulReset.value = 0
    dut.Step(2)

    for index in (0, 127, 255, 383, 511):
        assert 0 <= _read(dut, index)["counter"] <= 7

