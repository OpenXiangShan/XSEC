"""Additional coverage stimuli with independent checks; normal DUT inputs only."""
from __future__ import annotations


def plru_touch(state, way):
    """Four-way binary PLRU: each path bit points away from the accessed leaf."""
    if way < 2:
        return (state & 2) | 4 | (1 - way)
    return (state & 1) | ((3 - way) << 1)


def check_abtb_replacer_matrix(dut):
    state = [0] * 64
    checked = 0
    with dut.session() as session:
        def step(event):
            nonlocal state, checked
            _, after = session.step(event)
            if event.get('reset') or event.get('io_contextFlush'):
                state = [0] * 64
            else:
                read = event.get('io_readValid', 0)
                write = event.get('io_writeValid', 0)
                rs = event.get('io_readSetIdx', 0)
                ws = event.get('io_writeSetIdx', 0)
                # The training write wins a simultaneous access to the same set.
                for way in range(4):
                    if read and event.get(f'io_readWayMask_{way}', 0) and not (write and rs == ws):
                        state[rs] = plru_touch(state[rs], way)
                if write:
                    state[ws] = plru_touch(state[ws], event['io_writeWayIdx'])
            for row, expected in enumerate(state):
                assert after[f'observe_state_{row}'] == expected, ('production', checked, event, row, expected, after[f'observe_state_{row}'])
                assert after[f'observe_shadow_{row}'] == expected, ('shadow', checked, event, row, expected, after[f'observe_shadow_{row}'])
            idx = event.get('io_replaceSetIdx', 0)
            s = state[idx]
            victim = 2 + ((s >> 1) & 1) if s & 4 else s & 1
            assert after['io_victimWayIdx'] == victim, (idx, s, victim, after['io_victimWayIdx'])
            assert after['observe_replacerDiff'] == 1
            checked += 1
        step({'reset':1})
        step({})
        for row in range(64):
            for way in range(4):
                step({'io_writeValid':1,'io_writeSetIdx':row,'io_writeWayIdx':way,'io_replaceSetIdx':row})
            for mask in range(16):
                step({'io_readValid':1,'io_readSetIdx':row,'io_replaceSetIdx':row,
                      **{f'io_readWayMask_{way}':(mask >> way)&1 for way in range(4)}})
            for way in range(4):
                step({'io_readValid':1,'io_readSetIdx':row,'io_readWayMask_0':1,
                      'io_readWayMask_1':1,'io_readWayMask_2':1,'io_readWayMask_3':1,
                      'io_writeValid':1,'io_writeSetIdx':row,'io_writeWayIdx':way,'io_replaceSetIdx':row})
            step({'io_readValid':1,'io_readSetIdx':row,'io_readWayMask_1':1,
                  'io_writeValid':1,'io_writeSetIdx':(row+1)%64,'io_writeWayIdx':2,'io_replaceSetIdx':row})
        step({'io_contextFlush':1,'io_readValid':1,'io_readSetIdx':17,'io_readWayMask_0':1,
              'io_writeValid':1,'io_writeSetIdx':42,'io_writeWayIdx':3})
        step({})
    return {'status':'PASS','checked_cycles':checked,'sets':64,'read_masks':16,'ways':4}


def commonhr_recovery_slot_cases(stream_factory):
    """Vary retirement position before a redirect/override, then stop/drain it."""
    cases=[]
    for count in range(1,17):
        for kind in ('redirect','override','redirect_over_override'):
            for busy in (False, True):
                stream=stream_factory(count+4, base=0xc000+count*0x100, stalls=False,
                                      positions=range(8), all_taken=True)
                # After count+3 cycles, exactly count blocks reached S3; the
                # remaining younger pipeline events provide a real busy edge.
                prefix=stream[:count+3] if busy else stream_factory(count,base=0xc000+count*0x100,
                                        stalls=False,positions=range(8),all_taken=True)
                trigger=dict(stream[count+3]) if busy else {}
                if kind!='override':
                    trigger.update(io_redirect_valid=1,io_redirect_meta_ghr=0x4d3,
                                   io_redirect_meta_bw=0x57,io_redirect_meta_imli=9,
                                   io_redirect_taken=1,io_redirect_attribute_branchType=1,
                                   io_redirect_cfiPc_addr=0xc007,io_redirect_target_addr=0xa000,
                                   io_s0_startPc_addr=0xa000)
                if kind!='redirect':
                    trigger.update(io_update_s3Override=1,io_update_taken=1,
                                   io_update_firstTakenBranchOH_0=1,io_update_attributes_0_branchType=1,
                                   io_update_firstTakenBranch_bits_attribute_branchType=1,
                                   io_update_startPc_addr=0xc000,io_update_target_addr=0xa000)
                cases.append((f'{count}_{kind}_{int(busy)}',[{'reset':1}]+prefix+[trigger,{},{}]))
    return cases


