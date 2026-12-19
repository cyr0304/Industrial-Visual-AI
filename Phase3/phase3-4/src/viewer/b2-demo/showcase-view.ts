/** The server verifies media/QA. Never promote a historic MP4 or a receipt alone. */
export type DisplayMode = 'unified' | 'standard' | 'complete'
export type FilmChoice = { label: string; url: string }
type State = 'WAITING'|'RUNNING'|'UNAVAILABLE'|'FAILED'|'READY'|'VERIFY'
export interface ShowcaseView { state:State; title:string; detail:string; archive:string; film:FilmChoice|null; percent?:number }
const obj=(v:unknown):Record<string,unknown>=>v!==null && typeof v==='object' && !Array.isArray(v)? v as Record<string,unknown>:{}
const id=/^upload-[a-f0-9]{16}$/
const urlFor=(v:unknown,owner:unknown)=>typeof owner==='string' && id.test(owner) && v==='/tasks/'+owner+'/video-variants/unified.mp4'? v:null
export function showcaseView(data:unknown, task:string, native:boolean):ShowcaseView {
  const d=obj(data), m=obj(d.showcase_migration), a=obj(m.artifact)
  let archive=''
  const view=(state:State,title:string,detail:string,film:FilmChoice|null=null):ShowcaseView=>({state,title,detail,archive,film})
  const verify=()=>view('VERIFY','等待核验','暂时无法确认新版影片。旧影片不会作为默认成果播放。')
  const ready=(url:string)=>view('READY','可播放','已通过影片检查。',{label:'全面展示',url})
  if (!id.test(task)) return verify()
  if ('showcase_migration' in d) {
    if (m.source_job_id!==task) return verify()
    archive='历史影片归档情况待核对'
    if (typeof m.archival_count==='number' && Number.isSafeInteger(m.archival_count) && m.archival_count>=0) archive=m.archival_count?'已归档 '+m.archival_count+' 支历史影片':'无已登记的历史影片'
    const reason=typeof m.reason==='string'?m.reason.trim().slice(0,200):''
    switch(m.state) {
      case 'READY': {
        const fixedOwner='upload-b9cbd8b150f1e9a3'
        let url=urlFor(a.video_url,a.owner_job_id)
        if (task==='upload-4de63ef2eae31155') {
          if (a.owner_job_id!==fixedOwner) return verify()
          const rev=a.attempt_id===fixedOwner+'-unified-c5988417506c'?'v1':a.attempt_id===fixedOwner+'-unified-00125cb64ac0'?'v2':''
          const required='/tasks/'+fixedOwner+'/video-versions/'+rev+'.mp4'
          url=rev && a.video_url===required?required:null
        }
        if (!url || a.qa_status!=='PASS' || a.template!=='unified' || typeof a.sha256!=='string' || !/^[a-f0-9]{64}$/i.test(a.sha256) ||
          typeof a.artifact_id!=='string' || !a.artifact_id.trim() || typeof a.attempt_id!=='string' || !a.attempt_id.trim()) return verify()
        return ready(url)
      }
      case 'RUNNING': {
        const v=view('RUNNING','正在迁移',reason || '正在从源模型生成新版影片，完成检查后即可播放。')
        if(typeof m.progress_pct==='number' && Number.isFinite(m.progress_pct) && m.progress_pct>=0 && m.progress_pct<=100) v.percent=Math.floor(m.progress_pct)
        return v
      }
      case 'UNAVAILABLE': return view('UNAVAILABLE','无法迁移',reason || '没有经核验的有效模型源。')
      case 'FAILED': return view('FAILED','迁移未完成',reason || '新版影片未通过检查，不能作为默认成果。')
      case 'WAITING': return view('WAITING','等待迁移',reason || '新版影片尚未生成。')
      default:return verify()
    }
  }
  if (!Array.isArray(d.variants)) return verify()
  // Native unified rows already go through Variants.describe/media. Missing history
  // projections never infer eligibility or physical archival from an old result URL.
  if (!native) return view('WAITING','等待迁移','尚无已核验的新版影片。历史归档状态待核对。')
  const rows=d.variants.map(obj).filter(r=>r.template==='unified')
  if (rows.length!==1) return verify()
  const row=rows[0],url=urlFor(row.video_url,task)
  switch(row.status){
    case 'PASS': return url && row.enabled===true ? ready(url):verify()
    case 'RUNNING':return view('RUNNING','正在生成','影片通过检查后会在这里出现。')
    case 'QUEUED':return view('WAITING','已排队','等待可用的渲染资源。')
    case 'IDLE':return view('WAITING','待生成','新版影片尚未生成。')
    case 'FAIL':case 'BLOCKED':return view('FAILED','暂不可播放',typeof row.reason==='string'?row.reason:'影片尚未通过检查。')
    default:return verify()
  }
}
