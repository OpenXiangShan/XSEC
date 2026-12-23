"""Current 8b59bf5 tage.md contracts and module RTL scenarios.

Source contracts guard the implementation subset of each checklist item.
A passing source contract is not evidence of dynamic functional coverage.
No FENCE instructions are executed.  See bpu8.runtime for RTL provenance.
"""
from __future__ import annotations

import pytest
from bpu8.contracts import (
    rule as R, flush as F, absent as A, retained as K, external as X,
    assert_mapping, check_case, write_buffer_rules, replacer_rules,
)

MODULE = 'tage'

f = 'bpu/tage/Tage.scala'
t = 'bpu/tage/TageTable.scala'
b = 'bpu/tage/TageWriteBuffer.scala'
clear = F(b, 'valid := 0.U.asTypeOf(valid)', 'entryValid :=', 'usefulValid :=', 'entryDirty :=', 'usefulDirty :=', condition='io.contextFlush.get')
keep = K(b, 'entries :=', 'lookupSetIdx :=', 'plru', condition='io.contextFlush.get')
entry = R(t, 'entrySram.flatten.foreach(_.extra_reset.get := io.contextFlush.get)')
useful = R(t, 'when(io.usefulResetStart)', 'usefulResetSetIdx(bankIdx) := 0.U', '(NumSets - 1).U')
cut = F(f, 't2_fire := false.B', 't3_fire := false.B')
writecut = R(t, 'RegNext(req.valid && !contextFlush, init = false.B)')
hold = R(f, 'val flushed = RegNext(contextFlush, init = false.B)', 'DataHoldBypass(Mux(flushed, 0.U.asTypeOf(s1_rawReadResp), s1_rawReadResp), s1_readRespValid || flushed)')
CASES = {
    'TAGE8-01': (entry,),
    'TAGE8-02': (useful, R(f, 'usefulResetStart', 'contextFlush')),
    'TAGE8-03': (useful,),
    'TAGE8-04': (R(f, 'io.resetDone.get := io.sramResetDone && usefulResetDone && !contextFlush', 'usefulResetInFlight'),),
    'TAGE8-05': (R(t, 'usefulResetValid', '!usefulResetValid', 'buffer.io.resetUseful := io.usefulResetStart || usefulResetInFlightMask(bankIdx)'),),
    'TAGE8-06': (clear, R(t, 'writeBuffers.flatten.foreach(_.io.contextFlush.get := io.contextFlush.get)')),
    'TAGE8-07': (R(t, 'bufferOut.fire', 'entryDirty', 'usefulDirty'), entry, useful),
    'TAGE8-08': (writecut,),
    'TAGE8-09': (cut, writecut),
    'TAGE8-10': (F(f, 's2_hits := 0.U.asTypeOf(s2_hits)'), R(f, 'fastTakenVec')),
    'TAGE8-11': (hold,),
    'TAGE8-12': (hold, F(f, 's2_hits := 0.U.asTypeOf(s2_hits)')),
    'TAGE8-13': (K(f, 's1_startPc :=', 's1_foldedHist :=', 's2_readResp :=', 't1_', 't2_meta :='),),
    'TAGE8-14': (F(f, 'usefulResetCtr.resetZero()', 'useAltOnNaVec.foreach(_.resetWeakPositive())'),),
    'TAGE8-15': (R(f, 'io.enable', 'io.stageCtrl.t0_fire'),),
    'TAGE8-16': (R(f, 'io.fromMainBtb', 's2_hits'), A(f, 'Mux(bpuFlushing')),
    'TAGE8-17': (R(f, 't2_useMeta', 't2_meta', 'provider'), cut),
    'TAGE8-18': (R(f, 'usefulResetInFlight', 'io.enable'), hold),
    'TAGE8-19': (R(f, 't3_fire', 'useAltOnNaVec'), clear),
    'TAGE8-20': (entry, useful, clear, cut),
    'TWBUF8-01': (clear,),
    'TWBUF8-02': (clear, R(b, 'io.write.valid')),
    'TWBUF8-03': (clear, R(b, 'io.drain')),
    'TWBUF8-04': (clear, R(b, 'io.resetUseful')),
    'TWBUF8-05': (R(b, 'lookup', 'entryValid', 'usefulValid'), clear),
    'TWBUF8-06': (R(b, 'hit', 'valid'), clear),
    'TWBUF8-07': (keep,),
    'TWBUF8-08': (R(b, 'entryValid', 'usefulValid', 'io.drain'),),
    'TWBUF8-09': (R(b, 'plru', 'entryDirty', 'usefulDirty'), keep),
    'TWBUF8-10': (writecut, clear),
    'TWBUF8-11': (clear, R(b, 'RegInit')),
    'TAGE8-21': (keep, R(b, 'plru', 'entryDirty', 'usefulDirty')),
}