def check_ras_commit_slot_matrix(dut):
    """Train/pop compressed calls at every committed slot, including PopPush."""
    checks=0
    with dut.session() as session:
        def step(event):
            nonlocal checks
            before,after=session.step(event)
            checks+=1
            return before,after
        for slot in range(16):
            step({'reset':1});step({})
            last_meta=None
            for call in range(slot or 16):
                before=session.last[1]
                ptr=before['observe_tosw_value']
                flag=before['observe_tosw_flag']
                addr=0x6000+call*0x20
                step({'io_spec_fire':1,'io_spec_pushValid':1,'io_spec_pushAddr_addr':addr})
                step({});_,seeded=step({})
                assert seeded[f'observe_specQueue_{ptr}_retAddr_addr']==addr
                old=seeded['observe_nsp']
                last_meta={'io_commit_valid':1,'io_commit_metaSsp':old,
                           'io_commit_metaTosw_value':ptr,'io_commit_metaTosw_flag':flag}
                _,after=step(last_meta|{'io_commit_pushValid':1})
                assert after['observe_nsp']==(old+1)%16
                assert after[f'observe_commitStack_{(old+1)%16}_retAddr_addr']==addr
            assert session.last[1]['observe_nsp']==slot
            last_meta['io_commit_metaSsp']=slot
            for count in (1,2,3):
                _,after=step(last_meta|{'io_commit_pushValid':1})
                assert after['observe_nsp']==slot
                assert after[f'observe_commitStack_{slot}_ctr']==count
            for count in (2,1,0):
                _,after=step(last_meta|{'io_commit_popValid':1})
                assert after['observe_nsp']==slot
                assert after[f'observe_commitStack_{slot}_ctr']==count
            # Seed a different address while retaining this stack's current
            # pointer; this is the architectural PopPush (coroutine) case.
            _,after=step(last_meta|{'io_commit_pushValid':1})
            assert after[f'observe_commitStack_{slot}_ctr']==1
            previous=after
            ptr=previous['observe_tosw_value'];flag=previous['observe_tosw_flag']
            addr=0xe000+slot*0x20
            step({'io_spec_fire':1,'io_spec_pushValid':1,'io_spec_pushAddr_addr':addr})
            step({});_,seeded=step({})
            assert seeded[f'observe_specQueue_{ptr}_retAddr_addr']==addr
            _,after=step({'io_commit_valid':1,'io_commit_pushValid':1,'io_commit_popValid':1,
                          'io_commit_metaSsp':slot,'io_commit_metaTosw_value':ptr,'io_commit_metaTosw_flag':flag})
            assert after['observe_nsp']==(slot+1)%16
            assert after[f'observe_commitStack_{slot}_ctr']==0
            assert after[f'observe_commitStack_{(slot+1)%16}_retAddr_addr']==addr
        step({'reset':1});step({})
        _,after=step({'io_commit_valid':1,'io_commit_metaTosw_value':7})
        assert after['observe_bos_value']==6 and after['observe_bos_flag']==0
        assert after['observe_nsp']==0
    return {'status':'PASS','checked_cycles':checks,'slots':16,'counter_increment_and_decrement':True,'pop_push':True,'bos_catchup':True}


