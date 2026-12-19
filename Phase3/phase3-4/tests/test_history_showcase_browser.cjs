// Isolated native-result browser regression. Fixtures are explicit; no production endpoint.
const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),crypto=require('node:crypto'),{Readable}=require('node:stream'),assert=require('node:assert/strict')
const {chromium}=require('../src/viewer/node_modules/playwright')
const base=path.resolve(__dirname,'../work/results-view'),ref='http://127.0.0.1:5391',sample='upload-b27e9acf4f18f7f5'
const [out,mp4Path]=process.argv.slice(2);if(!out || !mp4Path)throw Error('Usage: node test_history_showcase_browser.cjs <evidence-dir> <verified-fixture-mp4> (isolated reference service on :5391)')
fs.mkdirSync(out,{recursive:true})
const sampleURL='/tasks/'+sample+'/video-variants/unified.mp4',bytes=fs.readFileSync(mp4Path),sha=crypto.createHash('sha256').update(bytes).digest('hex'),owner='upload-0000000000000009', ownerURL='/tasks/'+owner+'/video-variants/unified.mp4'
const cases=['migrated','pending','no-source','in-progress','new','no-mode','bad-sha','missing-file','wrong-owner','smoke','error','error-media','unknown-archive','wrong-job','failed'],ids=Object.fromEntries(cases.map((v,i)=>['upload-'+(i+100).toString(16).padStart(16,'0'),v]))
const sourceResult=()=>fetch(ref+'/tasks/'+sample+'/viewer/result.json').then(r=>r.json())
function makeModel(job,name){
 const activeurl='/tasks/'+job+'/video-variants/unified.mp4',oldurl='/tasks/'+job+'/video-variants/exploded.mp4'
 const state={template:'unified',status:'PASS',enabled:true,video_url:activeurl},legacy={template:'exploded',status:'PASS',enabled:true,video_url:oldurl}
 if(name==='new')return {variants:[state]}
 if(name==='no-mode')return {variants:[legacy,state]}
 if(name==='smoke')return {variants:[{...state,enabled:false,video_url:null}]}
 const artifact={artifact_id:'fixture-asset-01',attempt_id:owner+'-unified-0123456789ab',owner_job_id:owner,qa_status:'PASS',sha256:sha,video_url:ownerURL,template:'unified'}
 const projection={source_job_id:job,state:'READY',archival_count:3,artifact}
 if(name==='pending')projection.state='WAITING'
 if(name==='unknown-archive'){projection.state='WAITING';delete projection.archival_count}
 if(name==='no-source'){projection.state='UNAVAILABLE';projection.reason='仅保留历史 MP4，未找到有效 STEP 或 GLB。'}
 if(name==='in-progress'){projection.state='RUNNING';projection.progress_pct=43}
 if(name==='failed'){projection.state='FAILED';projection.reason='新版影片未通过检查。'}
 if(name==='bad-sha')artifact.sha256=''
 if(name==='wrong-owner')artifact.video_url=activeurl
 if(name==='wrong-job')projection.source_job_id=owner
 return {variants:[legacy],showcase_migration:projection}
}
;(async()=>{const model=await sourceResult();let focus='',origin,nextProjection=null;const calls=[],err=[],summaries=[]
 const server=http.createServer(async(req,res)=>{try{const u=new URL(req.url,'http://127.0.0.1'),route=u.pathname;calls.push({case:focus,op:req.method,path:route})
 if(req.method!=='GET' && req.method!=='HEAD'){res.writeHead(405).end();return}
 const send=(code,mime,b)=>{res.writeHead(code,{'Content-Type':mime,'Cache-Control':'no-store'}).end(b)}
 const api=route.match(/^\/api\/tasks\/(upload-[a-f0-9]{16})\/video-variants$/)
 if(api){if(focus==='error')return send(503,'application/json','{}');return send(200,'application/json',JSON.stringify(makeModel(api[1],nextProjection||ids[api[1]])))}
 const media=route.match(/^\/tasks\/(upload-[a-f0-9]{16})\/video-variants\/unified\.mp4$/)
 if(media){
  if(focus==='missing-file')return send(404,'text/plain','fixture missing')
  if(focus==='error-media')return send(200,'text/html','fixture html')
  const m=/^bytes=(\d+)-(\d*)$/.exec(req.headers.range||'');if(!m)return send(200,'video/mp4',bytes)
  const start=Number(m[1]),end=Math.min(m[2]?Number(m[2]):bytes.length-1,bytes.length-1)
  res.writeHead(206,{'Content-Type':'video/mp4','Content-Range':'bytes '+start+'-'+end+'/'+bytes.length,'Content-Length':end-start+1,'Accept-Ranges':'bytes'}).end(bytes.subarray(start,end+1));return
 }
 const ready=route.match(/^\/tasks\/(upload-[a-f0-9]{16})\/viewer\/(.*)$/),assets=route.match(/^\/results-assets\/assets\/([\w.-]+)$/)
 if(ready && !ready[2])return send(200,'text/html; charset=utf-8',fs.readFileSync(path.join(base,'b2-demo/index.html')))
 if(assets){const file=path.join(base,'assets',assets[1]);return send(200,file.endsWith('.css')?'text/css':'application/javascript',fs.readFileSync(file))}
 if(ready?.[2]==='result.json'){const job=ready[1],result={...model,display_mode:focus==='new'||focus==='smoke'?'unified':focus==='no-mode'?undefined:'complete',videoUrl:'/tasks/'+job+'/video-variants/exploded.mp4'}
 if(focus==='no-source'){result.modelReady=false;result.done=true}
 return send(200,'application/json',JSON.stringify(result))}
 // Mirror only already-generated CAD data from the named, isolated fixture. No writes.
 if(ready && /^[\w./-]+$/.test(ready[2]) && !ready[2].includes('..')){
   const remote=await fetch(ref+'/tasks/'+sample+'/viewer/'+ready[2]);res.writeHead(remote.status,{'Content-Type':remote.headers.get('content-type')||'application/octet-stream'});if(remote.body)Readable.fromWeb(remote.body).pipe(res);else res.end();return
 }
 send(404,'text/plain','not found')
 }catch(e){res.writeHead(500).end('fixture error');err.push(e.message)}})
 await new Promise(r=>server.listen(0,'127.0.0.1',r));origin='http://127.0.0.1:'+server.address().port
 const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN||'C:/Program Files/Google/Chrome/Application/chrome.exe',args:['--disable-background-networking','--autoplay-policy=no-user-gesture-required','--use-angle=swiftshader','--enable-unsafe-swiftshader']})
 try{for(const [job,c] of Object.entries(ids)){for(const theme of (cases.indexOf(c)<5?['light','dark']:['light'])){
 focus=c;const page=await browser.newPage({viewport:{width:1400,height:860},deviceScaleFactor:1});const errors=[];try{
 await page.addInitScript(t=>localStorage.setItem('iva-5340-theme',t),theme);page.on('pageerror',e=>errors.push(e.message));await page.route('**/*',r=>{const u=new URL(r.request().url());return ['blob:','data:'].includes(u.protocol)||u.origin===origin?r.continue():r.abort()})
 await page.goto(origin+'/tasks/'+job+'/viewer/?experience=results',{waitUntil:'domcontentloaded'});const card=page.locator('.showcase-card')
 if(c!=='no-source'){await page.locator('#switch-media').click({timeout:12000})}
 const target=({migrated:'READY',new:'READY',pending:'WAITING','no-source':'UNAVAILABLE','in-progress':'RUNNING','no-mode':'WAITING','unknown-archive':'WAITING', failed:'FAILED'})[c]||'VERIFY'
 await page.waitForFunction(state=>{const q=document.querySelector('.showcase-card');return q?.dataset.state===state && !q.hidden},target,{timeout:15000})
 assert.equal(await page.locator('video').count(),1);assert.equal(await page.locator('#historic-film-choice,.film-picker,[data-template="exploded"]').count(),0)
 const film=page.locator('video'),capture={case:c,theme,state:target,job,caption:await card.innerText(),errors}
 if(target==='READY'){await film.evaluate(async v=>{v.muted=true;await v.play();v.currentTime=5});await page.waitForFunction(()=>{const v=document.querySelector('video');return !v.seeking&&v.currentTime>=5&&v.videoWidth>0});await film.evaluate(v=>v.pause());capture.playback=await film.evaluate(v=>({url:new URL(v.currentSrc).pathname,width:v.videoWidth,height:v.videoHeight,time:v.currentTime,duration:v.duration}));assert.equal(capture.playback.url,c==='migrated'?ownerURL:'/tasks/'+job+'/video-variants/unified.mp4');assert.equal(capture.playback.width,1920)}
 else{assert.equal(await film.getAttribute('src'),null);assert.equal(await card.locator('button:visible').count(),0)}
 if(c==='in-progress')assert.match(capture.caption,/43%/)
 if(c==='no-source')assert.match(capture.caption,/历史 MP4/)
 assert.equal(await page.locator('html').getAttribute('data-iva-theme'),theme)
 assert.deepEqual(errors,[]);if(cases.indexOf(c)<5)await page.screenshot({path:path.join(out,c+'-'+theme+'.png')})
 assert(!calls.some(x=>x.case===c && /\/(showcase|exploded|turntable)\.mp4$/.test(x.path)));summaries.push(capture)
 }finally{await page.close()}}}
 // Real polling, not a synthetic page reload: a waiting viewer must switch to the new media.
 focus='in-progress';const page=await browser.newPage({viewport:{width:1200,height:800}});try {
 const job=Object.keys(ids).find(k=>ids[k]===focus);await page.goto(origin+'/tasks/'+job+'/viewer/?experience=results');
 await page.locator('#switch-media').click();const card=page.locator('.showcase-card');await card.locator('progress').waitFor();
 assert.equal(await page.locator('video').getAttribute('src'),null);nextProjection='migrated'
 await page.waitForFunction(()=>document.querySelector('.showcase-card')?.dataset.state==='READY',null,{timeout:25000});
 const film=page.locator('video');await film.evaluate(v=>v.play());await page.waitForFunction(()=>document.querySelector('video').currentTime>0);
 assert.equal(new URL(await film.evaluate(v=>v.currentSrc)).pathname,ownerURL);assert.equal(await page.locator('video').count(),1)
 summaries.push({case:'live RUNNING -> verified READY',no_reload:true,new_media:ownerURL})
 }finally{await page.close();nextProjection=null}
 assert.deepEqual(err,[]);assert(!calls.some(x=>!['GET','HEAD'].includes(x.op)));fs.writeFileSync(path.join(out,'browser-proof.json'),JSON.stringify({scope:'LOOPBACK_FIXTURES_NOT_PRODUCTION',utc:new Date().toISOString(),checks:summaries,fixture_sha256:sha,disallowed_media_requests:0,submission_requests:0},null,2));console.log(summaries.length+' browser flows passed')
 }finally{await browser.close();server.closeAllConnections();await new Promise(r=>server.close(r))}
})().catch(e=>{console.error(e.stack);process.exitCode=1})
