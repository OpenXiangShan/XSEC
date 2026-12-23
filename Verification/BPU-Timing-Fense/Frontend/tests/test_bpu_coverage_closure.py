"""Directed and deterministic-random BPU coverage-closure tests.

These tests use an explicit architectural trace.  Consequently branch outcomes
and indirect targets are independent of the DUT prediction, while the existing
Frontend monitor and BranchChecker continue to check recovery and progress.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from env.sequences import LoadGoldenTraceSequence, LoadProgramSequence, RunUntilGoldenTraceCompleteSequence
from env.transactions import GoldenTraceSource, ProgramImage


_RUN_DUT = os.getenv("TB_ENABLE_DUT_TESTS") == "1"
_BASE = 0x80000000
_NOP = 0x00000013


def _jal(rd: int, offset: int) -> int:
    imm = int(offset) & 0x1FFFFF
    return (
        (((imm >> 20) & 1) << 31)
        | (((imm >> 1) & 0x3FF) << 21)
        | (((imm >> 11) & 1) << 20)
        | (((imm >> 12) & 0xFF) << 12)
        | ((int(rd) & 0x1F) << 7)
        | 0x6F
    )


def _jalr(rd: int, rs1: int, offset: int = 0) -> int:
    return ((int(offset) & 0xFFF) << 20) | ((int(rs1) & 0x1F) << 15) | ((int(rd) & 0x1F) << 7) | 0x67


def _branch(taken: bool, offset: int = 8) -> int:
    # BEQ x0,x0 and BNE x0,x0 provide architecturally fixed outcomes.
    funct3 = 0 if taken else 1
    imm = int(offset) & 0x1FFF
    return (
        (((imm >> 12) & 1) << 31)
        | (((imm >> 5) & 0x3F) << 25)
        | (funct3 << 12)
        | (((imm >> 1) & 0xF) << 8)
        | (((imm >> 11) & 1) << 7)
        | 0x63
    )


def _auipc(rd: int, imm20: int) -> int:
    return ((int(imm20) & 0xFFFFF) << 12) | ((int(rd) & 0x1F) << 7) | 0x17


def _lui(rd: int, imm20: int) -> int:
    return ((int(imm20) & 0xFFFFF) << 12) | ((int(rd) & 0x1F) << 7) | 0x37


def _addi(rd: int, rs1: int, imm: int) -> int:
    return ((int(imm) & 0xFFF) << 20) | ((int(rs1) & 0x1F) << 15) | ((int(rd) & 0x1F) << 7) | 0x13


def _ld(rd: int, rs1: int, imm: int) -> int:
    return ((int(imm) & 0xFFF) << 20) | ((int(rs1) & 0x1F) << 15) | (3 << 12) | ((int(rd) & 0x1F) << 7) | 0x03


def _sd(rs2: int, rs1: int, imm: int) -> int:
    value = int(imm) & 0xFFF
    return (
        (((value >> 5) & 0x7F) << 25)
        | ((int(rs2) & 0x1F) << 20)
        | ((int(rs1) & 0x1F) << 15)
        | (3 << 12)
        | ((value & 0x1F) << 7)
        | 0x23
    )


def _image(words: list[int]) -> ProgramImage:
    payload = b"".join((int(word) & 0xFFFFFFFF).to_bytes(4, "little") for word in words)
    return ProgramImage(payload=payload, base_addr=_BASE)


def _trace_item(pc: int, instr: int, *, taken: bool = False, target: int | None = None) -> dict:
    opcode = int(instr) & 0x7F
    if opcode == 0x63:
        kind = "branch"
    elif opcode == 0x6F:
        kind = "call" if ((int(instr) >> 7) & 0x1F) in (1, 5) else "jump"
        taken = True
    elif opcode == 0x67:
        rd = (int(instr) >> 7) & 0x1F
        rs1 = (int(instr) >> 15) & 0x1F
        kind = "ret" if rs1 in (1, 5) and rd not in (1, 5) else "jump_indirect"
        taken = True
    else:
        kind = "normal"
    return {
        "pc": hex(int(pc)),
        "instr": hex(int(instr) & 0xFFFFFFFF),
        "size": 4,
        "kind": kind,
        "taken": bool(taken),
        "target_pc": None if target is None else hex(int(target)),
    }


def _run_trace(env, tmp_path: Path, words: list[int], trace: list[dict], max_cycles: int) -> dict:
    trace_path = tmp_path / "golden.json"
    trace_path.write_text(json.dumps(trace), encoding="utf-8")
    LoadProgramSequence(image=_image(words), step_cycles=1).run(env)
    loaded = LoadGoldenTraceSequence(GoldenTraceSource(path=str(trace_path))).run(env)
    assert loaded == len(trace)
    result = RunUntilGoldenTraceCompleteSequence(
        max_cycles=int(max_cycles),
        target_cursor=len(trace),
        stagnant_cycles_limit=4000,
    ).run(env)
    assert result.ok, result
    assert result.cursor >= len(trace), result
    assert not env.monitor.get_errors(), env.monitor.get_errors()
    return env.branch_checker.get_stats()


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
@pytest.mark.parametrize("stride_words", [256, 1024], ids=["1KiB_alias", "4KiB_alias"])
def test_bpu_alias_direction_and_long_history_sweep(env, tmp_path, stride_words):
    """Exercise alias direction/history behavior; this is not a refresh-strategy test."""
    site_count = 192
    epochs = 12
    words = [_NOP] * (site_count * stride_words + 16)
    sites = [index * stride_words for index in range(site_count)]
    outcomes = [((index * 13 + index // 7) & 3) != 0 for index in range(site_count)]

    for index, pos in enumerate(sites):
        words[pos] = _branch(outcomes[index], 8)
        nxt = sites[(index + 1) % site_count]
        words[pos + 2] = _jal(0, (nxt - (pos + 2)) * 4)

    trace = []
    for _ in range(epochs):
        for index, pos in enumerate(sites):
            pc = _BASE + pos * 4
            taken = outcomes[index]
            trace.append(_trace_item(pc, words[pos], taken=taken, target=pc + (8 if taken else 4)))
            if not taken:
                trace.append(_trace_item(pc + 4, words[pos + 1]))
            target = _BASE + sites[(index + 1) % site_count] * 4
            trace.append(_trace_item(pc + 8, words[pos + 2], target=target))

    env.backend_model.resolve_min_delay = 1
    env.backend_model.resolve_max_delay = 14
    stats = _run_trace(env, tmp_path, words, trace, max_cycles=180000)
    assert stats["by_type"]["branch"] >= site_count * (epochs - 1), stats
    assert stats["by_type"]["jump"] >= site_count * (epochs - 1), stats


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
@pytest.mark.parametrize("seed", [0x13579BDF, 0x2468ACE0, 0xC001D00D])
def test_bpu_deterministic_random_cfg(env, tmp_path, seed):
    """Exercise fixed-seed random CFG prediction; this is not a refresh-strategy test."""
    rng = random.Random(seed)
    node_count = 256
    node_words = 4
    words = [_NOP] * (node_count * node_words + 16)
    order = list(range(node_count))
    rng.shuffle(order)
    outcomes = [bool(rng.getrandbits(1)) for _ in range(node_count)]

    for index, node in enumerate(order):
        pos = node * node_words
        words[pos] = _branch(outcomes[node], 8)
        target_node = order[(index + 1) % node_count]
        target = target_node * node_words
        words[pos + 1] = _jal(0, (target - (pos + 1)) * 4)
        words[pos + 2] = _jal(0, (target - (pos + 2)) * 4)

    trace = []
    for _ in range(20):
        for index, node in enumerate(order):
            pos = node * node_words
            pc = _BASE + pos * 4
            taken = outcomes[node]
            trace.append(_trace_item(pc, words[pos], taken=taken, target=pc + (8 if taken else 4)))
            jump_pos = pos + (2 if taken else 1)
            target = _BASE + order[(index + 1) % node_count] * node_words * 4
            trace.append(_trace_item(_BASE + jump_pos * 4, words[jump_pos], target=target))

    env.backend_model.resolve_min_delay = 1 + (seed & 3)
    env.backend_model.resolve_max_delay = 18 + (seed & 7)
    stats = _run_trace(env, tmp_path, words, trace, max_cycles=300000)
    assert stats["by_type"]["branch"] >= node_count * 18, stats
    assert stats["by_type"]["jump"] >= node_count * 18, stats


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_bpu_subpredictor_directed_state_mix(env, tmp_path, monkeypatch):
    """Short directed mix for alternating CFI, target, and predictor metadata bins."""
    monkeypatch.setenv("TB_FUNCOV_SUBPRED_STRIDE", "1")
    site_count = 16
    block_words = 8
    hub = site_count * block_words + 4
    words = [_NOP] * (hub + 16)
    words[hub] = _jalr(0, 10)
    outcomes = [bool(i & 1) for i in range(site_count)]
    for index in range(site_count):
        pos = index * block_words
        words[pos] = _branch(outcomes[index], 8)
        target = ((index + 1) % site_count) * block_words
        words[pos + 2] = _jal(0, (target - (pos + 2)) * 4)
    trace = []
    for _ in range(20):
        for index in range(site_count):
            pos = index * block_words
            pc = _BASE + pos * 4
            taken = outcomes[index]
            trace.append(_trace_item(pc, words[pos], taken=taken, target=pc + (8 if taken else 4)))
            trace.append(_trace_item(pc + (8 if taken else 4), words[pos + (2 if taken else 1)]))
            target = _BASE + ((index + 1) % site_count) * block_words * 4
            trace.append(_trace_item(_BASE + (pos + 2) * 4, words[pos + 2], target=target))
            trace.append(_trace_item(_BASE + hub * 4, words[hub], target=target))
    stats = _run_trace(env, tmp_path, words, trace, max_cycles=80000)
    assert stats["by_type"]["branch"] >= site_count * 12, stats
    assert stats["by_type"]["jump_indirect"] >= site_count * 12, stats


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_bpu_ittage_shared_pc_many_architectural_targets(env, tmp_path):
    """Exercise ITTAGE target diversity; this is not a refresh-strategy test."""
    target_count = 96
    rounds = 24
    block_words = 8
    hub = target_count * block_words + 4
    words = [_NOP] * (hub + 16)
    words[hub] = _jalr(0, 10)

    for index in range(target_count):
        pos = index * block_words
        nxt = ((index + 1) % target_count) * block_words
        delta = (nxt - pos) * 4
        upper = (delta + 0x800) >> 12
        lower = delta - (upper << 12)
        words[pos] = _auipc(10, upper)
        words[pos + 1] = _addi(10, 10, lower)
        words[pos + 2] = _jal(0, (hub - (pos + 2)) * 4)

    trace = []
    for _ in range(rounds):
        for index in range(target_count):
            pos = index * block_words
            nxt = ((index + 1) % target_count) * block_words
            for off in (0, 1):
                trace.append(_trace_item(_BASE + (pos + off) * 4, words[pos + off]))
            trace.append(_trace_item(_BASE + (pos + 2) * 4, words[pos + 2], target=_BASE + hub * 4))
            trace.append(_trace_item(_BASE + hub * 4, words[hub], target=_BASE + nxt * 4))

    env.backend_model.resolve_min_delay = 2
    env.backend_model.resolve_max_delay = 12
    stats = _run_trace(env, tmp_path, words, trace, max_cycles=300000)
    assert stats["by_type"]["jump_indirect"] >= target_count * (rounds - 2), stats
    assert stats["by_type"]["jump"] >= target_count * (rounds - 2), stats


@pytest.mark.skipif(not _RUN_DUT, reason="set TB_ENABLE_DUT_TESTS=1 to run DUT integration")
def test_bpu_ras_depth40_overflow_and_unwind(env, tmp_path):
    """Exercise RAS depth behavior; this is not a refresh-strategy test."""
    depth = 40
    rounds = 10
    block_words = 8
    first_routine = 8
    words = [_NOP] * (first_routine + depth * block_words + 16)

    words[0] = _lui(2, 0x80100)  # Set sp to a mapped DRAM address.
    words[1] = _jal(1, (first_routine - 1) * 4)
    words[2] = _jal(0, -4)
    for level in range(depth):
        pos = first_routine + level * block_words
        words[pos] = _addi(2, 2, -16)
        words[pos + 1] = _sd(1, 2, 8)
        if level + 1 < depth:
            nxt = first_routine + (level + 1) * block_words
            words[pos + 2] = _jal(1, (nxt - (pos + 2)) * 4)
        else:
            words[pos + 2] = _NOP
        words[pos + 3] = _ld(1, 2, 8)
        words[pos + 4] = _addi(2, 2, 16)
        words[pos + 5] = _jalr(0, 1)

    trace = [_trace_item(_BASE, words[0])]
    for _ in range(rounds):
        trace.append(_trace_item(_BASE + 4, words[1], target=_BASE + first_routine * 4))
        return_pcs = [_BASE + 8]
        for level in range(depth):
            pos = first_routine + level * block_words
            trace.append(_trace_item(_BASE + pos * 4, words[pos]))
            trace.append(_trace_item(_BASE + (pos + 1) * 4, words[pos + 1]))
            if level + 1 < depth:
                nxt = first_routine + (level + 1) * block_words
                trace.append(_trace_item(_BASE + (pos + 2) * 4, words[pos + 2], target=_BASE + nxt * 4))
                return_pcs.append(_BASE + (pos + 3) * 4)
            else:
                trace.append(_trace_item(_BASE + (pos + 2) * 4, words[pos + 2]))
        for level in reversed(range(depth)):
            pos = first_routine + level * block_words
            for off in (3, 4):
                trace.append(_trace_item(_BASE + (pos + off) * 4, words[pos + off]))
            target = return_pcs[level]
            trace.append(_trace_item(_BASE + (pos + 5) * 4, words[pos + 5], target=target))
        trace.append(_trace_item(_BASE + 8, words[2], target=_BASE + 4))

    env.backend_model.resolve_min_delay = 1
    env.backend_model.resolve_max_delay = 8
    stats = _run_trace(env, tmp_path, words, trace, max_cycles=200000)
    assert stats["by_type"]["jump"] >= depth * (rounds - 1), stats
    assert stats["by_type"]["jump_indirect"] >= depth * (rounds - 1), stats