_WRITEBUFFER_FIELDS = {'setIdx':8, 'entry_tag':16,
    'entry_attribute_branchType':2, 'entry_attribute_rasAction':2,
    'entry_position':4, 'entry_targetCarry_value':2, 'entry_targetLowerBits':20}


def mbtb_writebuffer_observations():
    obs={}
    for row in range(4):
        obs[f'observe_victim_{row}']=(2,f'replacerWay_{row}')
        for slot in range(4):
            for kind in ('dirty','shadowValid'):
                obs[f'observe_{kind}_{row}_{slot}']=(1,f'{kind}_{row}_{slot}')
            for field,width in _WRITEBUFFER_FIELDS.items():
                obs[f'observe_entry_{row}_{slot}_{field}']=(width,f'entries_{row}_{slot}_{field}')
    return obs


def check_mbtb_writebuffer_matrix(dut):
    """Cross-port hits, clean/dirty updates and flush, with a full state model."""
    import itertools
    zero={field:0 for field in _WRITEBUFFER_FIELDS}
    entries=[[dict(zero) for _ in range(4)] for _ in range(4)]
    dirty=[[False]*4 for _ in range(4)]
    shadow=[[False]*4 for _ in range(4)]
    checked=0
    with dut.session() as session:
        def step(event):
            nonlocal entries,dirty,shadow,checked
            before,after=session.step(event)
            if event.get('reset'):
                entries=[[dict(zero) for _ in range(4)] for _ in range(4)]
                dirty=[[False]*4 for _ in range(4)]
                shadow=[[False]*4 for _ in range(4)]
            else:
                ne=[[dict(e) for e in row] for row in entries]
                nd=[list(row) for row in dirty];ns=[list(row) for row in shadow]
                for row in range(4):
                    present=any(dirty[row])
                    assert before[f'io_read_{row}_valid']==int(present)
                    if event.get(f'io_read_{row}_ready') and present:
                        slot=dirty[row].index(True)
                        for field,value in entries[row][slot].items():
                            assert before[f'io_read_{row}_bits_{field}']==value,(checked,row,slot,field)
                        nd[row][slot]=False
                for port in range(4):
                    if not event.get(f'io_write_{port}_valid'):continue
                    write={field:event.get(f'io_write_{port}_bits_{field}',0) for field in zero}
                    hits=[(r,s) for r in range(4) for s in range(4) if shadow[r][s]
                          and all(entries[r][s][f]==write[f] for f in ('setIdx','entry_tag','entry_position'))]
                    assert len(hits)<=1,('illegal duplicate hit',hits)
                    if hits:
                        row,slot=hits[0]
                        if dirty[row][slot] or entries[row][slot]!=write:
                            ne[row][slot]=write;ns[row][slot]=True;nd[row][slot]=True
                    else:
                        row=port
                        same=[s for s in range(4) if shadow[row][s] and entries[row][s]['setIdx']==write['setIdx']]
                        assert len(same)<=1
                        slot=same[0] if same else next((s for s in range(4) if not dirty[row][s]),before[f'observe_victim_{row}'])
                        ne[row][slot]=write;ns[row][slot]=True;nd[row][slot]=True
                if event.get('io_contextFlush'):
                    nd=[[False]*4 for _ in range(4)];ns=[[False]*4 for _ in range(4)]
                entries,dirty,shadow=ne,nd,ns
            for row in range(4):
                assert after[f'io_read_{row}_valid']==int(any(dirty[row]))
                for slot in range(4):
                    assert after[f'observe_dirty_{row}_{slot}']==int(dirty[row][slot]),(checked,event,row,slot,'dirty')
                    assert after[f'observe_shadowValid_{row}_{slot}']==int(shadow[row][slot]),(checked,event,row,slot,'shadow')
                    for field,value in entries[row][slot].items():
                        assert after[f'observe_entry_{row}_{slot}_{field}']==value,(checked,event,row,slot,field,value,after[f'observe_entry_{row}_{slot}_{field}'])
            checked+=1
        def write_event(port,entry):
            return {f'io_write_{port}_valid':1,**{f'io_write_{port}_bits_{f}':v for f,v in entry.items()}}
        def seed():
            step({'reset':1});step({})
            for slot in range(4):
                event={}
                for row in range(4):
                    entry={f:(row*31+slot*7+1)&((1<<w)-1) for f,w in _WRITEBUFFER_FIELDS.items()}
                    entry.update(setIdx=row*16+slot,entry_tag=0x100+row*16+slot)
                    event.update(write_event(row,entry))
                step(event)
        # Single writer: exercise every source-port to destination row and slot,
        # including a hit while draining and a clean hit with unchanged data.
        for row,slot,writer in itertools.product(range(4),repeat=3):
            seed()
            entry=dict(entries[row][slot]);entry['entry_targetLowerBits']^=0x55
            step(write_event(writer,entry))
            for _ in range(4):step({f'io_read_{row}_ready':1})
            step(write_event(writer,entry))
            entry=dict(entry);entry['entry_attribute_branchType']^=0x3
            step(write_event(writer,entry))
            step(write_event(writer,entry)|{f'io_read_{row}_ready':1})
            step(write_event(writer,entry)|{'io_contextFlush':1})
        # Concurrent hits: every target cell is visited with all combinations of
        # inactive/dirty-hit/clean-unchanged-hit/clean-changed-hit in other ports.
        # Target rows are distinct, so requests never duplicate a set/tag pair.
        for target_row,target_slot,rotation in itertools.product(range(4),repeat=3):
            for modes in itertools.product(range(4),repeat=4):
                seed()
                # Keep rows distinct while varying all source-port assignments.
                targets=[((target_row+p)%4,(target_slot+rotation*p)%4) for p in range(4)]
                targets=targets[rotation:]+targets[:rotation]
                for drain in range(4):
                    event={f'io_read_{r}_ready':1 for p,(r,s) in enumerate(targets) if modes[p]>=2 and drain<=s}
                    step(event)
                event={}
                for port,(row,slot) in enumerate(targets):
                    mode=modes[port]
                    if mode==0:continue
                    entry=dict(entries[row][slot])
                    if mode in (1,3):entry['entry_targetLowerBits']^=0x100+port
                    event.update(write_event(port,entry))
                step(event)
        step({'io_contextFlush':1});step({})
    return {'status':'PASS','checked_cycles':checked,'ports':4,'rows':4,'slots':4,
            'checks':'all entries, dirty/shadow bits, drain payload and valid each cycle'}


