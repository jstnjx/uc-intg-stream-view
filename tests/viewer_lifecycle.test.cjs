const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../web/viewer.js'), 'utf8');

function fixture(mode = 'transcode', initialScreen = 'on') {
  const host = new EventTarget();
  host.screen = initialScreen;
  const document = new EventTarget();
  document.hidden = initialScreen === 'off';
  const windowEvents = new EventTarget();
  const canvas = { width: 480, height: 800, getContext: () => ({
    fillRect() {}, drawImage() {}
  }) };
  const status = {textContent: '', classList: {toggle() {}}};
  document.getElementById = id => id === 'frame' ? canvas : status;
  const timers = new Map();
  let timerId = 0;
  let reloads = 0;
  let requests = [];
  let sockets = [];
  let online = true;
  const config = {source_mode: mode, fit: 'contain', token: 'token'};
  const location = { pathname: '/view/test', search: '', origin: 'http://remote:9312',
    protocol: 'http:', reload: () => { reloads++; } };
  class Socket {
    static OPEN = 1;
    constructor(url) { this.url = url; this.readyState = 1; this.closed = false; sockets.push(this); }
    close() { this.closed = true; }
    send() {}
  }
  const fetch = async (url, {signal}) => {
    requests.push({url, signal});
    if (!online) throw new Error('offline');
    if (url.includes('/config')) return {ok:true,status:200,blob:async()=>new Blob([JSON.stringify(config)])};
    return new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('aborted')), {once:true}));
  };
  const context = { window: {deviceHost:host,devicePixelRatio:1}, document, location,
    URL, URLSearchParams, AbortController, WebSocket:Socket, Blob, Date, Math, JSON,
    innerWidth:480,innerHeight:800, fetch,
    addEventListener: windowEvents.addEventListener.bind(windowEvents),
    setTimeout(fn,delay) { const id=++timerId; timers.set(id,{fn,delay}); return id; },
    clearTimeout(id) {timers.delete(id);}, setInterval() {},
    console };
  vm.runInNewContext(code,context);
  async function tick(maxDelay = 1000) {
    const ready = [...timers].filter(([,t])=>t.delay<=maxDelay);
    for (const [id,t] of ready) { if(timers.delete(id)) t.fn(); }
    await new Promise(resolve=>setImmediate(resolve));
  }
  function emit(target,name) {target.dispatchEvent(new Event(name));}
  function screen(state) {host.screen=state; emit(host,'screenchange');}
  function visible(value) {document.hidden=!value;emit(document,'visibilitychange');}
  return {host,document,requests,sockets,tick,emit,screen,visible,
    setOnline(value){online=value;}, get reloads(){return reloads;}};
}

for (const mode of ['transcode','mjpeg']) {
  test(mode + ' stops on display off and reloads only once after network returns from standby', async()=>{
    const f=fixture(mode);
    await f.tick();
    assert.equal(f.requests.filter(r=>r.url.includes('/config')).length,1);
    const oldFrame = f.requests.find(r=>r.url.includes('/api/frame/'));
    assert.ok(oldFrame);
    assert.equal(f.sockets.length,0);
    f.screen('off'); f.visible(false);
    f.emit(f.document,'freeze'); f.emit(f.host,'suspend');
    assert.equal(oldFrame.signal.aborted,true);
    f.setOnline(false);
    f.emit(f.document,'resume'); f.emit(f.host,'resume');
    await f.tick();
    assert.equal(f.reloads,0);
    f.screen('on'); f.visible(true);
    await f.tick();
    assert.equal(f.reloads,0);
    f.setOnline(true);
    await f.tick();
    assert.equal(f.reloads,1);
    f.emit(f.host,'resume'); await f.tick();
    assert.equal(f.reloads,1);
  });
}

test('initial screen off prevents network activity; display-on alone reconnects without full reload',async()=>{
  const f=fixture('transcode','off');
  await f.tick();
  assert.equal(f.requests.length,0);
  f.screen('on'); f.visible(true);
  await f.tick();
  assert.ok(f.requests.some(r=>r.url.includes('/api/frame/')));
  assert.equal(f.reloads,0);
});
