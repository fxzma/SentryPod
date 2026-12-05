// Exercise the shipped request loop with a controlled clock and pending fetches.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'static', 'app.js'), 'utf8');
const begin = source.indexOf('function previewStream(');
const code = source.slice(begin, source.indexOf('\n}', begin) + 2);

async function player() {
  let now = 0, tick, media, failures = 0;
  const requests = [], deadlines = [];
  const ranges = [];
  const buffer = {updating:false, buffered:{get length() { return ranges.length; }, start:i=>ranges[i][0], end:i=>ranges[i][1]}};
  const video = {dataset:{}, currentTime:10.4, seeking:false, addEventListener(){}, buffered:buffer.buffered};
  const ctx = vm.createContext({AbortController, URLSearchParams, video, buffer,
    URL:{createObjectURL:()=> 'blob:test', revokeObjectURL(){}},
    MediaSource:class {
      constructor() { media=this; this.readyState='open'; }
      addEventListener(type, cb) { this.open=cb; }
      addSourceBuffer() { return buffer; }
    },
    performance:{now:()=>now},
    setTimeout:(cb, ms)=>{ deadlines.push(ms); return deadlines.length; },clearTimeout(){},
    setInterval:cb=>{tick=cb; return 1;},clearInterval(){},
    fetch:(url,{signal,headers}={})=>new Promise((resolve,reject)=>{
      const request={url,headers:headers||{},resolve,reject,aborted:false}; requests.push(request);
      signal.addEventListener('abort',()=>{request.aborted=true; reject(Error('aborted'));});
    }),
    previewMime:()=>'',supportsPreviewMse:()=>true,hasPreviewLead:()=>false,
    bufferedPosition:(_v,at)=>at,PREVIEW_START_SECONDS:1.5,PREVIEW_HD_START_SECONDS:2.5,
    PREVIEW_HD_READ_AHEAD_SECONDS:12,editingSeek:false,wantedPlay:true,baseRate:1,
    camSel:'front',overviewPosition:null,watchId:'a'.repeat(32),onFailure:()=>{failures++;},
  });
  vm.runInContext(code,ctx);
  vm.runInContext("previewStream(video,{url:'clip',duration:60},1,'360p',new AbortController().signal,onFailure)",ctx);
  ranges.push([10,11]);
  delete video.dataset.startBuffer;
  media.open();
  const flush=async()=>{await Promise.resolve();await Promise.resolve();};
  return {ctx,requests,deadlines,video,ranges,tick:()=>tick(),flush,clock:t=>{now=t;},failures:()=>failures};
}

async function sourceRequest(mode) {
  let now=0, attempts=0;
  const start=source.indexOf('async function readySource(');
  const sourceCode=source.slice(start,source.indexOf('\n}',start)+2);
  const ctx=vm.createContext({AbortController,URLSearchParams,performance:{now:()=>now},
    setTimeout:(cb,ms)=>{if(ms<=500) queueMicrotask(()=>{now+=ms;cb();});return 1;},clearTimeout(){},
    fetch:async()=>{
      attempts++;
      if(mode==='unavailable') return {status:503};
      if(attempts===1) throw vm.runInContext("new TypeError('Failed to fetch')",ctx);
      return {status:200,ok:true,json:async()=>({state:'ready'})};
    },watchId:'a'.repeat(32)});
  vm.runInContext(sourceCode,ctx);
  let value,error;
  try {value=await vm.runInContext("readySource({url:'clip'},'720p',new AbortController().signal)",ctx);}
  catch(e){error=e;}
  return {value,error,attempts,elapsed:now};
}