_TAGE_BUFFER_FIELDS={'setIdx':9,'entry_valid':1,'entry_tag':13,'entry_takenCtr_value':3}


def tage_writebuffer_observations():
    obs={}
    for row in range(2):
        obs[f'observe_victim_{row}']=(2,f'replacerWay_{row}')
        for slot in range(4):
            for kind in ('dirty','shadowValid'):
                obs[f'observe_{kind}_{row}_{slot}']=(1,f'{kind}_{row}_{slot}')
            for field,width in _TAGE_BUFFER_FIELDS.items():
                obs[f'observe_entry_{row}_{slot}_{field}']=(width,f'entries_{row}_{slot}_{field}')
    return obs


def check_tage_writebuffer_counters(dut):
    """All counter endpoints, cross-port saturation, clean and dirty hits."""
    import itertools
    zero={field:0 for field in _TAGE_BUFFER_FIELDS}
    entries=[[dict(zero) for _ in range(4)] for _ in range(2)]
    dirty=[[False]*4 for _ in range(2)];shadow=[[False]*4 for _ in range(2)]
    checked=0
    with dut.session() as session:
        def step(event):
            nonlocal entries,dirty,shadow,checked
            before,after=session.step(event)
            if event.get('reset'):
                entries=[[dict(zero) for _ in range(4)] for _ in range(2)]
                dirty=[[False]*4 for _ in range(2)];shadow=[[False]*4 for _ in range(2)]
            else:
                ne=[[dict(e) for e in row] for row in entries]
                nd=[list(row) for row in dirty];ns=[list(row) for row in shadow]
                for row in range(2):
                    assert before[f'io_read_{row}_valid']==int(any(dirty[row]))
                    if event.get(f'io_read_{row}_ready') and any(dirty[row]):
                        slot=dirty[row].index(True);nd[row][slot]=False
                        for field,value in entries[row][slot].items():
                            assert before[f'io_read_{row}_bits_{field}']==value
                for port in range(2):
                    if not event.get(f'io_write_{port}_valid'):continue
                    write={field:event.get(f'io_write_{port}_bits_{field}',0) for field in zero}
                    hits=[(r,s) for r in range(2) for s in range(4) if shadow[r][s]
                          and all(entries[r][s][f]==write[f] for f in ('setIdx','entry_tag'))]
                    assert len(hits)<=1
                    if hits:
                        row,slot=hits[0]
                        old=entries[row][slot]['entry_takenCtr_value']
                        write['entry_takenCtr_value']=min(7,old+1) if event.get(f'io_takenMask_{port}') else max(0,old-1)
                    else:
                        row=port
                        same=[s for s in range(4) if shadow[row][s] and entries[row][s]['setIdx']==write['setIdx']]
                        assert len(same)<=1
                        slot=same[0] if same else next((s for s in range(4) if not dirty[row][s]),before[f'observe_victim_{row}'])
                    ne[row][slot]=write;nd[row][slot]=True;ns[row][slot]=True
                if event.get('io_contextFlush'):
                    nd=[[False]*4 for _ in range(2)];ns=[[False]*4 for _ in range(2)]
                entries,dirty,shadow=ne,nd,ns
            for row in range(2):
                assert after[f'io_read_{row}_valid']==int(any(dirty[row]))
                for slot in range(4):
                    assert after[f'observe_dirty_{row}_{slot}']==int(dirty[row][slot]),(checked,event,row,slot,'dirty')
                    assert after[f'observe_shadowValid_{row}_{slot}']==int(shadow[row][slot])
                    for field,value in entries[row][slot].items():
                        assert after[f'observe_entry_{row}_{slot}_{field}']==value,(checked,event,row,slot,field,value,after[f'observe_entry_{row}_{slot}_{field}'])
            checked+=1
        def write_event(port,entry,taken=0):
            return {f'io_write_{port}_valid':1,f'io_takenMask_{port}':taken,
                    **{f'io_write_{port}_bits_{f}':v for f,v in entry.items()}}
        def seed(counter):
            step({'reset':1});step({})
            for slot in range(4):
                event={}
                for row in range(2):
                    event.update(write_event(row,dict(setIdx=row*16+slot,entry_valid=1,entry_tag=0x100+row*16+slot,entry_takenCtr_value=counter)))
                step(event)
        for row,slot,writer in itertools.product(range(2),range(4),range(2)):
            seed(0)
            for taken in [0]*2+[1]*9+[0]*9:
                step(write_event(writer,entries[row][slot],taken))
            for _ in range(4):step({f'io_read_{row}_ready':1})
            step(write_event(writer,entries[row][slot],0))
            step(write_event(writer,entries[row][slot],1)|{f'io_read_{row}_ready':1})
        for rotation,slot,endpoint,mode0,mode1 in itertools.product(range(2),range(4),(0,7),range(4),range(4)):
            seed(endpoint)
            targets=[(rotation,slot),(1-rotation,(slot+1)%4)]
            modes=[mode0,mode1]
            for drain in range(4):step({f'io_read_{r}_ready':1 for p,(r,s) in enumerate(targets) if modes[p]>=2 and drain<=s})
            event={}
            for port,(row,s) in enumerate(targets):
                if modes[port]:event.update(write_event(port,entries[row][s],int(endpoint==7)))
            step(event)
        step({'io_contextFlush':1});step({})
    return {'status':'PASS','checked_cycles':checked,'ports':2,'slots':4,'counter_values':8,'saturation_endpoints':[0,7]}