def test_current_checklist_mapping():
    assert_mapping(MODULE, CASES)


@pytest.mark.parametrize('point, checks', CASES.items(), ids=CASES)
def test_current_source_contract(point, checks, request):
    check_case(MODULE, point, checks, request)

from bpu8.runtime import RTL, make_dut, done_trace


@RTL
def test_rtl_reset_and_refresh_done(tmp_path_factory, request):
    # Timing smoke has no nonzero full-table precondition and does not close
    # the checklist's storage/restore requirements.
    request.node.user_properties.append(('coverage_kind', 'rtl_smoke'))
    dut = make_dut('Tage', tmp_path_factory)
    done_trace(dut, latency=513)

from bpu8.runtime import mark, zero, nonzero


@pytest.fixture(scope='module')
def tage_buffer_dut(tmp_path_factory):
    return make_dut('TageWriteBuffer', tmp_path_factory, (
        r'valid_\d+', r'entryValid_\d+', r'usefulValid_\d+', r'entryDirty_\d+', r'usefulDirty_\d+'), registers_only=True)


def _buffer_write(index, *, entry=True, useful=True, tag=None):
    return {'io_write_valid': 1, 'io_write_bits_setIdx': index,
            'io_write_bits_tageEntry_valid': 1, 'io_write_bits_tageEntry_tag': index + 9 if tag is None else tag,
            'io_write_bits_tageEntry_takenCtr_value': 5, 'io_write_bits_usefulCtr_value': 2,
            'io_write_bits_op': 1, 'io_write_bits_writeEntryEn': int(entry),
            'io_write_bits_writeUsefulEn': int(useful)}


@RTL
@pytest.mark.parametrize('with_write,with_drain,reset_useful', [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 1)])
def test_rtl_tage_buffer_split_flags_and_relearn(tage_buffer_dut, request, with_write, with_drain, reset_useful):
    mark(request, ['TAGE8-06', 'TAGE8-21', 'TWBUF8-01', 'TWBUF8-02', 'TWBUF8-03',
                   'TWBUF8-04', 'TWBUF8-05', 'TWBUF8-06', 'TWBUF8-07', 'TWBUF8-08', 'TWBUF8-09', 'TWBUF8-11'])
    pulse = {'io_contextFlush': 1, 'io_resetUseful': reset_useful, 'io_drain_ready': with_drain}
    if with_write:
        pulse |= _buffer_write(7)
    cycles = [{'reset': 1}] + [_buffer_write(i) for i in range(4)]
    trigger = len(cycles)
    cycles += [pulse] + [{'io_drain_ready': 1}] * 8
    # An Entry-only write must not inherit useful validity from the old slot.
    cycles += [_buffer_write(0, useful=False), {}, _buffer_write(0, entry=False), {}, {'io_drain_ready': 1},
               {'io_contextFlush': 1}]
    samples = tage_buffer_dut.run(cycles)
    flags = r'observe_(?:valid|entryValid|usefulValid|entryDirty|usefulDirty)_\d+'
    from bpu8.runtime import restored
    restored(*samples[trigger], flags)
    for _, after in samples[trigger:trigger + 9]:
        zero(after, flags)
        assert after['io_lookupResp_valid'] == 0
    only_entry = samples[trigger + 9][1]
    assert only_entry['io_lookupResp_valid'] == only_entry['io_lookupResp_bits_entryValid'] == 1
    assert only_entry['io_lookupResp_bits_usefulValid'] == 0
    merged = samples[-2][0]
    assert merged['io_drain_valid'] == 1
    assert merged['io_drain_bits_entryDirty'] == merged['io_drain_bits_usefulDirty'] == 1
    assert merged['io_drain_bits_tageEntry_tag'] == 9
    assert merged['io_drain_bits_usefulCtr_value'] == 2
    zero(samples[-1][1], flags)


