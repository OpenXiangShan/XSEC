"""VCS testbench around the caller-selected, unchanged production XSTop RTL.

Only the external AXI memory/peripheral responder is behavioral. Instructions
execute in the real core; no force, internal drive, or Python ROB model is used.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
from .bpu_rtl_dut import module_ports


def generate(directory: Path, build: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    ports = module_ports('XSTop', build)
    declarations = []
    initialization = []
    for direction, width, name in ports:
        declarations.append(f"{'reg' if direction == 'input' else 'wire'} [{width-1}:0] {name};")
        if direction == 'input': initialization.append(f'{name} = 0;')
    connections = ',\n'.join(f'.{name}({name})' for _,_,name in ports)
    text = '`timescale 1ns/1ps\nmodule FenceTimeSystem;\n' + '\n'.join(declarations)
    text += '\nXSTop dut(\n'+connections+');\n'
    text += '''
reg [31:0] program_words [0:16383];
reg [7:0] ram [0:1048575];
string image;
integer i, cycle, max_cycles, read_latency, write_latency;
reg [63:0] address;
initial begin
'''+ '\n'.join(initialization)+'''
    for(i=0;i<16384;i=i+1) program_words[i]=32'h00000013;
    for(i=0;i<1048576;i=i+1) ram[i]=0;
    if (!$value$plusargs("PROGRAM=%s", image)) $fatal(1,"PROGRAM missing");
    $readmemh(image, program_words);
    for(i=0;i<16384;i=i+1) begin
        ram[4*i]=program_words[i][7:0]; ram[4*i+1]=program_words[i][15:8];
        ram[4*i+2]=program_words[i][23:16]; ram[4*i+3]=program_words[i][31:24];
    end
    io_pll0_lock=1;
    io_systemjtag_reset=1; io_systemjtag_jtag_TMS=1;
    io_riscv_rst_vec_0=48'h80000000;
    io_traceCoreInterface_0_fromEncoder_enable=1;
    io_reset=1;
    cycle=0;
    max_cycles=30000;
    read_latency=0; write_latency=0;
    if ($value$plusargs("READ_LATENCY=%d",read_latency)) begin end
    if ($value$plusargs("WRITE_LATENCY=%d",write_latency)) begin end
    if ($value$plusargs("MAX_CYCLES=%d",max_cycles)) begin end
    repeat(100) @(negedge io_clock);
    io_reset=0;
end
always #5 io_clock=~io_clock;
always #50 io_rtc_clock=~io_rtc_clock;
function automatic [7:0] read_byte(input [63:0] addr);
    if(addr>=64'h80000000 && addr<64'h80100000) read_byte=ram[addr-64'h80000000];
    else read_byte=0;
endfunction
'''
    for bus, bits, idwidth in [('memory',256,14),('peripheral',64,2)]:
        n=bits//8
        text+=f'''
reg {bus}_reading=0, {bus}_writing=0;
integer {bus}_read_delay=0, {bus}_write_delay=0;
reg {bus}_write_pending=0;
reg [47:0] {bus}_read_addr=0, {bus}_write_addr=0;
reg [7:0] {bus}_read_left=0;
reg [2:0] {bus}_read_size=0, {bus}_write_size=0;
reg [{idwidth-1}:0] {bus}_read_id=0, {bus}_write_id=0;
integer {bus}_byte;
always @* begin
    {bus}_arready=!{bus}_reading;
    {bus}_rvalid={bus}_reading && {bus}_read_delay==0;
    {bus}_rid={bus}_read_id;
    {bus}_rresp=0;
    {bus}_rlast=({bus}_read_left==0);
    for(integer b=0;b<{n};b=b+1)
        {bus}_rdata[b*8 +: 8]=read_byte(({{16'b0,{bus}_read_addr}} & ~64'd{n-1})+b);
    {bus}_awready=!{bus}_writing && !{bus}_bvalid && !{bus}_write_pending;
    {bus}_wready={bus}_writing;
    {bus}_bresp=0;
    {bus}_bid={bus}_write_id;
end
always @(posedge io_clock) begin
    if(io_reset) begin
        {bus}_reading<=0; {bus}_writing<=0; {bus}_bvalid<=0; {bus}_write_pending<=0;
    end else begin
        if({bus}_read_delay>0) {bus}_read_delay<={bus}_read_delay-1;
        if({bus}_write_pending) begin
            if({bus}_write_delay>0) {bus}_write_delay<={bus}_write_delay-1;
            else begin {bus}_write_pending<=0; {bus}_bvalid<=1; end
        end
        if({bus}_arvalid && {bus}_arready) begin
            {bus}_reading<=1; {bus}_read_addr<={bus}_araddr; {bus}_read_delay<=read_latency;
            {bus}_read_left<={bus}_arlen; {bus}_read_size<={bus}_arsize;
            {bus}_read_id<={bus}_arid;
            $display("AXI_READ {bus} %h %d %d",{bus}_araddr,{bus}_arlen,{bus}_arsize);
        end
        if({bus}_rvalid && {bus}_rready) begin
            if({bus}_read_left==0) {bus}_reading<=0;
            else begin {bus}_read_left<={bus}_read_left-1; {bus}_read_addr<={bus}_read_addr+(1<<{bus}_read_size); end
        end
        if({bus}_awvalid && {bus}_awready) begin
            {bus}_writing<=1; {bus}_write_addr<={bus}_awaddr;
            {bus}_write_size<={bus}_awsize; {bus}_write_id<={bus}_awid;
        end
        if({bus}_wvalid && {bus}_wready) begin
            for({bus}_byte=0;{bus}_byte<{n};{bus}_byte={bus}_byte+1) begin
                if({bus}_wstrb[{bus}_byte]) begin
                    address=({{16'b0,{bus}_write_addr}} & ~64'd{n-1})+{bus}_byte;
                    if(address>=64'h80000000 && address<64'h80100000)
                        ram[address-64'h80000000]<={bus}_wdata[{bus}_byte*8 +: 8];
                end
            end
            if({bus}_wlast) begin {bus}_writing<=0; {bus}_write_pending<=1; {bus}_write_delay<=write_latency; end
            else {bus}_write_addr<={bus}_write_addr+(1<<{bus}_write_size);
        end
        if({bus}_bvalid && {bus}_bready) {bus}_bvalid<=0;
    end
end
'''
    core='dut.core_with_l2.core'
    fe=core+'.frontend'
    be=core+'.backend'
    rob=be+'.inner_ctrlBlock.rob'
    fence=be+'.inner_intRegion.intExuBlock.exuALU0_AluCsrFence.Fence'
    fc=fe+'.inner_bpu.fc'
    # Read-only hierarchical references preserve actual production connections.
    signals={'fu_req':be+'.io_fenceio_bpuFlush','fencei':be+'.io_fenceio_fencei',
             'fu_state':fence+'.state','fu_valid':fence+'.io_in_valid',
             'fu_op':fence+'.io_in_bits_ctrl_fuOpType','fu_imm':fence+'.io_in_bits_data_imm',
             'fu_done':fence+'.io_out_valid','sb_empty':be+'.io_fenceio_sbuffer_sbIsEmpty',
             'flush_sb':be+'.io_fenceio_sbuffer_flushSb',
             'phase1':fe+'.inner_bpu.io_flush','state':fc+'.flushState',
             'context':fc+'.io_contextFlush','flushing':fc+'.io_bpuFlushing',
             'redirect':be+'.io_frontend_toFtq_redirect_valid',
             'target':be+'.io_frontend_toFtq_redirect_bits_target',
             'rob_flush':rob+'.io_flushOut_valid','rob_level':rob+'.io_flushOut_bits_level'}
    signals.update(priv='io_traceCoreInterface_0_toEncoder_priv',
                   rob_empty=rob+'.io_enq_isEmpty',
                   fu_robidx=fence+'.io_in_bits_ctrl_robIdx_value',
                   fu_out_robidx=fence+'.io_out_bits_ctrl_robIdx_value',
                   mask=fc+'.io_activeFlushMask', reset_done=fc+'.io_resetDone',
                   icache_fencei=fe+'.inner_icache.io_fencei',
                   rob_head=rob+'.io_commits_robIdx_0_value',
                   rob_is_commit=rob+'.io_commits_isCommit')
    signals['rob_enq_count'] = '$countones({' + ','.join(rob+f'.io_enq_req_{i}_valid' for i in range(8)) + '})'
    signals['rob_commit_count'] = '$countones({' + ','.join(rob+f'.io_commits_commitValid_{i}' for i in range(8)) + '})'
    signals['icache_valid_count'] = '$countones({' + ','.join(fe+f'.inner_icache.metaArray.banks_{b}.validArray_{i}' for b in range(2) for i in range(128)) + '})'
    signals['mshr_valid_count'] = '$countones({' + ','.join(fe+f'.inner_icache.missUnit.allMshr_{i}.valid' for i in range(14)) + '})'
    signals['mshr_fencei_count'] = '$countones({' + ','.join(fe+f'.inner_icache.missUnit.allMshr_{i}.fencei' for i in range(14)) + '})'
    for name,expr in signals.items():
        text+=f'wire [63:0] observe_{name}={expr};\n'
    fmt=' '.join(k+'=%h' for k in signals)
    args=','.join('observe_'+k for k in signals)
    text+='''
always @(negedge io_clock) begin
    if(!io_reset) begin
        cycle=cycle+1;
'''+f'        $display("CORE_SAMPLE cycle=%d {fmt}",cycle,{args});\n'+'''
        if(io_traceCoreInterface_0_toEncoder_valid)
            $display("CORE_RETIRE %d %h %h %h",cycle,io_traceCoreInterface_0_toEncoder_valid,
              io_traceCoreInterface_0_toEncoder_iaddr,io_traceCoreInterface_0_toEncoder_iretire);
        if(cycle>=max_cycles) begin $display("CORE_FINISHED"); $finish; end
    end
end
endmodule
'''
    path=directory/'FenceTimeSystem.sv';path.write_text(text)
    return path


def compile_core(directory: Path, build: Path):
    harness=generate(directory,build)
    rtl=(build/'rtl').resolve()
    vcs=Path(os.environ['VCS_HOME'])/'bin/vcs'
    coverage=directory/'template.vdb'
    hier=directory/'coverage_hierarchy.cfg'
    hier.write_text('+module DecodeUnit\n+module Fence\n+module Rename\n+module Dispatch\n+module Rob\n+module Frontend\n+module BpuFlushCtrl\n')
    command=['/bin/bash',str(vcs),'-full64','-sverilog','-top','FenceTimeSystem',
             '-timescale=1ns/1ps','+vcs+initreg+random','-assert','enable_diag',
             '-y',str(rtl),'+libext+.sv+.v',str(rtl/'XSTop.sv'),str(harness),
             '-o',str(directory/'simv'),'-Mdir='+str(directory/'csrc'),
             '-cm','line','-cm_hier',str(hier),'-cm_dir',str(coverage)]
    if os.getenv('TB_FENCETIME_SYSTEM_CACHE'):
        command += ['-Mlib='+os.environ['TB_FENCETIME_SYSTEM_CACHE']]
    (directory/'build_command.json').write_text(json.dumps(command,indent=2)+'\n')
    environment=dict(os.environ);environment.pop('LD_PRELOAD',None)
    with (directory/'build.log').open('w') as log:
        result=subprocess.run(command,cwd=directory,env=environment,stdout=log,stderr=subprocess.STDOUT,timeout=7200)
    if result.returncode: raise RuntimeError(f'Core VCS compilation failed: {directory/"build.log"}')
    return directory/'simv'


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--build',type=Path,required=True);args=parser.parse_args()
    print(compile_core(args.directory.resolve(),args.build.resolve()))


def read_trace(path):
    """Read the values sampled by SV at each real core clock, rejecting X/Z."""
    import re
    samples, retired = [], []
    text = Path(path).read_text(errors='replace')
    if 'CORE_FINISHED' not in text or re.search(r'(?im)^\s*(Fatal|Error)(?:[-:]|\s)', text):
        raise AssertionError('Native core simulation did not finish cleanly: '+str(path))
    for line in text.splitlines():
        if line.startswith('CORE_SAMPLE'):
            cycle = int(re.search(r'cycle=\s*(\d+)', line)[1])
            row = {'cycle': cycle}
            for name, value in re.findall(r'(\w+)=([0-9a-fxz]+)', line):
                if name == 'cycle': continue
                assert not any(c in value for c in 'xz'), (cycle,name,value)
                row[name] = int(value,16)
            samples.append(row)
        elif line.startswith('CORE_RETIRE'):
            parts=line.split()
            retired.append({'cycle':int(parts[1]),'valid':int(parts[2],16),
                            'iaddr':int(parts[3],16),'iretire':int(parts[4],16)})
    assert samples and all(b['cycle']==a['cycle']+1 for a,b in zip(samples,samples[1:]))
    return samples, retired


def check_matrix(samples, retired, program, privilege):
    """Semantic checks use native events and the assembled program's symbols."""
    accepts=[s for s in samples if s['fu_state']==0 and s['fu_valid'] and s['fu_op']==0x15]
    assert [s['fu_imm'] for s in accepts]==list(range(16)), 'not all instructions reached the real Fence FU'
    by_cycle={s['cycle']:s for s in samples}
    findings=[]
    for index,start in enumerate(accepts):
        flags=start['fu_imm'];cycle=start['cycle']
        end=accepts[index+1]['cycle'] if index+1<len(accepts) else samples[-1]['cycle']+1
        segment=[s for s in samples if cycle<=s['cycle']<end]
        assert start['priv']=={'M':3,'S':1,'U':0}[privilege], ('privilege',privilege,start)
        assert start['fu_robidx']==start['rob_head'], 'Fence issued before older ROB instructions drained'
        done=by_cycle[cycle+1]
        assert done['fu_state']==6 and done['fu_done']==1
        assert done['fu_req']==int(bool(flags&14))
        assert done['fu_out_robidx']==start['fu_robidx']
        assert not done['fencei'] and not done['flush_sb']
        assert not any(s['icache_fencei'] for s in segment)
        target=program['symbols'][f'after_{flags}']
        redirect=next((s for s in segment if s['redirect'] and s['target']==target),None)
        assert redirect is not None, ('ROB sequential next PC',flags,hex(target))
        flushes=[s for s in segment if s['rob_flush']]
        assert len(flushes)==1 and flushes[0]['rob_level']==0, ('flushAfter',flags,flushes)
        assert cycle<flushes[0]['cycle']<=redirect['cycle']
        until_commit=[s for s in segment if s['cycle']<flushes[0]['cycle']]
        assert not any(s['rob_enq_count'] for s in until_commit), 'younger instructions entered ROB across barrier'
        contexts=[s for s in segment if s['context']]
        assert len(contexts)==int(bool(flags&14)), ('phase2',flags,len(contexts))
        observed={'flags':flags,'accept_cycle':cycle,'redirect_cycle':redirect['cycle'],
                  'redirect_target':target,'privilege':start['priv']}
        if contexts:
            context=contexts[0]
            assert context['cycle']>redirect['cycle']
            release=next(s for s in segment if s['cycle']>context['cycle'] and not s['flushing'])
            length=release['cycle']-context['cycle']
            assert length>=257, ('minimum window',length)
            progressing=[r for r in retired if context['cycle']<=r['cycle']<release['cycle'] and r['valid'] and r['iretire']]
            assert progressing, 'actual core retirement did not progress during protection window'
            assert release['state'] in (0,3)
            observed.update(context_cycle=context['cycle'],window_cycles=length,
                            retire_events_during_window=len(progressing),mask=context['mask'])
        findings.append(observed)
    return findings


