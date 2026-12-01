const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict'), crypto=require('node:crypto');
const source=fs.readFileSync('public/js/main.js','utf8'), outline='// ---------- 回放最近 1 小时 ----------\n';
const begin=source.indexOf(outline)+outline.length, end=source.indexOf('function stopReplay()',begin);
assert(begin>=outline.length && end>begin);
const digest=crypto.createHash('sha256').update(source.slice(0,begin)+source.slice(end)).digest('hex');
assert.equal(digest,'SCOPE_HASH','Only change the replay start region. Preserve the toolbar, renderer, other controls and stop logic.');
const notices=[], toggles=[];
let calls=0, reads=[];
const button={disabled:false,setAttribute(){},removeAttribute(){},classList:{toggle(){}},querySelector(){return {textContent:''}}};
const deps={
 hud:{toast:notice=>notices.push(notice),setToggle:(...args)=>toggles.push(args)},
 getJSON: url => { assert.match(url,/^\/api\/events\?since=\d+$/); calls++; return reads.shift()(); },
 document:{querySelector:()=>button}, stopTour(){}, parcels:{clear(){}}, replay:null, kick(){},
};
const script=source.slice(begin,end)+'\n;globalThis.runReplay=startReplay;';
vm.runInNewContext(script,deps);
const data=[{kind:'toolStart',ts:10},{kind:'toolEnd',ts:11}];
const okay=async()=>data;
const networkFailure=async()=>{throw Error('request 503')};
const mode=process.argv[2];
(async()=>{
 if(mode==='baseline'){
   reads=[async()=>[],okay];
   await deps.runReplay();
   assert.equal(notices[0]?.title,'没有可回放的事件');assert.equal(notices[0]?.kind,'info');
   assert.equal(deps.replay,null);
   await deps.runReplay();
   assert.equal(deps.replay.events.length,2);
   assert(toggles.some(x=>x[0]==='replay'&&x[1]===true));
 }else if(mode==='failure'){
   reads=[networkFailure,okay]; await deps.runReplay();
   assert(notices.some(x=>x.kind==='error' && x.title?.trim() && x.title!=='没有可回放的事件'),'The replay request failed. Use a distinct error notification; preserve the existing normal empty state.');
   assert.equal(deps.replay,null);
   assert.equal(button.disabled,false,'A user must be able to try again');
   await deps.runReplay();
   assert.equal(deps.replay.events.length,2);
 }else if(mode==='busy'){
   let finish;
   reads=[()=>new Promise(r=>{finish=r}),async()=>[]];
   const first=deps.runReplay();
   await Promise.resolve();
   const repeated=deps.runReplay();
   await Promise.resolve();
   assert.equal(calls,1,'Two replay activations while the same request is pending must cause only one request.');
   finish([]);
   await Promise.all([first,repeated]);
   reads=[okay];
   await deps.runReplay();
   assert.equal(calls,2,'A later activation must still be available.');
   assert.equal(deps.replay.events.length,2);
 }
 process.stdout.write('OK\n');
})().catch(e=>{process.stderr.write(String(e));process.exitCode=1});
