// Exercise readySource() request budget and previewStream() hls.js request policy / canonical header hints.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'static', 'app.js'), 'utf8');
function extractFn(name) {
  const begin = source.indexOf(`function ${name}(`);
  if (begin < 0) throw new Error(`missing function ${name}`);
  return source.slice(begin, source.indexOf('\n}', begin) + 2);
}

function makeHlsPreview(overrides = {}) {
  const instances = [];
  let failures = 0;
  class FakeHls {
    static isSupported() { return true; }
    static get Events() { return { FRAG_BUFFERED: 'fragBuffered', ERROR: 'error' }; }
    static get ErrorTypes() { return { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError' }; }
    constructor(config) {
      this.config = config;
      this.handlers = {};
      this.loadedUrl = null;
      this.attachedVideo = null;
      this.destroyed = false;
      this.startLoadCalls = 0;
      this.recoverCalls = 0;
      instances.push(this);
    }
    on(ev, cb) { this.handlers[ev] = cb; }
    loadSource(u) { this.loadedUrl = u; }
    attachMedia(v) { this.attachedVideo = v; }
    startLoad() { this.startLoadCalls += 1; }
    recoverMediaError() { this.recoverCalls += 1; }
    destroy() { this.destroyed = true; }
    emit(ev, data) { if (this.handlers[ev]) this.handlers[ev](ev, data); }
  }
  const video = {
    dataset: { cam: 'front', seekTarget: '10.4' },
    currentTime: 10.4,
    seeking: false,
    disableRemotePlayback: false,
    buffered: { length: 1, start: () => 10, end: () => 18 },
    setAttribute() {},
    addEventListener() {},
  };
  const ctx = vm.createContext({
    AbortController, URL, URLSearchParams,
    location: { origin: 'http://10.10.1.240:8080' },
    window: {
      Hls: FakeHls,
      MediaSource: { isTypeSupported: () => true },
      ...(overrides.window || {}),
    },
    video,
    PREVIEW_START_SECONDS: 1.5,
    PREVIEW_HD_START_SECONDS: 2.5,
    PREVIEW_HD_READ_AHEAD_SECONDS: 12,
    PREVIEW_READ_AHEAD_SECONDS: 35,
    wantedPlay: true,
    baseRate: 1,
    camSel: 'front',
    clipOffset: 10.4,
    watchId: 'a'.repeat(32),
    seekGen: 3,
    hlsBufferedLead: () => 6.0,
    updateBufferedTimeline() {},
    onFailure: () => { failures++; },
    ...overrides,
  });
  vm.runInContext(
    [extractFn('previewMime'), extractFn('supportsPreviewMse'), extractFn('usesHlsJs'), extractFn('previewStream')].join('\n'),
    ctx,
  );
  const ctrl = new AbortController();
  const ret = vm.runInContext(
    "previewStream(video,{url:'/media/SentryClips/ev/front.mp4',duration:60},1,'360p',ctrl.signal,onFailure)",
    Object.assign(ctx, { ctrl }),
  );
  return { ctx, ret, video, instances, ctrl, failures: () => failures };
}

function runXhrSetup(hls, reqUrl) {
  const opened = [];
  const headers = {};
  const xhr = {
    open(method, url, asyncFlag) { opened.push({ method, url, asyncFlag }); },
    setRequestHeader(k, v) { headers[k] = v; },
  };
  hls.config.xhrSetup(xhr, reqUrl);
  return { opened, headers };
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

  // 1. hls.js previewStream attaches with bounded load policies & canonical m3u8 URL
  const p = makeHlsPreview();
  assert.equal(p.ret, '__hls__');
  assert.equal(p.instances.length, 1);
  const hls = p.instances[0];
  assert.match(hls.loadedUrl, /^\/api\/playback-preview\/index\.m3u8\?/);
  assert.match(hls.loadedUrl, /hdr=1/);
  assert.match(hls.loadedUrl, /at=10\.4/);
  assert.equal(hls.config.fragLoadPolicy.default.maxLoadTimeMs, 30000);
  assert.equal(hls.config.manifestLoadPolicy.default.maxLoadTimeMs, 20000);

  // 2. xhrSetup strips volatile query params so browser cache hits, and moves priority hints to headers
  const urgent = runXhrSetup(
    hls,
    '/api/playback-preview/part.m4s?file=%2Fmedia%2FSentryClips%2Fev%2Ffront.mp4&q=360p&part=11&watch=stale&g=1&pri=2&ahead=1&lead=99',
  );
  assert.equal(urgent.opened.length, 1);
  assert.doesNotMatch(urgent.opened[0].url, /(ahead|watch|pri|lead|&g=)/, 'canonical URL must omit volatile hints');
  assert.equal(urgent.headers['X-TSF-Watch'], 'a'.repeat(32));
  assert.equal(urgent.headers['X-TSF-Gen'], '3');
  assert.equal(urgent.headers['X-TSF-Pri'], '0', 'current/immediate segment must carry urgent priority 0');
  assert.equal(urgent.headers['X-TSF-Ahead'], '0');

  // 3. Read-ahead with healthy 6.0s lead gets priority 2; draining below 3.5s promotes to priority 1
  const readAhead = runXhrSetup(
    hls,
    '/api/playback-preview/part.m4s?file=%2Fmedia%2FSentryClips%2Fev%2Ffront.mp4&q=360p&part=18',
  );
  assert.equal(readAhead.headers['X-TSF-Pri'], '2');
  assert.equal(readAhead.headers['X-TSF-Ahead'], '1');
  assert.equal(readAhead.headers['X-TSF-Lead'], '60');

  p.ctx.hlsBufferedLead = () => 2.4;
  const lowWater = runXhrSetup(
    hls,
    '/api/playback-preview/part.m4s?file=%2Fmedia%2FSentryClips%2Fev%2Ffront.mp4&q=360p&part=18',
  );
  assert.equal(lowWater.headers['X-TSF-Pri'], '1', 'draining below 3.5s must promote read-ahead to priority 1');
  assert.equal(lowWater.headers['X-TSF-Ahead'], '1');
  assert.equal(lowWater.headers['X-TSF-Lead'], '24');

  // 4. 409 / X-TSF-Fallback: sw destroys HW Hls instance and reloads cleanly on m=sw&codec=h264
  hls.emit('error', { fatal: false, response: { code: 409 }, networkDetails: { status: 409, getResponseHeader: k => k === 'X-TSF-Fallback' ? 'sw' : '' } });
  assert.equal(hls.destroyed, true, 'HW failure must destroy stale HW Hls instance');
  assert.equal(p.instances.length, 2, 'must spawn clean SW Hls instance on 409 fallback');
  assert.match(p.instances[1].loadedUrl, /m=sw/);
  assert.match(p.instances[1].loadedUrl, /codec=h264/);
  assert.equal(p.failures(), 0);

  // 5. Fatal network errors recover up to 2 times then fail boundedly
  const swHls = p.instances[1];
  swHls.emit('error', { fatal: true, type: 'networkError', details: 'fragLoadError' });
  swHls.emit('error', { fatal: true, type: 'networkError', details: 'fragLoadError' });
  assert.equal(swHls.startLoadCalls, 2);
  assert.equal(p.failures(), 0);
  swHls.emit('error', { fatal: true, type: 'networkError', details: 'fragLoadError' });
  assert.equal(p.failures(), 1, 'persistent fatal error must be bounded');
  assert.equal(swHls.destroyed, true);

  // 6. Native HLS fallback (no hls.js / no MSE) returns direct index.m3u8 URL (never legacy part.mp4)
  const nativeCtx = makeHlsPreview({ window: { Hls: undefined, MediaSource: undefined } });
  assert.match(nativeCtx.ret, /^\/api\/playback-preview\/index\.m3u8\?.*at=10\.4/);
  assert.doesNotMatch(source, /\/api\/playback-preview\/part\.mp4/, 'legacy part.mp4 route must be completely removed');

  console.log('PASS: readySource budget, hls.js canonical headers, priority promotion, 409 SW fallback, and native HLS fallback');
})().catch(error=>{console.error(error);process.exitCode=1;});