def write_observation_vcd(samples,path):
    """Lossless VCD of sampled monitor values; raw native log is retained too."""
    names=[n for n in samples[0] if n!='cycle']
    with Path(path).open('w') as stream:
        stream.write('$comment Converted from native VCS CORE_SAMPLE; one observation per clock cycle. $end\n$timescale 1ns $end\n$scope module sampled_core $end\n')
        for i,name in enumerate(names):stream.write(f'$var wire 64 v{i} {name} $end\n')
        stream.write('$upscope $end\n$enddefinitions $end\n')
        for row in samples:
            stream.write(f'#{row["cycle"]*10}\n')
            for i,name in enumerate(names):stream.write(f'b{row[name]:064b} v{i}\n')


def run_core_program(directory, program_hex, *, max_cycles=22000, read_latency=0, write_latency=0):
    """Run the native binary and retain its program, stdout, VDB and sampled VCD."""
    import hashlib
    import shutil
    import uuid
    from . import module_run_evidence as evidence
    directory=Path(directory).resolve();directory.mkdir(parents=True,exist_ok=True)
    build=Path(os.environ['TB_FENCETIME_SYSTEM_BUILD']).resolve()
    rtl_build=Path(os.environ['TB_FENCETIME_RTL_BUILD_ROOT']).resolve()
    root=evidence.run_root()
    assert root is not None and directory.is_relative_to(root)
    rtl=(rtl_build/'rtl').resolve()
    binary=build/'simv';harness=build/'FenceTimeSystem.sv'
    assert binary.is_file() and harness.is_file()
    build_command=json.loads((build/'build_command.json').read_text())
    assert str(rtl) in build_command and str(rtl/'XSTop.sv') in build_command
    waveform=directory/'core_samples.vcd';coverage=directory/'core.vdb'
    shutil.copytree(build/'template.vdb',coverage)
    command=[str(binary),'+vcs+initreg+0','+PROGRAM='+str(Path(program_hex).resolve()),
             '+MAX_CYCLES='+str(max_cycles),'+READ_LATENCY='+str(read_latency),
             '+WRITE_LATENCY='+str(write_latency),'-cm','line','-cm_dir',str(coverage),'-cm_name','core_ut']
    (directory/'command.json').write_text(json.dumps(command,indent=2)+'\n')
    interface=directory/'interface.json'
    evidence.write_json(interface,{'module':'XSTop','simulator':'vcs','rtl_root':str(rtl),
                                  'source_root':os.environ['TB_FENCETIME_SOURCE_ROOT'],
                                  'scope':'Real XSTop instruction execution with external AXI memory only'})
    identity={'module':'XSTop','simulator':'vcs','rtl_root':str(rtl),
              'source_root':os.environ['TB_FENCETIME_SOURCE_ROOT'],
              'rtl_sha256':{p.name:evidence.digest(p) for p in sorted(rtl.iterdir()) if p.suffix in ('.sv','.v')},
              'runtime_sha256':{str(p):evidence.digest(p) for p in [binary,harness,build/'build_command.json',build/'simv.daidir']}}
    key=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    binding=root/'proof/builds'/f'{key}.json';evidence.write_json(binding,identity)
    log=directory/'simulation.log'
    environment=dict(os.environ);environment.pop('LD_PRELOAD',None)
    with log.open('w') as stream:
        result=subprocess.run(command,stdout=stream,stderr=subprocess.STDOUT,env=environment,timeout=1200)
    prefix=directory/'run_0001'
    evidence.write_json(directory/'stimulus_0001.json',{'schema':'native-core-program-stimulus/v1',
         'program_hex':str(program_hex),'program_sha256':evidence.digest(program_hex),'command':command,
         'axi_responder_source':str(harness),'axi_responder_sha256':evidence.digest(harness)})
    evidence.write_json(prefix.with_suffix('.exit.json'),{'returncode':result.returncode,'timed_out':False})
    assert result.returncode==0,log
    samples,retired=read_trace(log)
    out=directory/'samples_0001.jsonl'
    with out.open('w') as stream:
        for row in samples:stream.write(json.dumps(row)+'\n')
    write_observation_vcd(samples,waveform)
    evidence.write_json(prefix.with_suffix('.artifacts.json'),{'native_log':str(log),'native_log_sha256':evidence.digest(log),
       'retired':retired,'waveform_origin':'Lossless conversion of the native sampled values; not an FSDB dump'})
    files={'stimulus':directory/'stimulus_0001.json','samples':out,'exit':prefix.with_suffix('.exit.json'),
           'artifacts':prefix.with_suffix('.artifacts.json'),'coverage':coverage,'waveform':waveform,
           'native_log':log,'program':Path(program_hex)}
    evidence.write_json(root/'proof/simulations'/f'{uuid.uuid4().hex}.json',{
         'schema':'module-simulation-evidence/v1','kind':'system','run_id':root.name,
         'testcase':evidence._CURRENT_TEST,'fixture_id':None,'module':'XSTop','status':'PASS',
         'build':evidence._reference(binding),'interface':evidence._reference(interface),
         'files':{k:evidence._reference(p) for k,p in files.items()},'errors':[]})
    return samples,retired