(async()=>{
  const sourceReset=await sourceRequest('reset');
  assert.equal(sourceReset.error,undefined);
  assert.equal(sourceReset.attempts,2);
  assert.equal(sourceReset.elapsed,500);
  assert.match(sourceReset.value,/q=720p/,'source lookup recovers without changing quality');
  const sourceBusy=await sourceRequest('unavailable');
  assert.match(sourceBusy.error.message,/source timeout/);
  assert.equal(sourceBusy.elapsed,30000,'source lookup retries also have one total deadline');
  assert.equal(sourceBusy.attempts,60);
  const p=await player();
  assert.equal(p.deadlines[0],30000);
  p.clock(29000);
  p.video.dataset.seekRevision='1';p.video.dataset.seekTarget='11.2';p.video.dataset.startBuffer='1';
  p.video.currentTime=11.2;
  p.tick();await p.flush();p.tick();
  assert.equal(p.requests[0].aborted,true);
  assert.doesNotMatch(p.requests[1].url,/(ahead|watch|prime|lead)=/,'canonical URL must omit volatile hints');
  assert.equal(p.requests[1].headers['X-TSF-Ahead'],'0');
  assert.equal(p.deadlines[1],30000,'explicit seek gets a fresh budget after replacing old read-ahead');

  const retry=await player();
  retry.clock(24000);retry.requests[0].resolve({status:503});await retry.flush();retry.tick();
  assert.equal(retry.requests.length,1,'busy responses must back off before another request');
  retry.clock(24500);retry.tick();
  assert.equal(retry.deadlines[1],5500,'503 retries and backoff share one total wait budget');

  const reset=await player();
  const networkError=()=>vm.runInContext("new TypeError('Failed to fetch')",reset.ctx);
  reset.clock(200);reset.requests[0].reject(networkError());await reset.flush();reset.tick();
  assert.equal(reset.failures(),0,'one transport failure must not stop the player');
  assert.equal(reset.requests.length,1,'transport retries must back off');
  reset.clock(700);reset.tick();
  assert.equal(reset.requests[1].url,reset.requests[0].url,'retry the same part at the same position');
  assert.equal(reset.deadlines[1],29300);
  reset.clock(29000);reset.requests[1].reject(networkError());await reset.flush();
  reset.clock(29500);reset.tick();
  assert.equal(reset.deadlines[2],500,'successive resets cannot extend the original deadline');
  reset.clock(30001);reset.requests[2].reject(networkError());await reset.flush();
  assert.equal(reset.failures(),1,'persistent transport failure is bounded');
  reset.clock(31000);reset.tick();assert.equal(reset.requests.length,3);

  const encoding=await player();
  encoding.requests[0].resolve({status:422,ok:false});await encoding.flush();
  assert.equal(encoding.failures(),1,'an encoding rejection must not be retried as a transport failure');

  const paused=await player();
  paused.ctx.wantedPlay=false;paused.tick();await paused.flush();
  paused.clock(35000);paused.ctx.wantedPlay=true;paused.tick();
  assert.equal(paused.deadlines[1],30000,'cancelled read-ahead must not consume the later resume budget');

  const group=await player();
  group.ctx.camSel='all';group.ctx.overviewPosition=10.4;
  group.tick();await group.flush();group.tick();
  assert.equal(group.requests[0].aborted,true,'group recovery must promote its existing ordinary read-ahead');
  assert.equal(group.requests[1].headers['X-TSF-Ahead'],'1','a paused camera without startBuffer still needs recovery priority');
  assert.equal(group.requests[1].headers['X-TSF-Prime'],'1','a paused camera without startBuffer still needs recovery priority');
  group.ranges[0][1]=15;group.ctx.hasPreviewLead=()=>true;
  group.tick();await group.flush();group.tick();
  assert.equal(group.requests[1].aborted,true,'a ready camera yields bandwidth and encoding to its lagging peers');
  assert.equal(group.requests.length,2);
  group.ctx.overviewPosition=null;group.tick();
  assert.equal(group.requests.length,3,'ordinary read-ahead resumes after the group is ready');

  // Regression: seekTarget 1 ULP below integer second (36.99999976) while part 36 ends at 36.999999
  // must advance immediately to part 37 (ahead=0) instead of re-fetching part 36 forever.
  const seam=await player();
  seam.requests[0].aborted=false;
  seam.ranges.length=0;seam.ranges.push([36,36.999999]);
  seam.video.seeking=true;seam.video.currentTime=36.999999;
  seam.video.dataset.seekTarget='36.99999976158142';seam.video.dataset.startBuffer='1';
  seam.ctx.camSel='all';seam.ctx.overviewPosition=36.99999976158142;
  seam.tick();await seam.flush();seam.tick();
  assert.match(seam.requests[1].url,/part=37(&|$)/,
    'truncated part-end boundary must request next required part instead of looping on part 36');
  assert.equal(seam.requests[1].headers['X-TSF-Ahead'],'0');

  // Regression: a sub-second gap between Range 0 ([1, 4.541667]) and Range 1 ([5, 6]) must advance
  // straight to part 6 instead of re-fetching already-buffered part 5 in an infinite 70 req/s loop.
  const gap=await player();
  gap.ranges.length=0;gap.ranges.push([1,4.541667],[5,6]);
  gap.video.currentTime=4.5;gap.video.dataset.seekTarget='4.5';
  gap.tick();await gap.flush();gap.tick();
  assert.match(gap.requests[1].url,/part=6(&|$)/,
    'sub-second gap before an already-buffered next part must advance to part 6 instead of looping on part 5');
  assert.equal(gap.requests[1].headers['X-TSF-Ahead'],'1');

  // Regression: in four-view playback, a pending ordinary read-ahead (priority 2) must promote
  // immediately to prime=1 once remaining buffer drains below 3.5s, well before hitting 0s stall.
  const lw=await player();
  lw.ctx.camSel='all';
  lw.ranges.length=0;lw.ranges.push([10,18]);
  lw.video.currentTime=12.2;
  lw.tick();await lw.flush();lw.tick();
  const baseReq=lw.requests[lw.requests.length-1];
  assert.match(baseReq.url,/part=18(&|$)/);
  assert.equal(baseReq.headers['X-TSF-Ahead'],'1');
  assert.equal(baseReq.headers['X-TSF-Prime'],undefined,'5.8s lead starts as ordinary priority-2 read-ahead');
  lw.video.currentTime=15.0; // lead drops to 3.0s (< 3.5s low-water threshold)
  lw.tick();await lw.flush();lw.tick();
  assert.equal(baseReq.aborted,true,'draining below 3.5s must promote pending ordinary read-ahead');
  assert.match(lw.requests[lw.requests.length-1].url,/part=18(&|$)/);
  assert.equal(lw.requests[lw.requests.length-1].headers['X-TSF-Ahead'],'1');
  assert.equal(lw.requests[lw.requests.length-1].headers['X-TSF-Prime'],'1',
    'promoted low-water request must carry X-TSF-Prime: 1 before buffer runs dry');
  console.log('PASS: request budgets, seek promotion, low-water promotion, gap loop guard and fair four-camera recovery');
})().catch(error=>{console.error(error);process.exitCode=1;});