from bpu8.runtime import build_root, driver, group, zero, nonzero
from bpu8.scenarios import specializations


@pytest.fixture(scope='module')
def tage_storage_tables(tmp_path_factory):
    import re
    result=[]
    kinds=specializations('Tage','TageTable')
    assert len(kinds)==8
    for kind in kinds:
        root=build_root(kind);extra={}
        text=(root/'rtl'/f'{kind}.sv').read_text()
        for child,instance in re.findall(r'^\s*(\w+)\s+(\w+)\s*\(',text,re.M):
            if child.startswith('TageWriteBuffer'):
                flags=driver().scalar_observations(child,(r'(?:valid|entryValid|usefulValid|entryDirty|usefulDirty)_\d+',),root)
                for _,(width,path) in flags.items():
                    extra[f'observe_tb_{instance}_{path}']=(width,instance+'.'+path)
        assert len(extra)==8*4*5
        result.append(make_dut(kind,tmp_path_factory,(
            r'writeReqValid_REG(?:_\d+)?', r'usefulResetSetIdx_\d+',r'usefulResetInFlightMask_\d+'),
            memories=True,extra=extra))
    return result


def _tage_table_write(dut,bank,row,*,generation=0):
    event={}
    for way in range(2):
        prefix=f'io_writeReq_{way}_'
        width=dut.inputs[prefix+'bits_entry_tag']
        event |= {prefix+'valid':1,prefix+'bits_setIdx':row,prefix+'bits_bankMask':1<<bank,
                  prefix+'bits_entry_valid':1,prefix+'bits_entry_tag':1+((row*7+bank*13+way*17+generation*19)%((1<<width)-1)),
                  prefix+'bits_entry_takenCtr_value':1+((row+way*2+generation)%7),
                  prefix+'bits_usefulCtr_value':1+((row+bank+way+generation)%3),
                  prefix+'bits_op':1,prefix+'bits_writeEntryEn':1,prefix+'bits_writeUsefulEn':1}
    return event


def _tage_table_read(bank,row):
    return {'io_readReq_0_valid':1,'io_readReq_0_bits_bankMask':1<<bank,'io_readReq_0_bits_setIdx':row}


