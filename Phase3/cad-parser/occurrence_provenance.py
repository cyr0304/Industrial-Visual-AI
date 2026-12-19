"""Read-only diagnosis of STEP NAUO versus mapped-item multiplicity.

Never substitute this candidate report for an occurrence-to-XDE binding or a QA gate.
Only simple PRODUCT_DEFINITION_SHAPE -> SDR -> shape representation and
REPRESENTATION_MAP are interpreted. Unrecognized encodings remain unproven.
"""
from collections import defaultdict
import re

_LEX = re.compile(rb"/\*.*?\*/|'(?:[^']|'')*'|;", re.S)
_REC = re.compile(rb"^\s*#\s*(\d+)\s*=\s*(?:([A-Z][A-Z_0-9]*)\s*)?\((.*)\)\s*$",re.I|re.S)
_REF = re.compile(rb"#\s*(\d+)")
_REP={"SHAPE_REPRESENTATION","ADVANCED_BREP_SHAPE_REPRESENTATION","MANIFOLD_SURFACE_SHAPE_REPRESENTATION"}
def records(data):
    """Yield physical IDs, entity keywords, and argument bytes with quoted text elided."""
    start=0;parts=[];last=0
    for hit in _LEX.finditer(data):
        token=hit.group(0)
        parts.append(data[last:hit.start()]);last=hit.end()
        if token==b';':
            stmt=b''.join(parts);parts=[];m=_REC.fullmatch(stmt)
            if m:yield int(m[1]),(m[2] or b'COMPLEX').upper().decode(),m[3]
        else:parts.append(b"''" if token[:1]==b"'" else b' ')

def _tag(i):return '#'+str(i)
def audit_mapped_items(data):
    """Return only source-side evidence; does not assign a placed XDE component."""
    found={};uses=defaultdict(list);refs={}
    for i,t,s in records(data):
        if i in found:raise ValueError('duplicate STEP entity id')
        found[i]=(t,s);refs[i]=[int(m) for m in _REF.findall(s)]
        for j in refs[i]:uses[j].append(i)
    typ=lambda i:found.get(i,('',b''))[0]
    ids=lambda tp:[i for i,r in found.items() if r[0]==tp]
    pd_reps=defaultdict(set);rep_pds=defaultdict(set)
    for s in ids('SHAPE_DEFINITION_REPRESENTATION'):
        rr=refs[s]
        if len(rr)!=2 or typ(rr[0])!='PRODUCT_DEFINITION_SHAPE' or typ(rr[1]) not in _REP:continue
        pr=refs[rr[0]]
        if len(pr)==1 and typ(pr[0])=='PRODUCT_DEFINITION':
            pd_reps[pr[0]].add(rr[1]);rep_pds[rr[1]].add(pr[0])
    placed=defaultdict(list);issues=[];mapped={}
    for mid in sorted(ids('MAPPED_ITEM')):
        mr=refs[mid]
        if len(mr)!=2 or typ(mr[0])!='REPRESENTATION_MAP' or len(refs[mr[0]])!=2:
            issues.append({'item':_tag(mid),'reason':'unsupported map'});continue
        fr,crep=refs[mr[0]];parreps=[p for p in uses[mid] if typ(p) in _REP]
        if len(parreps)!=1 or len(rep_pds[parreps[0]])!=1 or len(rep_pds[crep])!=1:
            issues.append({'item':_tag(mid),'reason':'ambiguous or absent definition/representation owner'});continue
        pp=next(iter(rep_pds[parreps[0]]));cp=next(iter(rep_pds[crep]))
        mapped[mid]={'item':_tag(mid),'parent':_tag(pp),'child':_tag(cp),
                     'representation':_tag(parreps[0]),'child_representation':_tag(crep),
                     'map':_tag(mr[0]),'origin':_tag(fr),'target':_tag(mr[1])}
        placed[pp,cp].append(mid)
    occurrences=defaultdict(list)
    for nid in sorted(ids('NEXT_ASSEMBLY_USAGE_OCCURRENCE')):
        nr=refs[nid]
        if len(nr)!=2 or any(typ(x)!='PRODUCT_DEFINITION' for x in nr):
            issues.append({'occurrence':_tag(nid),'reason':'unsupported product definition occurrence shape'})
            continue
        occurrences[tuple(nr)].append(nid)
    rows=[]
    for edge,rels in occurrences.items():
        candidates=sorted(placed[edge])
        for rel in rels:
            status=('NO_MAPPED_ITEM' if not candidates else 'CARDINALITY_MISMATCH' if len(rels)!=len(candidates)
                    else 'AMBIGUOUS' if len(candidates)>1 else 'SINGLE_STRUCTURAL_CANDIDATE')
            rows.append({'occurrence':_tag(rel),'parent':_tag(edge[0]),'child':_tag(edge[1]),'status':status,
                         'same_parent_child_occurrences':[_tag(i) for i in rels],
                         'candidates':[_tag(i) for i in candidates],
                         'incoming_entity_types':sorted([typ(i) for i in uses[rel]])})
    rows.sort(key=lambda r:int(r['occurrence'][1:]))
    return {'diagnostic_only':True,'publish_authorized':False,'rows':rows,'mapped_items':list(mapped.values()),
            'mapped_item_count':len(ids('MAPPED_ITEM')),'occurrence_count':len(ids('NEXT_ASSEMBLY_USAGE_OCCURRENCE')),
            'cdsr_count':len(ids('CONTEXT_DEPENDENT_SHAPE_REPRESENTATION')),'unsupported':issues}
