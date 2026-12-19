import './video-variants.css'
import { showcaseView, type DisplayMode, type FilmChoice, type ShowcaseView } from './showcase-view'
export type { DisplayMode, FilmChoice }
const el=<K extends keyof HTMLElementTagNameMap>(tag:K,txt='')=>{const n=document.createElement(tag);n.textContent=txt;return n}
export function mountVideoVariants(host:HTMLElement,task:string,options:{mode?:DisplayMode;onPrimary:(choice:FilmChoice|null)=>void;onPlay:(choice:FilmChoice)=>void},onVisibility:()=>void) {
  const endpoint='/api/tasks/'+encodeURIComponent(task)+'/video-variants'
  const panel=el('section'),eyebrow=el('p','COMPREHENSIVE SHOWCASE'),title=el('h2','全面展示'),state=el('strong'),detail=el('p'),archive=el('p'),progress=el('progress'),play=el('button','播放影片')
  panel.className='video-variants showcase-card';panel.setAttribute('aria-label','全面展示'); panel.hidden=true
  eyebrow.className='showcase-kicker';state.setAttribute('role','status');archive.className='showcase-archive';progress.max=100;progress.setAttribute('aria-label','迁移进度');play.type='button'
  const generate=el('button','生成影片'),notice=el('p');generate.type='button';generate.hidden=true;notice.setAttribute('role','status')
  panel.append(eyebrow,title,state,detail,progress,archive,play,generate,notice);host.append(panel)
  let current:FilmChoice|null=null,timer=0,seq=0,torn=false,visible=false,lastState:ShowcaseView['state']='VERIFY',fetching=false,lastRead=0,allowSubmit=false,sending=false
  const unavailable=()=>showcaseView(null,task,false)
  function apply(v:ShowcaseView){
    lastState=v.state;current=v.film;panel.dataset.state=v.state;state.textContent=v.title+(v.percent!==undefined?' · '+v.percent+'%':'');detail.textContent=v.detail
    archive.textContent=v.archive;archive.hidden=!v.archive;progress.hidden=v.percent===undefined
    if(v.percent!==undefined) progress.value=v.percent
    play.hidden=!v.film;options.onPrimary(v.film);onVisibility()
  }
  generate.onclick=async()=>{
    if(!allowSubmit || sending || options.mode!=='unified')return
    sending=true;generate.disabled=true;notice.textContent='正在提交…'
    try{const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({template:'unified'}),redirect:'error'})
      notice.textContent=r.ok?'已提交，请以影片状态为准。':'未能提交，请稍后重试。'
    }catch{notice.textContent='未收到提交确认。'}
    finally{sending=false;generate.disabled=false;void refresh()}
  }
  play.onclick=()=>{if(current)options.onPlay(current)}
  async function refresh(){
    clearTimeout(timer); if(torn || fetching)return; fetching=true; const n=++seq
    let v=unavailable();allowSubmit=false
    try{
      const r=await fetch(endpoint,{cache:'no-store',redirect:'error'});if(!r.ok)throw Error()
      const d=await r.json();v=showcaseView(d,task,options.mode==='unified')
      if(options.mode==='unified' && d && !('showcase_migration' in d) && Array.isArray(d.variants)){
        const rows=d.variants.filter((x:{template?:string}|null)=>x?.template==='unified')
        const row=rows.length===1?rows[0]:null
        allowSubmit=!!row && row.enabled===true && (row.status==='FAIL' || row.status==='BLOCKED' || (row.status==='IDLE' && d.auto_pending!==true))
      }
      if(v.film){
        const media=await fetch(v.film.url,{method:'GET',headers:{Range:'bytes=0-11'},cache:'no-store',redirect:'error'})
        if(media.status!==206 || !/^bytes 0-11\/[1-9]\d*$/.test(media.headers.get('content-range')||'') || !(media.headers.get('content-type')||'').toLowerCase().startsWith('video/mp4')){await media.body?.cancel();throw Error()}
        const b=new Uint8Array(await media.arrayBuffer());if(b.length!==12||String.fromCharCode(...b.slice(4,8))!=='ftyp')throw Error()
      }
    }catch{v=unavailable()}
    fetching=false;lastRead=Date.now();if(n!==seq || torn)return
    generate.hidden=!allowSubmit;apply(v)
    // Poll while visible so a completed migration or revoked media changes the open page.
    if(visible && ['WAITING','RUNNING','VERIFY'].includes(v.state))timer=window.setTimeout(refresh,v.state==='RUNNING'?5000:20000)
  }
  void refresh()
  window.addEventListener('pagehide',()=>{torn=true;clearTimeout(timer)},{once:true})
  window.addEventListener('pageshow',e=>{if(e.persisted){torn=false;void refresh()}})
  return {panel,setActive:(url:string|null)=>play.setAttribute('aria-pressed',String(!!current && current.url===url)),available:()=>true,setVisible:(v:boolean)=>{const entered=v&&!visible;visible=v;panel.hidden=!v;if(!v)clearTimeout(timer);else if(entered && !torn && !fetching && (!current || Date.now()-lastRead>60000) && !['FAILED','UNAVAILABLE'].includes(lastState))timer=window.setTimeout(refresh,Math.max(0,1000-(Date.now()-lastRead)))}}
}
