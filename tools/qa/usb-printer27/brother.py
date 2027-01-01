"""Verify actual named models against Debian CUPS as normal user; no devices."""
import importlib.util,json,os,re
import cups
from cupshelpers import parseDeviceID
from cupshelpers.ppds import PPDs
assert os.geteuid()!=0
cups.setPasswordCB2(lambda *args:None)
conn=cups.Connection(host='/run/cups/cups.sock');ppds=conn.getPPDs2()
assert isinstance(ppds,dict) and ppds
spec=importlib.util.spec_from_file_location('probe','/src/assets/ming-printer-status.py');probe=importlib.util.module_from_spec(spec);spec.loader.exec_module(probe)
helper=PPDs(ppds)
results={}
for model in ('DCP-7080','DCP-L2540DW series','HL-L2300D series','HL-L2320D series'):
    known=[]
    for name,info in ppds.items():
        if 'brlaser' not in name.lower() or 'test' in name.lower():continue
        value=info.get('ppd-device-id','');value=value[0] if isinstance(value,list) and value else value
        if not isinstance(value,str) or not value:continue
        dev=parseDeviceID(value)
        if dev.get('MFG')=='Brother' and dev.get('MDL')==model:known.append(name)
    assert known,model
    matches=helper.getPPDNamesFromDeviceID('Brother',model,commandsets=['PJL','HBP'])
    exact=sorted(name for name in known if matches.get(name) in (helper.FIT_EXACT,helper.FIT_EXACT_CMD))
    assert exact,(model,known)
    displayed={'manufacturer':'Brother','product':model};probe.match_models([displayed],ppds)
    assert displayed['driver_match']=='exact_candidate',displayed
    results[model]=dict(mfg='Brother',model=model,exact_ppd=exact,match='exact_candidate')
assert len(results)==4
print(json.dumps(dict(passed=True,ppd_count=len(ppds),named_model_matches=results,physical_usb=False),indent=2))
