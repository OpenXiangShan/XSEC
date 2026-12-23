"""Native coverage parser checks, including multiple blocks on a source line."""
from pathlib import Path
from ucagent_delta.vcs_coverage import read_line_points, summarize, changed_lines
from env.module_run_evidence import digest


def test_vcs_points_merge_instances_and_preserve_missed_block(tmp_path):
    rtl=tmp_path/'rtl';rtl.mkdir();source=rtl/'Tiny.sv';source.write_text('first\nsecond\nthird\n')
    baseline=tmp_path/'base';baseline.mkdir();(baseline/'Tiny.sv').write_text('first\nold\nthird\n')
    db=tmp_path/'Tiny.vdb/snps/coverage/db'
    def put(rel,text):
        p=db/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
    put('auxiliary/verilog.sourceinfo.xml',f'<srcinfo name="{rtl}"><fileinfo id="0" name="Tiny.sv"/></srcinfo>')
    put('design/verilog.design.xml','<design><srcdef id="1"><srcinst id="1" name="a" pid="-1"/><srcinst id="2" name="b" pid="-1"/></srcdef></design>')
    put('shape/line.verilog.shape.xml','<line><linedef id="1"><lineshape><linebb index="0"><linestmt file_id="0" line_num="1"/></linebb><linebb index="1"><linestmt file_id="0" line_num="2"/></linebb><linebb index="2"><linestmt file_id="0" line_num="2"/></linebb><linebb index="3"><linestmt file_id="0" line_num="3" line_ignore="5"/></linebb></lineshape></linedef></line>')
    put('testdata/test/line.verilog.data.xml','<covdata><instance_data name="a" value="1000"/><instance_data name="b" value="0100"/></covdata>')
    vdb=tmp_path/'Tiny.vdb'
    points=read_line_points(vdb)
    assert [p['hit'] for p in points]==[True,True,False]
    identity={'rtl_root':str(rtl),'rtl_sha256':{'Tiny.sv':digest(source)}}
    rows=summarize([vdb],identity,baseline,rtl)
    assert rows[0]['line']=={'hit':1,'total':2}
    assert rows[0]['delta_line']=={'hit':0,'total':1}
    assert rows[0]['matches_selected_rtl']
    assert changed_lines(baseline/'Tiny.sv',source)=={2}
