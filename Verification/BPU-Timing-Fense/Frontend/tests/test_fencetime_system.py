"""Actual XSTop instruction execution supplements component and boundary UTs."""
from __future__ import annotations
import json
import os
from pathlib import Path
import pytest
from env.bpu_fencetime import annotate
from env.fencetime_system import build_matrix_program, run_core_program, check_matrix

_REAL_CORE=os.getenv('TB_ENABLE_DUT_TESTS')=='1' and os.getenv('TB_FRONTEND_SIM')=='vcs'


@pytest.mark.skipif(not _REAL_CORE, reason='real enabled XSTop VCS execution required')
@pytest.mark.function_points('FTIME-05','FTIME-06','FTIME-07','FTIME-08','FTIME-09',
                            'FTIME-11','FTIME-12','FTIME-13','FTIME-14',
                            'FTIME-20','FTIME-21','FTIME-22','FTIME-23','FTIME-24',
                            'FTIME-25','FTIME-26','FTIME-28','FTIME-29','FTIME-32',
                            'FTIME-33','FTIME-34','FTIME-36','FTIME-37','FTIME-39')
@pytest.mark.parametrize('privilege',['M','S','U'])
def test_fencetime_system_flags_redirect_and_window(tmp_path,request,privilege):
    annotate(request,'system_core_rtl')
    directory=tmp_path/'core'
    image,program=build_matrix_program(directory,privilege)
    samples,retired=run_core_program(directory,image)
    findings=check_matrix(samples,retired,program,privilege)
    (directory/'semantic_result.json').write_text(json.dumps({'status':'PASS','privilege':privilege,
                'flags':findings,'scope':'real Decode/Issue/Fence/ROB/XSCore/Frontend/BPU'},indent=2)+'\n')


@pytest.mark.skipif(not _REAL_CORE, reason='real enabled XSTop VCS execution required')
@pytest.mark.function_points('FTIME-18','FTIME-19','FTIME-31')
def test_fencetime_system_nonempty_memory_and_icache(tmp_path,request):
    from env.fencetime_system import build_memory_program,check_memory_case
    annotate(request,'system_core_rtl')
    directory=tmp_path/'core'
    image,program=build_memory_program(directory)
    samples,_=run_core_program(directory,image,max_cycles=40000,read_latency=200,write_latency=800)
    findings=check_memory_case(samples,program)
    (directory/'semantic_result.json').write_text(json.dumps({'status':'PASS','events':findings},indent=2)+'\n')