def build_matrix_program(directory, privilege):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    lines=['.option norvc','.section .text','.global _start','_start:',
           'la t0, trap','csrw mtvec, t0',
           'li t0, -1','csrw pmpaddr0, t0','li t0, 0x1f','csrw pmpcfg0, t0',
           'li t0, 7','csrw mcounteren, t0','csrw scounteren, t0',
           'li t0, 0x1ff','csrw 0x5c0, t0']
    if privilege!='M':
        lines+=['la t0, body','csrw mepc, t0','li t0, 0x1800','csrc mstatus, t0']
        if privilege=='S':lines+=['li t0, 0x800','csrs mstatus, t0']
        lines+=['mret']
    lines+=['body:','li s0, 0']
    for flags in range(16):
        lines += [f'phase_{flags}:','li t0, 16',f'train_{flags}:','addi t0,t0,-1',f'bnez t0,train_{flags}',
                  f'fence_{flags}:',f'.word 0x{0x300f|(flags<<20):08x}',
                  f'after_{flags}:','addi s0,s0,1','rdcycle t0','addi t0,t0,600',
                  f'wait_{flags}:','rdcycle t1',f'bltu t1,t0,wait_{flags}']
    lines+=['success:','jal zero, success','trap:','csrr s1,mcause','csrr s2,mepc','failure:','jal zero,failure']
    source=directory/'matrix.S';source.write_text('\n'.join(lines)+'\n')
    obj=directory/'matrix.o';elf=directory/'matrix.elf';binary=directory/'matrix.bin'
    commands=[['riscv64-linux-gnu-as','-march=rv64g','-mabi=lp64','-o',str(obj),str(source)],
              ['riscv64-linux-gnu-ld','-Ttext=0x80000000','-o',str(elf),str(obj)],
              ['riscv64-linux-gnu-objcopy','-O','binary',str(elf),str(binary)]]
    for cmd in commands:subprocess.run(cmd,check=True)
    data=binary.read_bytes();hexfile=directory/'matrix.hex'
    hexfile.write_text('\n'.join(f'{int.from_bytes(data[i:i+4],"little"):08x}' for i in range(0,len(data),4))+'\n')
    symbols={}
    for line in subprocess.check_output(['riscv64-linux-gnu-nm','-n',str(elf)],text=True).splitlines():
        parts=line.split()
        if len(parts)==3:symbols[parts[2]]=int(parts[0],16)
    (directory/'program.json').write_text(json.dumps({'privilege':privilege,'commands':commands,'symbols':symbols,'bytes':len(data)},indent=2)+'\n')
    return hexfile, json.loads((directory/'program.json').read_text())


