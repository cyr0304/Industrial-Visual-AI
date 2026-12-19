/* Pure contract probes: no network, no production data. */
const assert=require('node:assert/strict'),fs=require('node:fs'),ts=require('../src/viewer/node_modules/typescript'),path=require('node:path');
(async()=>{
const p=path.join(__dirname,'../src/viewer/b2-demo/showcase-view.ts'),code=ts.transpileModule(fs.readFileSync(p,'utf8'),{compilerOptions:{module:ts.ModuleKind.ES2022,target:ts.ScriptTarget.ES2022}}).outputText;
const {showcaseView}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
const j='upload-0101010101010101',owner='upload-0202020202020202',u='/tasks/'+owner+'/video-variants/unified.mp4';
const valid={source_job_id:j,state:'READY',archival_count:2,artifact:{artifact_id:'unit-artifact',attempt_id:owner+'-unified-abcde0000011',owner_job_id:owner,qa_status:'PASS',template:'unified',sha256:'0'.repeat(64),video_url:u}};
const tests=[
['valid migrated',x=>{},true],['empty artifact',x=>x.artifact={},false],['FAILED QA',x=>x.artifact.qa_status='FAIL',false],['mismatched source',x=>x.source_job_id=owner,false],
['wrong template',x=>x.artifact.template='showcase',false],['other origin',x=>x.artifact.video_url='https://other.invalid'+u,false],
['old media',x=>x.artifact.video_url=u.replace('unified','exploded'),false],['missing checksum',x=>delete x.artifact.sha256,false],['no attempt',x=>x.artifact.attempt_id='',false],
['no asset ID',x=>delete x.artifact.artifact_id,false],['not published',x=>x.state='RUNNING',false],['missing owner',x=>delete x.artifact.owner_job_id,false]];
for(const [name,edit,ok] of tests){const m=structuredClone(valid);edit(m);const view=showcaseView({variants:[{template:'unified',enabled:true,status:'PASS',video_url:'/tasks/'+j+'/video-variants/unified.mp4'}],showcase_migration:m},j,true);assert.equal(Boolean(view.film),ok,name)}
for(const n of [-1,101,Infinity,'70%',null])assert.equal(showcaseView({showcase_migration:{source_job_id:j,state:'RUNNING',progress_pct:n}},j,false).percent,undefined);
assert.equal(showcaseView({showcase_migration:{source_job_id:j,state:'WAITING',archival_count:-1}},j,false).archive,'历史影片归档情况待核对')
assert.equal(showcaseView({variants:[{template:'unified',enabled:true,status:'PASS',video_url:'/tasks/'+j+'/video-variants/unified.mp4'}]},j,false).state,'WAITING')
assert.equal(showcaseView({variants:[]},j,true).film,null)
assert.equal(showcaseView({variants:[{template:'showcase',enabled:true,status:'PASS',video_url:'/tasks/'+j+'/video-variants/showcase.mp4'}]},j,false).film,null)
const source5='upload-4de63ef2eae31155',owner5='upload-b9cbd8b150f1e9a3',link5='/tasks/'+owner5+'/video-versions/',a5=owner5+'-unified-'
for(const [suffix,link,owner,allowed] of [['c5988417506c','v1',owner5,true],['00125cb64ac0','v2',owner5,true],['c5988417506c','v2',owner5,false],['00125cb64ac0','v1',owner5,false],['00125cb64ac0','v2',j,false],['555555555555','v1',owner5,false]]){
 const m=structuredClone(valid);m.source_job_id=source5;Object.assign(m.artifact,{owner_job_id:owner,attempt_id:a5+suffix,video_url:link5+link+'.mp4'});
 assert.equal(!!showcaseView({showcase_migration:m},source5,true).film,allowed)
}
console.log('27 policy checks passed')
})().catch(e=>{console.error(e);process.exitCode=1})