@RTL
@pytest.mark.parametrize('periodic_offset', [None,0,255,510])
def test_rtl_tage_every_entry_useful_bit_restart_and_relearn(tage_storage_tables,request,periodic_offset):
    mark(request,['TAGE8-01','TAGE8-02','TAGE8-03','TAGE8-04','TAGE8-05','TAGE8-06',
                  'TAGE8-07','TAGE8-08','TAGE8-18','TAGE8-19','TAGE8-20',
                  'TWBUF8-01','TWBUF8-03','TWBUF8-04','TWBUF8-05','TWBUF8-06'])
    request.node.user_properties.extend([
        ('complete_function_points','TAGE8-01,TAGE8-02'),('coverage_group','tage-all-storage'),
        ('coverage_bin',str(periodic_offset)),('required_bins','None,0,255,510')])
    target_bank=[None,0,255,510].index(periodic_offset)
    flag_pattern=r'observe_tb_.*_(?:valid|entryValid|usefulValid|entryDirty|usefulDirty)_\d+'
    for dut in tage_storage_tables:
        with dut.session() as sim:
            sim.step({'reset':1})
            for _ in range(514):sim.step()
            assert sim.last[1]['io_sramResetDone']==1
            for bank in range(4):
                for row in range(512):
                    sim.step(_tage_table_write(dut,bank,row));sim.step();sim.step()
            for bank in range(4):
                for row in range(512):
                    sim.step(_tage_table_read(bank,row));sample=sim.last[1]
                    expected=_tage_table_write(dut,bank,row)
                    for way in range(2):
                        for field in ('valid','tag','takenCtr_value'):
                            assert sample[f'io_readResp_0_entries_{way}_{field}']==expected[f'io_writeReq_{way}_bits_entry_{field}'],(dut.module,bank,row,way,field)
                        assert sample[f'io_readResp_0_usefulCtrs_{way}_value']==expected[f'io_writeReq_{way}_bits_usefulCtr_value']
            memory=group(sim.last[1],r'observe_memory_\d+')
            assert len(memory)==16
            assert all(value==(1<<dut.outputs[name])-1 for name,value in memory.items())
            if periodic_offset is not None:
                sim.step({'io_usefulResetStart':1})
                for _ in range(periodic_offset):sim.step()
            blocked=_tage_table_read(target_bank,0)
            for row in range(4):sim.step(blocked|_tage_table_write(dut,target_bank,row+32,generation=1))
            sim.step(blocked | _tage_table_write(dut,target_bank,35,generation=1))
            nonzero(sim.last[1],fr'observe_tb_writeBuffers_bank{target_bank}_way\d+_entryDirty_\d+')
            # Use exactly the production OR: contextFlush restarts ordinary useful clearing.
            before,after=sim.step({'io_contextFlush':1,'io_usefulResetStart':1}|_tage_table_write(dut,target_bank,511))
            storage_before = before
            from bpu8.runtime import restored
            restored(before, after, r'observe_writeReqValid_REG(?:_\d+)?')
            if periodic_offset in (0, 255):
                restored(before, after, r'observe_usefulResetSetIdx_\d+')
            zero(after,flag_pattern)
            zero(after,r'observe_writeReqValid_REG(?:_\d+)?')
            zero(after,r'observe_usefulResetSetIdx_\d+')
            assert set(group(after,r'observe_usefulResetInFlightMask_\d+').values())=={1}
            for offset in range(1,601):
                before,after=sim.step()
                assert before['io_sramResetDone']==int(offset>=513),(dut.module,offset)
                assert before['io_usefulResetInFlight']==int(offset<=512),(dut.module,offset)
                if offset<=512:
                    assert set(group(before,r'observe_usefulResetSetIdx_\d+').values())=={offset-1}
                zero(after,flag_pattern)
                zero(after,r'observe_writeReqValid_REG(?:_\d+)?')
                if offset>=512:zero(after,r'observe_memory_\d+')
            if periodic_offset is None:
                restored(storage_before, after, r'observe_memory_\d+')
            # A clean old entry/useful snapshot cannot suppress a new write after the scan.
            bank=(target_bank+1)%4;row=511
            sim.step(_tage_table_write(dut,bank,row));sim.step();sim.step()
            sim.step(_tage_table_read(bank,row));sample=sim.last[1]
            expected=_tage_table_write(dut,bank,row)
            for way in range(2):
                assert sample[f'io_readResp_0_entries_{way}_valid']==1
                assert sample[f'io_readResp_0_entries_{way}_tag']==expected[f'io_writeReq_{way}_bits_entry_tag']
                assert sample[f'io_readResp_0_usefulCtrs_{way}_value']==expected[f'io_writeReq_{way}_bits_usefulCtr_value']
            sim.step({'io_contextFlush':1,'io_usefulResetStart':1})
            if periodic_offset is None:
                for _ in range(8):sim.step()
                nonzero(sim.last[1],r'observe_memory_\d+')
                sim.step({'reset':1})
            for _ in range(514):sim.step()
            zero(sim.last[1],r'observe_memory_\d+')
