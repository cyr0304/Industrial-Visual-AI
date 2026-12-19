import {useEffect,useState} from 'react'
import {rowsFor,choose,fmt,type Annotation} from './pmiOverlay'
import type {ModelInfo,PartInfo} from './types'
import './pmi.css'
export function PMISection({model,selected}:{model:ModelInfo;selected:PartInfo|null}){
  const [warning,setWarning]=useState('')
  useEffect(()=>{setWarning('');choose(model,null);return()=>{choose(model,null)}},[model,selected?.id])
  const rows=(selected?[selected]:model.nodes).flatMap(p=>rowsFor(p.source))
  if(!rows.length)return null
  const show=(r:Annotation)=>setWarning(choose(model,r)?'':'当前不可定位：部件已隐藏，或最终网格的三角面无法唯一核对。')
  return <section className="property-section pmi-section" aria-label="源文件工程标注"><div className="section-title"><h3>工程标注 · PMI</h3><span>源 STEP</span></div>
    {rows.map(r=><div className="pmi-row" key={r.owner_node_id+r.source_id}><strong>{fmt(r)}</strong><span>源面 {r.face_refs[0]} · {r.source_id}</span>
      {r.diameter_mismatch&&<small role="note">源圆柱几何 Ø{r.geometry_diameter_mm} mm，与标注不符；请核对原图。</small>}
      <button type="button" className="text-button" onClick={()=>show(r)}>定位此面</button></div>)}
    <button type="button" className="text-button" onClick={()=>{choose(model,null);setWarning('')}}>隐藏标注</button>
    {warning&&<small role="status">{warning}</small>}</section>
}