def build_memory_program(directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    text='''.option norvc
.section .text
.global _start
_start:
    la t0, trap
    csrw mtvec, t0
    li t0, 0x1ff
    csrw 0x5c0, t0
    li t0, 0x80010000
    li t1, 64
stores:
    sd t1, 0(t0)
    addi t0,t0,64
    addi t1,t1,-1
    bnez t1,stores
    .balign 64
    .rept 15
    nop
    .endr
fence_time:
    .word 0x0020300f
fence_time_next:
    addi s0,zero,1
fence_i:
    fence.i
fence_i_next:
    addi s0,s0,1
success:
    jal zero,success
trap:
    csrr s1,mcause
    csrr s2,mepc
failure:
    jal zero,failure
'''
    source=directory/'memory.S';source.write_text(text)
    commands=[['riscv64-linux-gnu-as','-march=rv64g','-mabi=lp64','-o',str(directory/'memory.o'),str(source)],
              ['riscv64-linux-gnu-ld','-Ttext=0x80000000','-o',str(directory/'memory.elf'),str(directory/'memory.o')],
              ['riscv64-linux-gnu-objcopy','-O','binary',str(directory/'memory.elf'),str(directory/'memory.bin')]]
    for command in commands:subprocess.run(command,check=True)
    data=(directory/'memory.bin').read_bytes();image=directory/'memory.hex'
    image.write_text('\n'.join(f'{int.from_bytes(data[i:i+4],"little"):08x}' for i in range(0,len(data),4))+'\n')
    symbols={}
    for line in subprocess.check_output(['riscv64-linux-gnu-nm','-n',str(directory/'memory.elf')],text=True).splitlines():
        parts=line.split()
        if len(parts)==3:symbols[parts[2]]=int(parts[0],16)
    program={'commands':commands,'symbols':symbols};(directory/'program.json').write_text(json.dumps(program,indent=2)+'\n')
    return image,program


def check_memory_case(samples, program):
    accepted=[s for s in samples if s['fu_state']==0 and s['fu_valid'] and s['fu_op']==21]
    assert len(accepted)==1
    start=accepted[0];after=next(s for s in samples if s['cycle']==start['cycle']+1)
    assert start['sb_empty']==0, 'real store buffer/uncache nonempty precondition not reached'
    assert after['fu_state']==6 and after['fu_done'] and after['fu_req']
    assert not after['sb_empty'] and not after['flush_sb'] and not after['fencei']
    assert start['icache_valid_count']>0, 'ICache valid-line precondition missing'
    assert start['mshr_valid_count']>0, 'inflight ICache MSHR precondition missing'
    around=[s for s in samples if start['cycle']<=s['cycle']<=start['cycle']+2]
    # MSHR fencei is sticky history until the next allocation, including inactive entries.
    # Reject a new fencei effect; existing history need not be zero.
    assert all(not s['icache_fencei'] and s['mshr_fencei_count']<=start['mshr_fencei_count'] for s in around)
    assert all(s['icache_valid_count']>=start['icache_valid_count'] for s in around)
    fencei_start=next(s for s in samples if s['fu_state']==0 and s['fu_valid'] and s['fu_op']==18)
    wait=[s for s in samples if s['cycle']>fencei_start['cycle'] and s['fu_state']==1]
    assert any(not s['sb_empty'] and s['flush_sb'] for s in wait), 'FENCE.I real nonempty wait not exercised'
    complete=next(s for s in samples if s['cycle']>fencei_start['cycle'] and s['fencei'])
    assert complete['sb_empty'] and complete['fu_done']
    assert any(s['redirect'] and s['target']==program['symbols']['fence_time_next'] for s in samples)
    assert any(s['redirect'] and s['target']==program['symbols']['fence_i_next'] for s in samples)
    return {'fencetime_cycle':start['cycle'],'nonempty':True,'icache_valid_count':start['icache_valid_count'],
            'mshr_valid_count':start['mshr_valid_count'],'fencei_wait_cycles':len(wait),
            'fencei_done_cycle':complete['cycle']}
