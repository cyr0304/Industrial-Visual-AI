"""Bind new compound-only film plans to the exact bundled Web viewer solver. No Node process on a playback GET."""
from pathlib import Path
import hashlib,json,math,os,subprocess
from functools import lru_cache
V2='IVA-VIDEO-SIMPLE-001/v2-geometric';BUNDLE='3437ff4ac1fdf600d909d7d50d2fd0b7adddec94f6c96774bd61ff7f53924db6'
NODE_BUILD='471961cb355311c9a9dd8ba417eca8269ead32a2231653084112554cda52e8b3'
def check(v,why):
 if not v:raise ValueError('viewer geometry: '+why)
def fingerprint(x):
 return hashlib.sha256(json.dumps(x,allow_nan=False,ensure_ascii=True,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def filehash(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def exe():
 options=[Path(os.environ[k])/sub/'node.exe' for k,sub in [('ProgramFiles','nodejs'),('LOCALAPPDATA','nodejs')] if k in os.environ]
 for p in options:
  if p.is_file() and p.stat().st_size<128*2**20 and filehash(p)==NODE_BUILD:return p
 raise ValueError('verified local Node runtime unavailable')
def solve(glb,man,glb_sha,manifest_sha):
 glb,man=Path(glb),Path(man);script=Path(__file__).parent/'viewer/parity/extract.cjs'
 check(0<glb.stat().st_size<=64*2**20 and 0<man.stat().st_size<=8*2**20 and filehash(script)==BUNDLE,'solver or input bounds')
 env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','LOCALAPPDATA','PROGRAMFILES','SYSTEMDRIVE')}
 r=subprocess.run([str(exe()),'--max-old-space-size=256',str(script),str(glb),str(man)],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
 check(r.returncode==0 and 0<len(r.stdout)<=1_500_000,'solver refused input');doc=json.loads(r.stdout)
 check(doc.get('glb')==glb_sha and doc.get('manifest')==manifest_sha,'input changed')
 return doc
def bind(man,layout,base,gh,mh):
 check(set(layout)=={'schema','glb','manifest','can_expand','rows'} and layout['schema']=='iva.viewer.displacements/v2' and layout['glb']==gh==man['artifacts']['glb']['sha256'] and layout['manifest']==mh,'layout provenance')
 check(not base['explode'] and base['solids']>=2,'not a compound projection')
 nodes={n['id']:n for n in man['nodes'] if n.get('mesh_id') and n.get('solid_id') and type(n.get('glb_mesh_index')) is int and n['glb_mesh_index']>=0}
 rows=layout['rows'];check(isinstance(rows,list) and len(rows)==len(nodes)==base['solids'] and 2<=len(rows)<=2048,'mesh coverage')
 ids=set();vec={};moved=0;eligible=0
 for key,yes,ix,solid,brep,w in rows:
  check(key in nodes and key not in ids and type(yes)is bool and type(ix)is int,'unique eligible node')
  n=nodes[key];check((ix,solid,brep)==(n.get('glb_node_index'),n['solid_id'],(n.get('source_brep') or {}).get('step_entity')),'GLB/solid/BRep mapping')
  check(type(w)is list and len(w)==3 and all(type(i) in (float,int) and math.isfinite(i) and abs(i)<1e6 for i in w),'invalid world displacement')
  ids.add(key);eligible+=yes;moved+=any(abs(i)>1e-10 for i in w);vec[key]=[w[0],-w[2],w[1]]
 check(eligible>0 and type(layout['can_expand'])is bool and layout['can_expand']==bool(moved),'eligibility contradicts motion')
 if not moved:return base,vec
 return {**base,'policy':V2,'explode':True,'expansion_kind':'viewer_geometric','chapter':'几何展开与复原','solver_sha256':BUNDLE,'layout_sha256':fingerprint(layout),'eligible':eligible,'moved':moved},vec
def create_plan(man_path,glb_path,gh,mh):
 from showcase_structure import structure_plan
 m=json.loads(Path(man_path).read_bytes().decode('utf-8-sig'));base=structure_plan(m)
 if base['explode'] or base['solids']<2:return base,None
 layout=solve(glb_path,man_path,gh,mh);plan,_=bind(m,layout,base,gh,mh)
 return (plan,layout) if plan.get('policy')==V2 else (base,None)
def verified_config(man,cfg):
 from showcase_structure import structure_plan
 base=structure_plan(man);p=cfg.get('showcase_plan')
 if not isinstance(p,dict):return False
 if p.get('policy')!=V2:return p==base and 'viewer_layout' not in cfg
 want,_=bind(man,cfg['viewer_layout'],base,cfg['glb_sha256'],cfg['scene_manifest_sha256'])
 return p==want and p['policy']==V2
def audit_poses(plan,poses,count):
 check(len(poses)==count and count==plan['seconds']*30,'incomplete pose ledger')
 seen_expanded=False
 for i,r in enumerate(poses,1):
  q=r['shot'];a=q['expansion']
  check(r['frame']==i and q.get('path')=='exact_viewer_geometric' and q['layout_sha256']==plan['layout_sha256'] and q['pieces']==plan['solids'] and type(a) in (int,float) and 0<=a<=1,'wrong pose identity')
  check(0<=q['viewer_max_matrix_error']<=1e-6 and q['projected_width']<=.96 and q['projected_height']<=.96,'geometry/whole-model framing mismatch')
  if i in (1,count):check(a==0 and r['restoration_error']<=1e-6,'inexact original/restore')
  if .66<=i/count<=.77 and abs(a-1)<1e-9:seen_expanded=True
 check(seen_expanded,'missing fully expanded interior shot')
 return dict(layout=plan['layout_sha256'],solver=BUNDLE,frames=count,restored=True,full_expansion=True)
