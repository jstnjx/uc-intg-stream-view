const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const code = fs.readFileSync(path.join(__dirname, '../web/viewer.js'), 'utf8');

function fixture(mode = 'transcode', initialScreen = 'on', native = false, background = '#000000') {
  const host = new EventTarget();
  host.screen = initialScreen;
  const document = new EventTarget();
  const style = {};
  document.documentElement = {style: {setProperty: (key, value) => {style[key] = value;}}};
  document.hidden = initialScreen === 'off';
  const windowEvents = new EventTarget();
  const canvas = { width: 480, height: 800, getContext: () => ({
    clearRect() {}, drawImage() {}
  }) };
  const status = {textContent: '', classList: {toggle() {}}};
  const image = native ? {tagName:'IMG', hidden:true, style:{}, src:'', removeAttribute(name) { if (name === 'src') this.src = ''; }} : null;
  document.getElementById = id => id === 'frame' ? canvas : id === 'native-frame' ? image : status;
  const timers = new Map();
  let timerId = 0;
  let reloads = 0;
  let requests = [];
  let sockets = [];
  let online = true;
  const intervals = new Map();
  const config = {source_mode: mode, fit: 'contain', token: 'token', background_color: background, native_active: true};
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
    clearTimeout(id) {timers.delete(id);}, setInterval(fn,delay) {intervals.set(delay,fn);},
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
  return {host,document,requests,sockets,tick,emit,screen,visible,image,canvas,style,config,intervals,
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


test('native renderer uses one multipart image request, and stops when display is off', async () => {
  const f = fixture('mjpeg', 'on', true);
  await f.tick();
  assert.match(f.image.src, /\/api\/mjpeg\/test\?viewer=.*token=token/);
  assert.equal(f.image.hidden, false);
  assert.equal(f.canvas.hidden, true);
  assert.ok(!f.requests.some(r => r.url.includes('/api/frame/')));
  f.screen('off');
  assert.equal(f.image.src, '');
  f.screen('on'); await f.tick();
  assert.match(f.image.src, /\/api\/mjpeg\//);
});

test('native image failure switches to the existing canvas transport', async () => {
  const f = fixture('transcode', 'on', true);
  await f.tick();
  f.image.onerror();
  await f.tick();
  assert.equal(f.image.src, '');
  assert.equal(f.image.hidden, true);
  assert.equal(f.canvas.hidden, false);
  assert.ok(f.requests.some(r => r.url.includes('/api/frame/')));
});

for (const native of [true, false]) {
  test(`background applies to ${native ? 'native' : 'canvas'} and changes live without reconnect`, async () => {
    const f = fixture('mjpeg', 'on', native, '#123456');
    await f.tick();
    assert.equal(f.style['--stream-background'], '#123456');
    const before = f.image?.src;
    const frame = f.requests.find(r => r.url.includes('/api/frame/'));
    f.config.background_color = '#654321';
    await f.intervals.get(5000)();
    assert.equal(f.style['--stream-background'], '#654321');
    if (native) assert.equal(f.image.src, before);
    else assert.equal(frame.signal.aborted, false);
    f.config.background_color = 'invalid';
    await f.intervals.get(5000)();
    assert.equal(f.style['--stream-background'], '#000000');
  });
}


test('native image fitting is centered for every mode and updates without reconnect', async () => {
  const f = fixture('mjpeg', 'on', true);
  await f.tick();
  const src = f.image.src;
  for (const [mode, expected] of [['contain','contain'],['cover','cover'],['stretch','fill'],['invalid','contain']]) {
    f.config.fit = mode;
    await f.intervals.get(5000)();
    assert.equal(f.image.style.objectFit, expected);
    assert.equal(f.image.style.objectPosition, '50% 50%');
    assert.equal(f.image.src, src);
  }
});