def check_ubtb_production_flush(dut):
    """Exercise the exact production uBTB; contextFlush implies bpuFlushing."""
    checked=0
    with dut.session() as session:
        def step(event):
            nonlocal checked
            assert not event.get('io_contextFlush') or event.get('io_bpuFlushing')
            before,after=session.step(event)
            fields={k:v for k,v in after.items() if k.startswith('observe_entries_')}
            assert len(fields)==32*6
            if event.get('reset') or event.get('io_contextFlush') or event.get('io_bpuFlushing'):
                assert not any(fields.values()),(checked,event,'entries not empty')
                assert after['io_prediction_bits_taken']==0
            if event.get('io_bpuFlushing'):
                assert before['observe_t0_fire']==before['observe_t1_fire']==0
            checked+=1
            return before,after
        def train(index,epoch):
            return {'io_enable':1,'io_fastTrain_valid':1,
              'io_fastTrain_bits_startPc_addr':0x1000+index*32,
              'io_fastTrain_bits_finalPrediction_cfiPosition':index%31+1,
              'io_fastTrain_bits_finalPrediction_target_addr':0x8000+epoch*0x10000+index*32,
              'io_fastTrain_bits_finalPrediction_attribute_branchType':1,
              'io_fastTrain_bits_finalPrediction_attribute_rasAction':1+index%2,
              'io_fastTrain_bits_finalPrediction_taken':1}
        step({'reset':1});step({'io_enable':1})
        for epoch in range(3):
            for index in range(32):step(train(index,epoch));step({'io_enable':1})
            for index in range(32):
                _,after=step({'io_enable':1,'io_stageCtrl_s0_fire':1,'io_stageCtrl_s1_fire':1,'io_startPc_addr':0x1000+index*32})
                expected={'taken':1,'cfiPosition':index%31+1,'target_addr':0x8000+epoch*0x10000+index*32,
                          'attribute_branchType':1,'attribute_rasAction':1+index%2}
                for field,value in expected.items():
                    assert after['io_prediction_bits_'+field]==value,(epoch,index,field,value,after['io_prediction_bits_'+field])
            # Back-to-back trains exercise forwarding through every useful
            # counter state. A mismatch at counter zero replaces with strong 3.
            counter=3
            # Stop the decrement stream at 1: usefulCnt=0 invalidates an entry,
            # so a later nonforwarded train would allocate rather than increment.
            for taken in (0,1):
                for beat in range(6 if taken == 0 else 8):
                    _,after=step(train(0,epoch)|{'io_fastTrain_bits_finalPrediction_taken':taken})
                    if beat:
                        counter=min(3,counter+1) if taken else (3 if counter==0 else counter-1)
                    matching=[slot for slot in range(32) if after[f'observe_entries_{slot}_tag']==0x1000]
                    assert len(matching)==1
                    assert after[f'observe_entries_{matching[0]}_usefulCnt_value']==counter,(taken,beat,counter)
                _,after=step({'io_enable':1})
                counter=min(3,counter+1) if taken else (3 if counter==0 else counter-1)
                assert after[f'observe_entries_{matching[0]}_usefulCnt_value']==counter

            _,last=step(train(0,epoch)|{'io_contextFlush':1,'io_bpuFlushing':1,'io_stageCtrl_s0_fire':1,'io_stageCtrl_s1_fire':1,'io_startPc_addr':0x1000})
            assert last['io_resetDone']==0
            for index in range(16):step(train(index,epoch)|{'io_bpuFlushing':1,'io_stageCtrl_s0_fire':1,'io_stageCtrl_s1_fire':1})
            step({'io_enable':1});step({'io_enable':1})
        step(train(64,0));step(train(64,0));_,after=step({'io_enable':1})
        matching=[slot for slot in range(32) if after[f'observe_entries_{slot}_tag']==0x1800]
        assert len(matching)==1 and after[f'observe_entries_{matching[0]}_usefulCnt_value']==3
        step({'io_contextFlush':1,'io_bpuFlushing':1});step({'io_enable':1})
    return {'status':'PASS','checked_cycles':checked,'exact_production_microbtb':True,'lookup_entries':32,'epochs':3,'legal_flush_contract':True}
