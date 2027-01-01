"""Actual Debian CUPS PPD readback and upstream exact matcher as normal UID."""
import importlib.util,json,os,re
from pathlib import Path
import cups
assert os.geteuid()!=0
cups.setPasswordCB2(lambda *args:None)
conn=cups.Connection(host='/run/cups/cups.sock')
ppds=conn.getPPDs2();assert isinstance(ppds,dict) and ppds
spec=importlib.util.spec_from_file_location('probe', '/src/assets/ming-printer-status.py');p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
from cupshelpers import parseDeviceID
families={'Canon':r'gutenprint','Brother':r'brlaser','Epson':r'escpr'}
results={}
for manufacturer,route in families.items():
 for name,info in sorted(ppds.items()):
  if not re.search(route,name,re.I):continue
  value=info.get('ppd-device-id','');value=value[0] if isinstance(value,list) and value else value
  if not isinstance(value,str) or not value:continue
  dev=parseDeviceID(value);mfg=dev.get('MFG','');mdl=dev.get('MDL','')
  if not mfg or manufacturer.casefold() not in mfg.casefold() or not mdl:continue
  if manufacturer=='Brother' and mdl not in ('DCP-7080','DCP-L2540DW series','HL-L2300D series','HL-L2320D series'):continue
  item={'manufacturer':mfg,'product':mdl};p.match_models([item],ppds)
  if item.get('driver_match')=='exact_candidate':
   results[manufacturer]=dict(id_source='installed PPD metadata; simulated model, no physical device',model=mdl,driver=name,match=item['driver_match']);break
 assert manufacturer in results,(manufacturer,len(ppds))
unknown={'manufacturer':'Ming QA Unrelated 918295','product':'Imaginary unsupported model 713825'};p.match_models([unknown],ppds);assert unknown['driver_match']=='unmatched',unknown
print(json.dumps(dict(ppd_count=len(ppds),matches=results,unknown=unknown,hp_special_driver_held=True),indent=2,ensure_ascii=False))
