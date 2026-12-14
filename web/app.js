/* 帧藏 · 前端 */

/* ---------------- 多用户会话 ----------------
   单用户口令模式（MULTI=false）下这段完全不生效；
   多用户模式下：接口返回 not_login / expired 时把页面带去登录或账号页，
   顶栏显示「我的」「后台」入口。 */
let MULTI_MODE = false;
const _rawFetch = window.fetch.bind(window);
window.fetch = async function (input, init) {
  init = Object.assign({}, init || {});
  if (!init.credentials) init.credentials = 'same-origin';
  const r = await _rawFetch(input, init);
  if (MULTI_MODE && r.status === 401) {
    let j = null;
    try { j = await r.clone().json(); } catch (e) { }
    if (j && j.error === 'not_login') {
      location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
    } else if (j && j.error === 'expired') {
      location.href = '/account?expired=1';
    }
  }
  return r;
};

(async function initSession() {
  try {
    const r = await _rawFetch('/health', { credentials: 'same-origin' });
    const j = await r.json();
    MULTI_MODE = !!j.multi;
    const settings = document.getElementById('btnSettings');
    // 「素材储存目录」所有用户都能改：各人存在自己那份配置里，互不影响
    if (settings) settings.hidden = false;
    if (!MULTI_MODE) return;
    const me = await refreshBadge();
    const ad = document.getElementById('btnAdmin');
    if (ad && me && me.is_admin) {
      ad.hidden = false;
      ad.onclick = () => { openFrame('/admin', '管理后台'); };
    }
  } catch (e) { }
})();

/* —— 管理后台 / 个人中心：弹层 iframe ——
   盖在当前页上方，主页面不卸载，音乐继续放，影视弹窗的心跳也不断。 */
function openFrame(url, title) {
  const m = document.getElementById('frameModal');
  const f = document.getElementById('fmFrame');
  const t = document.getElementById('fmTitle');
  if (!m || !f) { location.href = url; return; }
  if (t) t.textContent = title || '';
  m.hidden = false;
  if (f.getAttribute('src') !== url) f.setAttribute('src', url);
}
function closeFrame() {
  const m = document.getElementById('frameModal');
  const f = document.getElementById('fmFrame');
  if (m) m.hidden = true;
  if (f) f.setAttribute('src', 'about:blank');
}
(function bindFrameModal() {
  const m = document.getElementById('frameModal');
  const f = document.getElementById('fmFrame');
  if (!m || !f) return;
  m.addEventListener('click', (e) => { if (e.target === m) closeFrame(); });
  const b = document.getElementById('fmBack');
  if (b) b.onclick = closeFrame;
  window.addEventListener('message', (e) => { if (e.data === 'close-frame') closeFrame(); });
  f.addEventListener('load', () => {
    let p = '';
    try { p = f.contentWindow.location.pathname; } catch (err) { return; }
    if (!p || p === 'about:blank') return;
    if (p === '/') { closeFrame(); return; }                  // 点「进资产库」= 关掉弹层
    if (p === '/login' || p === '/license') {                  // 退出登录 / 需要激活
      const q = f.contentWindow.location.search || '';
      closeFrame();
      location.href = p + q;
    }
  });
})();

/* 客户端版更新：先弹窗提醒 → 用户同意后后台静默更新（不关窗口/不打断使用）
   → 新服务起来后弹窗提示按 Ctrl+F5 刷新。安装路径、素材库和用户数据都不动。 */
const UPDATE_STATE = {
  checking: false, timer: null, busy: false, ver: '',
  downSince: 0, prompted: '', acking: false,
};

function updBar(html) {
  const el = document.getElementById('updBar');
  if (!el) return;
  if (!html) { el.hidden = true; el.innerHTML = ''; return; }
  el.innerHTML = html;
  el.hidden = false;
}

function updFmt(n) {
  n = Number(n) || 0;
  return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB';
}

function updModalHide() {
  const m = document.getElementById('updModal');
  if (m) m.hidden = true;
}

function updModalShow(title, bodyHtml, buttons) {
  let m = document.getElementById('updModal');
  if (!m) {
    m = document.createElement('div');
    m.id = 'updModal';
    m.className = 'modal';
    document.body.appendChild(m);
  }
  const acts = (buttons || []).map((b, i) =>
    `<button class="btn${b.ghost ? ' ghost' : ''}" id="updAct${i}" style="flex:1">${b.label}</button>`).join('');
  m.innerHTML = `<div class="modalBox" style="width:min(460px,92vw)">
    <div class="modalHead"><span>${esc(title || '')}</span></div>
    <div class="modalBody">
      ${bodyHtml || ''}
      <div style="display:flex;gap:8px;margin-top:12px">${acts}</div>
    </div>
  </div>`;
  m.hidden = false;
  (buttons || []).forEach((b, i) => {
    const el = m.querySelector('#updAct' + i);
    if (el) el.onclick = () => { if (b.onclick) b.onclick(); };
  });
}

function updPrompt(dd) {
  UPDATE_STATE.prompted = String(dd.latest || '');
  const note = String(dd.notes || '').trim();
  updModalShow('发现新版本 v' + (dd.latest || ''), `
    <div style="font-size:13px;line-height:1.9;color:#c7d0da">
      当前版本 <b>v${esc(dd.current || '')}</b>，新版本 <b style="color:#e2b25a">v${esc(dd.latest || '')}</b>。<br>
      更新会在后台静默完成，不打断你正在做的事；安装目录、素材库和你保存的账号/设置都保持不变。更新完成后会再提示你刷新。
      ${note ? `<div style="margin-top:8px;color:#9aa3ad;white-space:pre-wrap">${esc(note)}</div>` : ''}
    </div>`, [
      { label: '立即更新', onclick: () => { updModalHide(); updStart(dd.latest || '', dd); } },
      { label: '稍后', ghost: true, onclick: () => updModalHide() },
    ]);
}

async function checkVersionUpdate(manual, el) {
  if (UPDATE_STATE.checking) return;
  UPDATE_STATE.checking = true;
  const old = el ? el.textContent : '';
  if (manual && el) { el.disabled = true; el.textContent = '检查中…'; }
  try {
    const rr = await _rawFetch('/api/update/check');
    const dd = await rr.json();
    if (!dd || !dd.ok) {
      if (manual) toast('连不上授权中心，暂时查不了（不影响使用）');
      return;
    }
    if (!dd.has_new) {
      if (manual) toast('已是最新版本 v' + (dd.current || ''));
      return;
    }
    if (!manual && UPDATE_STATE.prompted === String(dd.latest || '')) return;
    if (UPDATE_STATE.busy) return;
    updPrompt(dd);
  } catch (e) {
    if (manual) toast('检查更新失败：' + e);
  } finally {
    UPDATE_STATE.checking = false;
    if (el) { el.disabled = false; el.textContent = old; }
  }
}

function updErrorModal(d) {
  updModalShow('更新没有完成', `
    <div style="font-size:13px;line-height:1.85;color:#c7d0da">
      ${esc(d.msg || '自动更新失败')}<br>
      旧版本和你的数据都还在；可以重试，或到官网下载安装包手动覆盖安装。
    </div>`, [
      { label: '重试', onclick: () => { updModalHide(); updStart(d.version || UPDATE_STATE.ver || '', d); } },
      { label: '知道了', ghost: true, onclick: () => { updModalHide(); updAck(); } },
    ]);
}

function updDoneModal(d) {
  updModalShow('更新完成', `
    <div style="font-size:13px;line-height:1.9;color:#c7d0da">
      已更新到 <b style="color:#e2b25a">v${esc(d.version || '')}</b>，程序已在后台切换完成，帧藏窗口不需要关闭。<br>
      请按 <b style="color:#e2b25a">Ctrl + F5</b> 刷新页面，即可体验新版本。
    </div>`, [
      { label: '知道了', onclick: () => { updModalHide(); updAck(); } },
    ]);
}

async function updAck() {
  if (UPDATE_STATE.acking) return;
  UPDATE_STATE.acking = true;
  try { await _rawFetch('/api/update/ack', { method: 'POST' }); } catch (e) {}
  UPDATE_STATE.acking = false;
}

async function updStart(ver, dd) {
  if (UPDATE_STATE.busy) return;
  UPDATE_STATE.busy = true;
  UPDATE_STATE.ver = String(ver || '');
  UPDATE_STATE.downSince = 0;
  updBar('<span class="updTxt">正在准备更新 v' + esc(ver || '') + '…</span>' +
    '<span class="updTxt sub">可以继续用，不需要关闭窗口</span>');
  try {
    const r = await _rawFetch('/api/update/download', { method: 'POST' });
    const d = await r.json();
    if (!d || !d.ok) {
      UPDATE_STATE.busy = false;
      updErrorModal({ version: ver, msg: '更新没有启动：' + ((d && d.msg) || '未知原因') });
      return;
    }
    if (d.version) UPDATE_STATE.ver = String(d.version);
    updPoll();
  } catch (e) {
    UPDATE_STATE.busy = false;
    updErrorModal({ version: ver, msg: '更新没有启动：' + String(e) });
  }
}

function updProgressText(d) {
  const pct = Math.max(0, Math.min(100, Number(d.pct) || 0)).toFixed(0) + '%';
  const sub = d.total ? (' · ' + updFmt(d.got) + '/' + updFmt(d.total)) : '';
  if (d.status === 'downloading') return { txt: '正在后台下载 v' + esc(d.version || '') + '…', pct: pct + sub };
  if (d.status === 'verifying') return { txt: '正在校验更新包…', pct: pct };
  if (d.status === 'extracting') return { txt: '正在准备新版本文件…', pct: pct };
  if (d.status === 'applying') return { txt: '正在切换到新版本，页面不需要关闭，请稍候…', pct: '100%' };
  return { txt: '正在更新…', pct: '' };
}

function updHandleState(d, resume) {
  if (!d || !d.status) return;
  if (d.status === 'downloading' || d.status === 'verifying' || d.status === 'extracting' || d.status === 'applying') {
    UPDATE_STATE.busy = true;
    UPDATE_STATE.downSince = 0;
    if (d.version) UPDATE_STATE.ver = String(d.version);
    const p = updProgressText(d);
    updBar('<span class="updTxt">' + p.txt + '</span>' +
      '<span class="updPct">' + esc(p.pct) + '</span>' +
      '<span class="updTxt sub">可以继续用，更新不会打断你</span>');
    clearTimeout(UPDATE_STATE.timer);
    UPDATE_STATE.timer = setTimeout(updPoll, 800);
    return;
  }
  if (d.status === 'done') {
    UPDATE_STATE.busy = false;
    clearTimeout(UPDATE_STATE.timer);
    updBar('');
    updDoneModal(d);
    return;
  }
  if (d.status === 'error') {
    UPDATE_STATE.busy = false;
    clearTimeout(UPDATE_STATE.timer);
    updBar('');
    updErrorModal(d);
    return;
  }
  if (resume && d.status === 'idle') return;
}

async function updPoll() {
  clearTimeout(UPDATE_STATE.timer);
  let d = null;
  try {
    const r = await _rawFetch('/api/update/progress');
    if (r && r.ok) d = await r.json();
  } catch (e) {}
  if (!d) {
    if (!UPDATE_STATE.busy) return;
    if (!UPDATE_STATE.downSince) UPDATE_STATE.downSince = Date.now();
    const sec = Math.round((Date.now() - UPDATE_STATE.downSince) / 1000);
    updBar('<span class="updTxt">正在切换到新版本，页面不需要关闭，请稍候…</span>' +
      '<span class="updPct">' + sec + 's</span>');
    if (sec > 90) {
      UPDATE_STATE.busy = false;
      updBar('');
      updErrorModal({ version: UPDATE_STATE.ver, msg: '更新服务长时间没有响应，请重新打开帧藏查看更新结果' });
      return;
    }
    UPDATE_STATE.timer = setTimeout(updPoll, 1000);
    return;
  }
  UPDATE_STATE.downSince = 0;
  updHandleState(d, false);
}

async function updResume() {
  try {
    const r = await _rawFetch('/api/update/progress');
    if (!r.ok) return false;
    const d = await r.json();
    if (!d || !d.status || d.status === 'idle') return false;
    if (d.status === 'done') { updDoneModal(d); return true; }
    if (d.status === 'error') { updErrorModal(d); return true; }
    if (d.status === 'downloading' || d.status === 'verifying' ||
        d.status === 'extracting' || d.status === 'applying') {
      UPDATE_STATE.busy = true;
      UPDATE_STATE.downSince = 0;
      updHandleState(d, true);
      return true;
    }
  } catch (e) {}
  return false;
}

(async function initVersionChip() {
  const el = document.getElementById('btnVer');
  if (!el || MULTI_MODE) return;
  let info = null;
  try {
    const r = await _rawFetch('/api/license/status');
    if (!r.ok) return;
    info = await r.json();
  } catch (e) { return; }
  if (!info || !info.client) return;
  el.hidden = false;
  el.textContent = 'v' + (info.version || '');
  // 授权话术只认账号中心：以前这里读 /api/license/status 的 status.msg，
  // 会在顶栏显示「试用中，还剩 N 天」，跟个人中心的「永久 / 不限」打架。
  el.title = '检查新版本';
  try {
    const r2 = await _rawFetch('/api/auth/me', { credentials: 'same-origin' });
    if (r2.ok) {
      const me = await r2.json();
      const forever = !!(me.is_admin || me.expires_at === '永久' || me.days_left >= 9999);
      const days = (typeof me.days_left === 'number') ? me.days_left : null;
      el.title = forever ? '已授权 · 永久'
        : (days === null ? '已授权'
        : (days > 0 ? ('已授权 · 剩 ' + days + ' 天') : '授权已到期'));
    }
  } catch (e) {}
  el.onclick = () => checkVersionUpdate(true, el);
  setTimeout(async () => {
    const resumed = await updResume();
    if (!resumed) checkVersionUpdate(false, el);
  }, 3500);
})();

/* 顶栏最右的头像按钮：有头像显示头像，没有就显示昵称首字 */
function paintBadge(me) {
  const ab = document.getElementById('btnAccount');
  if (!ab) return;
  ab.hidden = false;
  ab.title = '个人信息';
  ab.onclick = () => { openFrame('/account', '个人中心'); };
  const nick = (me.nick || me.display || me.username || '').trim();
  if (me.has_avatar) {
    ab.innerHTML = '<img src="/api/auth/avatar?v=' + Date.now() + '" alt="">';
    ab.style.fontSize = '0';
  } else {
    const c = nick.charAt(0);
    ab.textContent = /[\u4e00-\u9fa5A-Za-z]/.test(c) ? c.toUpperCase() : '我';
    ab.style.fontSize = '13px';
  }
  // 到期/快到期时给个红圈提醒
  const warn = !me.ok || (me.days_left !== null && me.days_left !== undefined && me.days_left >= 0 && me.days_left <= 3);
  ab.style.borderColor = warn ? '#c4574f' : '#3b3527';
}

async function refreshBadge() {
  try {
    const r = await _rawFetch('/api/auth/me', { credentials: 'same-origin' });
    if (!r.ok) return null;
    const me = await r.json();
    paintBadge(me);
    return me;
  } catch (e) { return null; }
}

/* 从用户中心/后台切回来时重新拉一次，昵称和头像立刻同步 */
window.addEventListener('focus', () => { if (MULTI_MODE) refreshBadge(); });
document.addEventListener('visibilitychange', () => {
  if (MULTI_MODE && document.visibilityState === 'visible') refreshBadge();
});

const KINDS = [
  { key: 'image', label: '图片' },
  { key: 'video', label: '视频' },
  { key: 'audio', label: '音乐' },
  { key: 'link', label: '链接' },
  { key: 'skill', label: 'skill' },
  { key: 'doc', label: '文档' },
  // 这三个是「板块页」：不按类型过滤，也没有条目数，点进去各是一整块内容
  { key: 'clean', label: '空间管理', pane: true },
  { key: 'ai', label: 'AI', pane: true },
  { key: 'film', label: '影视', pane: true },
];
/* 界面偏好：影视入口默认关，可在「设置 → 界面」里打开 */
function uiExtrasOn() {
  try { return localStorage.getItem('zc.showExtras') === '1'; } catch (e) { return false; }
}
function applyExtrasVisibility() {
  const on = uiExtrasOn();
  const tab = document.querySelector('#kindTabs .kindtab[data-kind="film"]');
  if (tab) tab.hidden = !on;
  return on;
}
const KIND_LABEL = { image: '图片', video: '视频', audio: '音乐', link: '链接', skill: 'skill', doc: '文档', clean: '空间管理', ai: 'AI', film: '影视', web: '网页' };
const PANE_KINDS = ['clean', 'ai', 'film', 'web'];
const isPaneKind = (k) => PANE_KINDS.indexOf(k) >= 0;

/* ---------------- 标签即文件夹：本机同步服务 zcsync ----------------
   帧藏主体是打包好的，前端在 WebView2 里碰不到文件系统，所以「建目录 / 挪文件 /
   删空目录」这三件事交给随包附带的 tools\zcsync\zcsync.js（Node 本机服务）：只监听 127.0.0.1:8951，
   带 token，所有路径必须落在库根之内。服务没开就整段降级，不挡主流程。 */
const ZC_SYNC = { url: 'http://127.0.0.1:8951', token: 'zc-sync-2026-local', down: false };
async function zcSync(path, body) {
  if (ZC_SYNC.down) return null;
  try {
    const r = await fetch(ZC_SYNC.url + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ZCSync-Token': ZC_SYNC.token },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json();
    if (j && !j.ok && j.error) console.warn('[zcsync]', path, j.error);
    return j;
  } catch (e) {
    ZC_SYNC.down = true;
    console.warn('[zcsync] 服务没连上，标签目录同步暂停：', e && e.message);
    return null;
  }
}
const zcEnsure = (kind, type, tag) => zcSync('/ensure', { kind, type: type || '', tag: tag || '' });
const zcRmdir = (kind, type, tag, mode) => zcSync('/rmdir', { kind, type: type || '', tag: tag || '', mode: mode || 'merge' });
const zcMove = (ids, kind, type, tag) => zcSync('/move', { ids, kind, type: type || '', tag: tag || '' });

/** 一条记录该落在哪个子目录：优先用这次刚加的标签，没有就用它已有的第一个标签 */
function zcTagFor(it, added) {
  if (added && added.length) return added[added.length - 1];
  const t = (it && it.tags) || [];
  return t.length ? t[0] : '';
}

/** 把一批 id 按各自的 kind/type/tag 分组挪进对应目录（只在 image/video/audio 里生效） */
async function zcMoveIds(ids, opts) {
  const list = (ids || []).map(Number).filter(Boolean);
  const movedAll = { moved: [], failed: [] };
  if (!list.length) return movedAll;
  const groups = {};
  const snap = (opts && opts.snapshot) || null;   // 列表已经重载过也能按快照分组
  list.forEach(id => {
    const it = snap ? (snap[id] || null) : (state.items.find(x => x.id === id) || null);
    if (!it) return;
    const k = it.kind || state.kind || 'image';
    if (['image', 'video', 'audio'].indexOf(k) < 0) return;
    const type = (opts && opts.type !== undefined && opts.type !== null) ? opts.type : (it.type || '');
    const tag = zcTagFor(it, opts && opts.tags);
    const key = k + '\u0001' + type + '\u0001' + tag;
    if (!groups[key]) groups[key] = { kind: k, type, tag, ids: [] };
    groups[key].ids.push(id);
  });
  for (const key of Object.keys(groups)) {
    const g = groups[key];
    const r = await zcSync('/move', { ids: g.ids, kind: g.kind, type: g.type || '', tag: g.tag || '' });
    if (r && r.moved) { movedAll.moved = movedAll.moved.concat(r.moved); }
    if (r && r.failed) { movedAll.failed = movedAll.failed.concat(r.failed); }
  }
  return movedAll;
}

const state = {
  q: '', kind: 'image', type: '', tag: '', searchAll: false,
  sort: (() => { try { return localStorage.getItem('lib.sort') || 'new'; } catch (x) { return 'new'; } })(),
  fav: false, promptOnly: false,
  offset: 0, limit: 60, items: [], cur: -1, loading: false, done: false,
  scanTimer: null, upKind: 'image',
};
// 新建弹窗当前在加什么：'type' 新建用途（第二行）/ 'sub' 新建子标签（第三行）
let ADD_MODE = 'type';

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

function zcNativeHost() {
  return window.chrome && window.chrome.webview && window.chrome.webview.hostObjects &&
    window.chrome.webview.hostObjects.zcHost;
}
const STORAGE = { path: '', install_dir: '' };
function paintStorageInfo() {
  const root = (STORAGE.path || '').replace(/[\\/]+$/, '');
  const audio = $('audioMoveRoot');
  if (audio) audio.textContent = root ? root + '\\音乐\\<文件夹>\\' : '素材库\\音乐\\<文件夹>\\';
  const doc = $('docStorageRoot');
  if (doc) doc.textContent = root ? root + '\\文档\\' : '素材库\\文档\\';
}
async function loadStorageInfo() {
  const r = await jfetch('/api/settings/storage');
  STORAGE.path = (r && r.path) || '';
  STORAGE.install_dir = (r && r.install_dir) || '';
  paintStorageInfo();
  return STORAGE;
}
async function openStorageSettings() {
  try { await loadStorageInfo(); } catch (e) { toast('读取目录失败：' + e.message); return; }
  $('storagePath').value = STORAGE.path;
  $('storageInstall').textContent = STORAGE.install_dir ? '程序安装目录：' + STORAGE.install_dir : '';
  const mb = $('migBox'); if (mb) mb.hidden = true;
  const f = $('migFill'); if (f) f.style.width = '0%';
  $('storageModal').hidden = false;
}
function closeStorageSettings() { $('storageModal').hidden = true; }
async function browseStorage() {
  const host = zcNativeHost();
  if (!host) return toast('原生客户端里才能直接选择文件夹，也可以手动填写完整路径');
  try {
    const selected = await host.PickFolder($('storagePath').value.trim() || STORAGE.path || '');
    if (selected) $('storagePath').value = selected;
  } catch (e) { toast('选择文件夹失败：' + e); }
}
async function saveStorage() {
  const path = $('storagePath').value.trim();
  if (!path) return toast('请先选择素材储存目录');
  const norm = (s) => (s || '').replace(/[\\/]+$/, '').toLowerCase();
  if (STORAGE.path && norm(path) === norm(STORAGE.path)) {
    closeStorageSettings();
    return toast('目录没变，素材还在这里', 2600);
  }
  const btn = $('storageSave');
  const box = $('migBox'), txt = $('migTxt'), fill = $('migFill');
  btn.disabled = true;
  btn.textContent = '正在搬迁…';
  if (box) box.hidden = true;
  try {
    const r = await jfetch('/api/settings/storage', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, migrate: true }),
    });
    STORAGE.path = r.path || path;
    paintStorageInfo();
    if (r.migrating) {
      if (box) box.hidden = false;
      if (txt) txt.textContent = '正在把旧文件搬到新目录…';
      const done = await pollMigrate(txt, fill);
      closeStorageSettings();
      if (done && done.failed) toast('搬迁完成，但有 ' + done.failed + ' 个文件没搬动（可能正被占用），原位置已保留', 6000);
      else toast('已换到新目录，旧文件全部搬过去了（' + ((done && done.moved) || 0) + ' 个）', 4200);
      try { await loadItems(true); } catch (e) {}
      return;
    }
    closeStorageSettings();
    toast('素材储存目录已保存', 3000);
  } catch (e) { toast('保存目录失败：' + e.message, 4600); }
  finally { btn.disabled = false; btn.textContent = '保存目录'; }
}
// 搬迁进度：搬完（running=false）才返回，中间把进度画在弹窗里
async function pollMigrate(txt, fill) {
  for (let i = 0; i < 3600; i++) {
    let d = null;
    try { d = await jfetch('/api/settings/storage/migrate'); } catch (e) { d = null; }
    if (d) {
      const total = Number(d.total) || 0, done = Number(d.done) || 0;
      if (txt) {
        txt.textContent = total
          ? ('搬运中 ' + done + ' / ' + total + (d.skipped ? '（重复跳过 ' + d.skipped + '）' : ''))
          : '正在准备搬运…';
      }
      if (fill) fill.style.width = (total ? Math.min(100, Math.round(done * 100 / total)) : 3) + '%';
      if (!d.running) return d;
    }
    await new Promise(r => setTimeout(r, 700));
  }
  return null;
}
loadStorageInfo().catch(() => {});

/* 打开外部链接用哪个浏览器：只给两个选项 —— 系统默认 / 自选。
   「自选」会弹 Windows 文件对话框让你自己挑程序（桌面上那个快捷方式也算，
   后端会解成真实 exe），选一次记住，下次不用再挑。 */
let OPEN_WITH = (() => { try { return localStorage.getItem('valib.openWith') || ''; } catch (x) { return ''; } })();
let OPEN_WITH_NAME = (() => { try { return localStorage.getItem('valib.openWithName') || ''; } catch (x) { return ''; } })();
const PICK_BROWSER = '__pick__';

function openWithLabel() {
  if (!OPEN_WITH) return '自选浏览器…（挑程序）';
  let nm = OPEN_WITH_NAME;
  if (!nm) {                                  // 早先只存了路径：拿文件名兜一下，别显示「已选」这种空话
    const m = String(OPEN_WITH).match(/([^\\\/]+?)(\.exe|\.lnk)?$/i);
    nm = (m && m[1]) || '已选';
  }
  return '自选浏览器：' + nm;
}

function renderOpenWith(sel) {
  sel.innerHTML = '<option value="">系统默认浏览器</option>' +
                  '<option value="' + PICK_BROWSER + '">' + esc(openWithLabel()) + '</option>';
  sel.value = OPEN_WITH ? PICK_BROWSER : '';
}

async function pickBrowser() {
  try {
    const r = await fetch('/api/pick_browser', { method: 'POST', credentials: 'same-origin' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error((d && d.detail) || '选择失败');
    if (!d.ok) {
      if (d.why && d.why !== 'cancel') toast(d.why, 4600);   // 选到了但解不出程序，说清原因
      return false;
    }
    OPEN_WITH = d.path || '';
    OPEN_WITH_NAME = d.name || '';
    try {
      localStorage.setItem('valib.openWith', OPEN_WITH);
      localStorage.setItem('valib.openWithName', OPEN_WITH_NAME);
    } catch (x) {}
    toast('以后就用 ' + (OPEN_WITH_NAME || '这个浏览器') + ' 打开链接', 1800);
    return true;
  } catch (e) {
    toast('选择失败：' + e.message, 3000);
    return false;
  }
}

async function openUrlIn(url, browser) {
  try {
    const r = await fetch('/api/open_url?url=' + encodeURIComponent(url) +
                          '&browser=' + encodeURIComponent(browser || ''), { credentials: 'same-origin' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error((d && d.detail) || '打不开');
    toast(d.how === 'browser' ? '已用所选浏览器打开' : '已用系统默认浏览器打开', 1800);
  } catch (e) {
    toast('打开失败：' + e.message, 3200);
  }
}

/* 浏览器选择放在「链接」页签的工具栏上（不放抽屉里）：选一次就记住 */
function initLinkOpenWith() {
  const sel = $('linkOpenWith');
  if (!sel) return;
  if (!sel.dataset.ready) {
    sel.dataset.ready = '1';
    sel.onchange = async () => {
      if (sel.value === PICK_BROWSER) {
        const ok = await pickBrowser();
        renderOpenWith(sel);
        if (!ok) {
          toast(OPEN_WITH ? ('还是用 ' + OPEN_WITH_NAME + ' 打开') : '还没选浏览器，还是用系统默认的', 2200);
        }
        return;
      }
      OPEN_WITH = '';
      OPEN_WITH_NAME = '';
      try {
        localStorage.removeItem('valib.openWith');
        localStorage.removeItem('valib.openWithName');
      } catch (x) {}
      renderOpenWith(sel);
      toast('以后用系统默认浏览器打开链接', 1800);
    };
  }
  renderOpenWith(sel);
}

// 时长/体积格式化：全文件只此一处（历史上有过 2~3 份同名实现互相覆盖，已合并）
function fmtDur(sec) {
  sec = Math.round(Number(sec) || 0);
  if (!sec) return '—';
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const ss = String(s).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

function fmtSize(n) {
  n = Number(n) || 0;
  if (!n) return '';
  if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
  if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
  return Math.round(n / 1024) + ' KB';
}

function toast(msg, ms = 2400) {
  const t = $('toast');
  t.textContent = msg;
  // 播放条在底部常驻，提示压在它下面只会露出一个圆角边，字全被挡住；
  // 播控条露出来时把提示抬到它上面。
  const p = $('player');
  const lift = (p && !p.hidden) ? (p.offsetHeight + 22) : 30;
  t.style.bottom = Math.max(30, lift) + 'px';
  t.hidden = false;
  clearTimeout(t._h);
  t._h = setTimeout(() => { t.hidden = true; }, ms);
}

/* 看图灯箱：点开铺满屏幕，再点一下或按 Esc 退回原界面，不跳新页面 */
function openLightbox(src) {
  if (!src) return;
  $('lbImg').src = src;
  $('lightbox').hidden = false;
}
function closeLightbox() {
  $('lightbox').hidden = true;
  $('lbImg').removeAttribute('src');
}

/* ------------------------------------------------ 底部常驻播放条（全站唯一播放器） */
const PA = () => $('pAudio');
// mode: 'item' 本地库里的音乐 / 'url' 在线试听（第三方直链，经后端代理）
const P = { mode: '', id: null, loop: 0, _item: null, name: '', sub: '', source: '', queue: null, qi: -1, list: null, libQueue: null };
const PLAY_KEY = 'zc.lastMusic';

/* 播放条上的图标统一用线性 SVG，颜色跟「上一首 / 下一首」同一套（currentColor）。
   以前循环键是 🔁、音量键是 🔊 这类彩色 emoji，跟旁边的 ⏮ ⏭ 放在一起花得刺眼。 */
const P_SVG = (inner) => '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" ' +
  'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
  inner + '</svg>';
const P_ICON = {
  loopList: P_SVG('<path d="M4 9a5 5 0 0 1 5-5h9"/><path d="M15 1.6 18 4l-3 2.4"/>' +
                  '<path d="M20 15a5 5 0 0 1-5 5H6"/><path d="M9 22.4 6 20l3-2.4"/>'),
  loopOne: P_SVG('<path d="M4 9a5 5 0 0 1 5-5h9"/><path d="M15 1.6 18 4l-3 2.4"/>' +
                 '<path d="M20 15a5 5 0 0 1-5 5H6"/><path d="M9 22.4 6 20l3-2.4"/>' +
                 '<text x="12" y="15.2" font-size="8" font-family="inherit" fill="currentColor" ' +
                 'stroke="none" text-anchor="middle">1</text>'),
  loopOff: P_SVG('<path d="M4 12h14"/><path d="M15 8.5 18.5 12 15 15.5"/>'),
  vol2: P_SVG('<path d="M4 9.5h3.5L12 5.5v13L7.5 14.5H4z"/>' +
              '<path d="M15.5 9a4 4 0 0 1 0 6"/><path d="M18 6.6a7.4 7.4 0 0 1 0 10.8"/>'),
  vol1: P_SVG('<path d="M4 9.5h3.5L12 5.5v13L7.5 14.5H4z"/>' +
              '<path d="M15.5 9a4 4 0 0 1 0 6"/>'),
  vol0: P_SVG('<path d="M4 9.5h3.5L12 5.5v13L7.5 14.5H4z"/>' +
              '<path d="M16 9.5l5 5"/><path d="M21 9.5l-5 5"/>'),
};

/* 页面内所有发声体（音乐播放条 / 抽屉视频 / 抽屉试听）只允许一个在响 */
function pausePageMedia(except) {
  let stoppedAudio = false;
  ['pAudio', 'dVideo', 'dAudio'].forEach(id => {
    const el = document.getElementById(id);
    if (!el || el === except || el.paused) return;
    try { el.pause(); } catch (e) {}
    if (id === 'pAudio') stoppedAudio = true;
  });
  if (stoppedAudio) { try { updatePlayerUI(); } catch (e) {} }
}

/* 音乐和影视里的视频互斥：听歌时视频停，看片时音乐停 */
function activeFilmFrame() {
  return document.querySelector('#filmPane .panelFrame:not([hidden])') || $('filmFrame');
}
function filmPost(msg) {
  const fr = activeFilmFrame();
  try { if (fr && fr.contentWindow) fr.contentWindow.postMessage(msg, '*'); } catch (e) {}
}
/* 只发给动漫那个同源 iframe：切走标签让它把播放交给独立内核窗口，切回来搬回页面 */
function animePost(msg) {
  const fr = $('filmFrame');
  try { if (fr && fr.contentWindow) fr.contentWindow.postMessage(msg, '*'); } catch (e) {}
}
/* 音乐 / 抽屉视频起播时调用：动漫那个 iframe 里在放就直接按停 */
function pauseFilmSites() {
  filmPost({ zc: 'anime-pause' });
  if (window.__FILM_PAUSE_HOSTS) window.__FILM_PAUSE_HOSTS();   // B站/抖音/红果 三个宿主站点一起按停
  window.__FILM_PLAYING = false;
  window.__FILM_MPV = false;
}
(function bindAudioFilmMutex() {
  const a = $('pAudio');
  if (!a) return;
  a.addEventListener('play', () => {
    pausePageMedia(a);                                  // 抽屉里的视频/试听一起按停
    pauseFilmSites();                                   // 影视里所有分站按停
    filmPost({ zc: 'music-play' });
    mpvPause();                                         // 独立内核窗也按停（第一次会停、第二次不停的老问题就在这）
    // iframe 站收到的是上面那条 postMessage；再让当前影视 iframe 按停一次，音乐优先
    if (window.__BILI_PAUSE_NATIVE) window.__BILI_PAUSE_NATIVE();
  });
})();
/* 抽屉里点开视频 / 试听本地音乐时，把音乐播放条和影视一起按停（三个发声体互斥） */
(function bindDrawerMediaMutex() {
  ['dVideo', 'dAudio'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('play', () => {
      pausePageMedia(el);
      pauseFilmSites();
      filmPost({ zc: 'music-play' });
      mpvPause();                                       // 页面视频开播，独立内核窗让位
    });
  });
})();
/* 独立内核窗（切走标签后的 mpv 高清窗）与页面里的视频/音乐互斥。
   反向：页面视频一播就把内核按停；正向：内核在放，页面里的音乐和视频让位。
   靠轮询 /api/anime/mpv/state 兜底，因为内核窗可能不是从当前 iframe 起播的。 */
function mpvApi(action, value) {
  try {
    return fetch('/api/anime/mpv/ctl', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action, value: value })
    }).then(r => r.json()).catch(() => null);
  } catch (e) { return Promise.resolve(null); }
}
function mpvPause() { return mpvApi('pause'); }
window.__MPV_PAUSE = mpvPause;
(function watchMpvMutex() {
  let busy = false;
  setInterval(async () => {
    if (busy) return;
    busy = true;
    try {
      const s = await (await fetch('/api/anime/mpv/state')).json();
      if (s && s.active && !s.paused && !s.ended) {
        pausePageMedia(null);                 // 音乐 / 抽屉视频 / 试听全部让位
        if (typeof updatePlayerUI === 'function') { try { updatePlayerUI(); } catch (e) {} }
      }
    } catch (e) {}
    busy = false;
  }, 1500);
})();
window.addEventListener('message', (ev) => {
  const d = ev.data;
  if (!d) return;
  if (d.zc === 'anime-video-play') {
    window.__FILM_PLAYING = true;
    pausePageMedia(null);   // 影视开始播：音乐播放条 + 抽屉视频一起停
  } else if (d.zc === 'anime-video-pause') {
    window.__FILM_PLAYING = false;
  } else if (d.zc === 'anime-mpv-open') {
    // 切走标签时把这一集交给本地内核窗口接着放，页面这里只记状态
    window.__FILM_PLAYING = true;
    window.__FILM_MPV = true;
  } else if (d.zc === 'anime-mpv-close') {
    window.__FILM_MPV = false;
    window.__FILM_PLAYING = false;
  }
});
const PMODES = ['列表循环', '单曲循环', '播完停止'];
// 自定义播放列表：all=全部列表，sel=当前选中，items=当前列表里的歌
const PL = { all: [], sel: 0, items: [], online: [] };
let drawerItem = null;          // 详情抽屉里当前打开的那一条

function fmtClock(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function audioQueue() {
  // 从播放列表发起的播放：上一首/下一首只在这个列表里转，循环听
  if (P.list && P.list.length) return P.list;
  // 库里的歌：在音乐页签时按当前库的顺序走，并且记一份快照；
  // 切到别的页签后 state.items 换成别的内容，这里用快照继续循环，不会断。
  const cur = (state.items || []).filter(x => x.kind === 'audio');
  if (state.kind === 'audio') {
    if (cur.length) P.libQueue = cur.slice();
    return cur;
  }
  if (P.libQueue && P.libQueue.length) return P.libQueue;
  return cur;
}

function playStateIds(arr) {
  return (arr || []).map(x => (x && typeof x === 'object') ? Number(x.id) : Number(x)).filter(Boolean);
}
let _playSaveAt = 0;
let _restoringPlay = false;
function savePlayState(force) {
  try {
    if (_restoringPlay) return;
    if (P.mode !== 'item' || !P.id) return;
    const now = Date.now();
    if (!force && now - _playSaveAt < 1000) return;
    _playSaveAt = now;
    const a = PA();
    localStorage.setItem(PLAY_KEY, JSON.stringify({
      id: P.id,
      t: Number(a.currentTime) || 0,
      playing: !a.paused && !a.ended,
      loop: Number(P.loop) || 0,
      list: (P.list && P.list.length) ? playStateIds(P.list) : null,
      queue: (!P.list || !P.list.length) ? playStateIds(P.libQueue || []) : null,
    }));
  } catch (e) { /* 存不上不影响播放 */ }
}
function clearPlayState() { try { localStorage.removeItem(PLAY_KEY); } catch (e) {} }

function syncPlayingCard() {
  document.querySelectorAll('#grid .card.playing')
    .forEach(c => c.classList.remove('playing'));
  if (P.mode !== 'item' || !P.id) return;
  const c = document.querySelector(`#grid .card[data-id="${P.id}"]`);
  if (c) c.classList.add('playing');
}

function updatePlayerUI() {
  const a = PA();
  const on = !!P.mode;
  $('player').hidden = !on;
  document.body.classList.toggle('has-player', on);
  if (isPaneKind(state.kind)) fitPane();
  keepBottomIfNear();
  if (!on) return;
  $('pName').textContent = P.name || '';
  $('pSub').textContent = P.sub || '';
  $('pToggle').textContent = a.paused ? '▶' : '⏸';
  $('player').classList.toggle('playing', !a.paused);
  $('pLoop').innerHTML = [P_ICON.loopList, P_ICON.loopOne, P_ICON.loopOff][P.loop];
  $('pLoop').title = '循环模式：' + PMODES[P.loop];
  $('pLoop').classList.toggle('on', P.loop !== 2);
  syncPlayingCard();
  // 播放条上的 ＋ ：金色表示这首已经在当前列表里
  const fav = $('pFav');
  if (fav) {
    const inList = P.mode === 'item' && P.id && (PL.items || []).some(x => x.id === P.id);
    fav.textContent = '＋';
    fav.classList.toggle('on', !!inList);
    fav.title = inList ? '这首在当前列表里（点一下换列表）' : '加到播放列表（点一下选列表）';
  }
  document.querySelectorAll('#plList .plRow')
    .forEach(r => r.classList.toggle('playing', r.dataset.id === String(P.id)));
}

async function playItem(id, autoplay = true, fromList = false, keepQueue = false) {
  id = Number(id);
  if (!id) return;
  let it = (state.items || []).find(x => x.id === id);
  if (!it) {
    try { it = await jfetch('/api/item/' + id); } catch (e) { return toast('读取失败'); }
  }
  if ((it.kind || '') !== 'audio') return toast('这条不是音乐，没法播放');
  const a = PA();
  if (P.mode === 'item' && P.id === id) {   // 同一首：相当于播放 / 暂停
    if (autoplay) { if (a.paused) a.play().catch(() => {}); else a.pause(); }
    updatePlayerUI();
    return;
  }
  if (!fromList && !keepQueue) {            // 从网格点的卡片：按当前页的音频走，不串到播放列表
    P.list = null;
    const aud = (state.items || []).filter(x => x.kind === 'audio');
    P.libQueue = aud.length ? aud.slice() : [it];
  }
  P.mode = 'item';
  P._item = it;
  const ap = audioParts(it);
  P.name = ap.name || it.filename || '';
  P.sub = [ap.artist, fmtDur(it.duration), fmtSize(it.size)].filter(Boolean).join(' · ');
  P.id = id;
  P.queue = null;
  P.qi = -1;
  a.src = '/media/' + id;
  a.currentTime = 0;
  applyVol();
  $('pSeek').max = 0; $('pSeek').value = 0;
  $('pCur').textContent = '0:00';
  $('pDur').textContent = fmtClock(it.duration);
  updatePlayerUI();
  loadLrc(id);
  if (autoplay) playSafe(a);
}

/** 在线试听：直接播后端代理过来的流，不进库也能听 */
function playUrl(url, name, sub, downloadUrl) {
  const a = PA();
  clearPlayState();
  P.mode = 'url';
  P.id = null;
  P._item = null;
  P.name = name || '在线试听';
  P.sub = sub || '';
  P.source = downloadUrl || '';
  a.src = url;
  a.currentTime = 0;
  applyVol();
  $('pSeek').max = 0; $('pSeek').value = 0;
  $('pCur').textContent = '0:00';
  $('pDur').textContent = '';
  updatePlayerUI();
  lrcHide();                                  // 在线试听没有库里的歌词，先收起歌词行
  playSafe(a);
}

/* 播放要分清三种失败，别一律说成「浏览器拦住了自动播放」：
   - NotAllowedError：真·自动播放拦截，只在用户手势之外发生；
   - NotSupportedError / 空的 src：其实取不到音频（音源失效、502），以前全被这句糊住了；
   - 其它：照原样报出来。 */
function playSafe(a) {
  let p;
  try { p = a.play(); } catch (e) { return toast('播放失败：' + ((e && e.message) || e), 4200); }
  if (!p || !p.catch) return;
  p.catch(err => {
    const n = (err && err.name) || '';
    if (n === 'NotAllowedError') return toast('浏览器拦住了自动播放，点播放条上的 ▶', 3600);
    if (n === 'NotSupportedError' || n === 'AbortError') {
      return toast(P.mode === 'url'
        ? '这首歌取不到音频（音源失效），换一首或换个音质再试'
        : '这首播不了，文件可能已经被移走或删了', 4600);
    }
    toast('播放失败：' + ((err && err.message) || n || '未知原因'), 4200);
  });
}

function togglePlay() {
  const a = PA();
  if (!P.mode) {
    const q = audioQueue();
    if (!q.length) return toast('当前列表里没有音乐');
    return playItem(q[0].id, true, !!P.list);
  }
  if (a.paused) a.play().catch(() => {}); else a.pause();
  updatePlayerUI();
}

function stepTrack(delta) {
  if (P.mode === 'url') {                 // 在线试听：在搜索结果里换歌
    const q = P.queue || [];
    if (!q.length) return toast('在线试听只有这一首，点搜索结果换歌');
    let n = (P.qi < 0 ? 0 : P.qi) + delta;
    if (n < 0) n = q.length - 1;
    if (n >= q.length) n = 0;
    return playSongAt(n, true);
  }
  const q = audioQueue();
  if (!q.length) return toast('当前列表里没有音乐');
  let i = q.findIndex(x => x.id === P.id);
  if (i < 0) i = delta > 0 ? -1 : 0;
  let n = i + delta;
  if (n < 0) n = q.length - 1;
  if (n >= q.length) n = 0;
  playItem(q[n].id, true, !!P.list, true);
}

function stopPlayer() {
  const a = PA();
  a.pause();
  P.mode = '';
  P.id = null;
  P._item = null;
  P.queue = null;
  P.list = null;
  P.libQueue = null;
  P.qi = -1;
  clearPlayState();
  $('player').hidden = true;
  document.body.classList.remove('has-player');
  lrcHide();
  document.querySelectorAll('#grid .card.playing')
    .forEach(c => c.classList.remove('playing'));
  document.querySelectorAll('#songList .sRow.playing')
    .forEach(r => r.classList.remove('playing'));
  document.querySelectorAll('#plList .plRow.playing')
    .forEach(r => r.classList.remove('playing'));
}

async function moveToFolder(it) {
  const folder = ($('fAlbum').value || '').trim();
  if (!folder) return toast('先填一个文件夹名，建议直接用标签，例如「硬曲」');
  if (!STORAGE.path) { try { await loadStorageInfo(); } catch (e) {} }
  const root = (STORAGE.path || '素材库').replace(/[\\/]+$/, '');
  const ask = `把「${it.filename}」移动到\n${root}\\音乐\\${folder}\\\n\n库里这条记录的路径会跟着更新，标签和备注都保留。继续？`;
  if (!confirm(ask)) return;
  try {
    const r = await jfetch('/api/item/' + it.id + '/move', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
    });
    const idx = state.items.findIndex(x => x.id === it.id);
    if (idx >= 0) {
      state.items[idx].path = r.path;
      state.items[idx].dir = r.dir;
      state.items[idx].filename = (r.path || '').split(/[\\/]/).pop() || state.items[idx].filename;
    }
    toast(r.moved ? `已移动到 ${r.dir}` : '已经在这个文件夹里了', 4600);
    if (P.id === it.id) {
      const wasPlaying = !PA().paused;
      P.id = null;
      playItem(it.id, wasPlaying);
    }
    openDrawer(it.id);
  } catch (e) {
    toast('移动失败：' + e.message, 4600);
  }
}

/* ------------------------------------------------ 播放条歌词（融合在播放条里，播到哪句显示哪句） */
const LRC = { id: 0, lines: [], idx: -2, reqId: 0 };

function lrcHide() {
  LRC.lines = [];
  LRC.idx = -2;
  const box = $('pLrc');
  if (box) box.hidden = true;
  document.body.classList.remove('has-lrc');
  keepBottomIfNear();
}

function lrcShow() {
  const box = $('pLrc');
  if (!box || !LRC.lines.length) return;
  box.hidden = false;
  document.body.classList.add('has-lrc');
  keepBottomIfNear();
}

async function loadLrc(itemId) {
  lrcHide();
  LRC.id = Number(itemId) || 0;
  if (!LRC.id) return;
  const req = ++LRC.reqId;
  try {
    const d = await jfetch('/api/music/lrc/' + LRC.id);
    if (req !== LRC.reqId) return;             // 已经切到别的歌了，这份作废
    if (!d || !d.lines || !d.lines.length) return;
    LRC.lines = d.lines;
    LRC.idx = -2;
    lrcShow();
    syncLrc(PA().currentTime || 0);
  } catch (e) { /* 拿不到歌词就静默，不打扰听歌 */ }
}

function syncLrc(t) {
  if (!LRC.lines.length) return;
  let idx = -1;
  for (let i = 0; i < LRC.lines.length; i++) {
    if (LRC.lines[i].t <= t + 0.15) idx = i; else break;
  }
  if (idx === LRC.idx) return;
  LRC.idx = idx;
  const txt = $('pLrcText');
  if (!txt) return;
  const line = idx >= 0 ? LRC.lines[idx].text : (LRC.lines[0] ? LRC.lines[0].text : '');
  txt.classList.add('swap');
  setTimeout(() => {
    txt.textContent = line;
    txt.classList.remove('swap');
  }, 70);
}

/* ------------------------------------------------ 音量记忆（切歌、刷新都保持你调好的音量） */
const VOL_KEY = 'gal.volume';
const MUTE_KEY = 'gal.muted';

function volStored() {
  let v = 1;
  try {
    const s = localStorage.getItem(VOL_KEY);
    if (s !== null && s !== '' && !isNaN(Number(s))) v = Number(s);
  } catch (e) { /* 隐私模式禁 localStorage 就按默认 */ }
  return (v >= 0 && v <= 1) ? v : 1;
}

function volIcon(a) {
  return (a.muted || !a.volume) ? P_ICON.vol0 : (a.volume < .5 ? P_ICON.vol1 : P_ICON.vol2);
}

/** 把记住的音量重新贴到 audio 上（换 src 之后调一次，防止任何路径把音量冲回 100%） */
function applyVol() {
  const a = PA();
  a.volume = volStored();
  try { a.muted = localStorage.getItem(MUTE_KEY) === '1'; } catch (e) { /* 同上 */ }
  const sl = $('pVol');
  if (sl) sl.value = String(a.volume);
  const btn = $('pVolBtn');
  if (btn) {
    btn.innerHTML = volIcon(a);
    btn.title = a.muted ? '已静音（点一下恢复）' : '静音';
  }
}

function saveVol() {
  const a = PA();
  try {
    localStorage.setItem(VOL_KEY, String(a.volume));
    localStorage.setItem(MUTE_KEY, a.muted ? '1' : '0');
  } catch (e) { /* 存不上也不影响听 */ }
}

function bindPlayerOnce() {
  const a = PA();
  a.addEventListener('timeupdate', () => {
    const seek = $('pSeek');
    if (!seek.dataset.drag) seek.value = a.currentTime || 0;
    $('pCur').textContent = fmtClock(a.currentTime);
    if (P.mode === 'item') syncLrc(a.currentTime || 0);
    if (P.mode === 'item') savePlayState(false);
  });
  a.addEventListener('loadedmetadata', () => {
    $('pSeek').max = a.duration || 0;
    $('pDur').textContent = fmtClock(a.duration);
  });
  a.addEventListener('play', () => { updatePlayerUI(); if (P.mode === 'item') savePlayState(true); });
  a.addEventListener('pause', () => { updatePlayerUI(); if (P.mode === 'item' && !a.ended) savePlayState(true); });
  a.addEventListener('ended', () => {
    // 在线试听只循环这一首：搜索结果里一首接一首地放不是用户要的
    if (P.mode === 'url') { a.currentTime = 0; playSafe(a); return; }
    if (P.loop === 1) { a.currentTime = 0; playSafe(a); return; }
    if (P.loop === 0) { stepTrack(1); return; }
    updatePlayerUI();
    clearPlayState();
  });
  a.addEventListener('error', () => {
    if (P.mode === 'url') {
      toast('这首歌取不到音频（音源失效），换一首或换个音质再试', 4600);
      return;
    }
    toast('这首播不了，文件可能已经被移走或删了', 3800);
  });

  const seek = $('pSeek');
  seek.addEventListener('input', () => {
    seek.dataset.drag = '1';
    $('pCur').textContent = fmtClock(seek.value);
  });
  seek.addEventListener('change', () => {
    delete seek.dataset.drag;
    if (a.duration) a.currentTime = Math.min(Number(seek.value), Math.max(0, a.duration - 0.05));
  });

  $('pPrev').addEventListener('click', () => stepTrack(-1));
  $('pNext').addEventListener('click', () => stepTrack(1));
  $('pToggle').addEventListener('click', togglePlay);
  $('pClose').addEventListener('click', stopPlayer);
  $('pDownload').addEventListener('click', (e) => {
    e.stopPropagation();
    if (P.mode === 'url') {
      // 在线试听没进库：走结果行同一套「下载入库」，真正落到素材库，而不是浏览器另存
      const list = (SONG.list && SONG.list[P.qi]) ? SONG.list : (P.queue || []);
      if (P.qi >= 0 && list[P.qi]) {
        if (SONG.list !== list) SONG.list = list;
        return saveSongToLib(P.qi);
      }
      return toast('这首歌没有下载链接，先在搜索结果里点「下载入库」');
    }
    if (!P.id) return toast('还没选歌');
    openQPick(P.id, $('pDownload'));
  });
  $('pFav').addEventListener('click', (e) => {
    e.stopPropagation();
    if (P.mode !== 'item' || !P.id) {
      return toast('在线试听的歌先「下载入库」，再从库里加到播放列表');
    }
    openPlPick(P.id, $('pFav'));
  });
  $('pLoop').addEventListener('click', () => {
    P.loop = (P.loop + 1) % 3;
    updatePlayerUI();
    if (P.mode === 'item') savePlayState(true);
    toast('循环模式：' + PMODES[P.loop], 2000);
  });
  $('pVol').addEventListener('input', () => {
    a.muted = false;                     // 动滑块就退出静音，避免「拖了没声」
    a.volume = Number($('pVol').value);
    $('pVolBtn').innerHTML = volIcon(a);
    saveVol();
  });
  $('pVolBtn').addEventListener('click', () => {
    a.muted = !a.muted;
    $('pVolBtn').innerHTML = volIcon(a);
    $('pVolBtn').title = a.muted ? '已静音（点一下恢复）' : '静音';
    saveVol();
  });
  a.addEventListener('volumechange', () => {          // 音量被别的路径改了就同步回滑块，不让两边打架
    const sl = $('pVol');
    if (sl && String(sl.value) !== String(a.volume)) sl.value = String(a.volume);
    $('pVolBtn').innerHTML = volIcon(a);
  });
  window.addEventListener('beforeunload', () => savePlayState(true));
  window.addEventListener('pagehide', () => savePlayState(true));
}

/* 重开软件后接着放退出时那首歌（进度、队列、循环模式一起恢复） */
async function restoreLastMusic() {
  let s = null;
  try { s = JSON.parse(localStorage.getItem(PLAY_KEY) || 'null'); } catch (e) { s = null; }
  if (!s || !s.id) return;
  let it = null;
  try { it = await jfetch('/api/item/' + s.id); } catch (e) { clearPlayState(); return; }
  if (!it || (it.kind || '') !== 'audio') { clearPlayState(); return; }
  const mk = (ids) => (Array.isArray(ids) ? ids : []).map(id => ({ id: Number(id), kind: 'audio' })).filter(x => x.id);
  const savedList = mk(s.list);
  const savedQueue = mk(s.queue);
  P.list = savedList.length ? savedList : null;
  P.libQueue = null;
  P.loop = Number(s.loop) || 0;
  _restoringPlay = true;
  try {
    await playItem(s.id, false, !!P.list, true);
    if (!P.list) {
      if (savedQueue.length) P.libQueue = savedQueue;
      else {
        try {
          const d = await jfetch('/api/items?limit=1000&offset=0&kind=audio&sort=' + encodeURIComponent(state.sort));
          const arr = (d.items || []).filter(x => x.kind === 'audio');
          P.libQueue = arr.length ? arr : [{ id: s.id, kind: 'audio' }];
        } catch (e) { P.libQueue = [{ id: s.id, kind: 'audio' }]; }
      }
    }
  } catch (e) { _restoringPlay = false; clearPlayState(); return; }
  const a = PA();
  const finish = () => {
    try { if (s.t && isFinite(s.t)) a.currentTime = Math.max(0, Math.min(Number(s.t), (a.duration || Number(s.t)))); } catch (e) {}
    _restoringPlay = false;
    if (s.playing) {
      playSafe(a);
      setTimeout(() => savePlayState(true), 500);
    } else {
      updatePlayerUI();
      savePlayState(true);
    }
  };
  if (a.readyState >= 1) finish();
  else a.addEventListener('loadedmetadata', finish, { once: true });
}

async function jfetch(url, opt) {
  const res = await fetch(url, opt);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return res.json();
}

/* ------------------------------------------------ 统计 / 筛选条 */
async function loadFacets() {
  const f = await jfetch('/api/facets');
  state.facets = f;
  const parts = [`共 ${f.total} 条`];
  (f.kinds || []).forEach(k => {
    if (k.count) parts.push(`${KIND_LABEL[k.name] || k.name} ${k.count}`);
  });
  parts.push(`含提示词 ${f.with_prompt}`);
  if ($('statline')) $('statline').textContent = parts.join(' · ');
  renderKindTabs();
  renderChips();
  renderTags();
  // 批量归类弹窗开着的时候，facets 变了要跟着重画，否则刚建的子标签在弹窗里看不见
  if ($('bulkModal') && !$('bulkModal').hidden && typeof renderBulkTags === 'function') {
    renderBulkUses();
    renderBulkTags();
  }
}

function renderKindTabs() {
  const f = state.facets || { kinds: [], total: 0 };
  const counts = {};
  (f.kinds || []).forEach(k => counts[k.name] = k.count);
  $('kindTabs').innerHTML = KINDS.map(k => {
    const on = state.kind === k.key ? ' on' : '';
    // 板块页（AI / 影视）没有条目数，也不该显示成「按类型过滤」的样子
    if (k.pane) return `<button class="kindtab${on}" data-kind="${k.key}">${k.label}</button>`;
    const c = counts[k.key] || 0;
    return `<button class="kindtab${on}" data-kind="${k.key}">${k.label}<span class="n">${c}</span></button>`;
  }).join('');
  applyExtrasVisibility();

  // 「收文档」只在文档页签露出，别的页签不显示
  const dd = $('btnDocOpen');
  if (dd) dd.hidden = (state.kind !== 'doc');

  // 在线找歌条只在「音乐」页签出现。切走只把面板藏起来，歌接着放——
  // 想停就点底部播放条的 ✕；回到音乐页签，原来那批搜索结果还在。
  const sb = $('songBar');
  if (sb) {
    const show = (state.kind === 'audio');
    sb.hidden = !show;
    const sr = $('songResults');
    if (sr) sr.hidden = !show || !SONG.list.length;
    if (!show) tuneClose();                       // 走别的页签就把调音抽屉收回，效果照旧生效
  }
  // 视频搜索条和解析结果只在「视频」页签出现；切走只隐藏，不卸载、不清空，
  // 下载照跑，回来再把卡片和进度接上。
  const vb = $('vidBar');
  const vr = $('vidResults');
  const showV = (state.kind === 'video');
  if (vb) vb.hidden = !showV;
  if (vr) vr.hidden = !showV || !VID.info;
  if (showV) vidRestore();
  // 「播放列表」按钮也只在音乐页签露出
  const pb = $('btnPlaylist');
  if (pb) pb.hidden = (state.kind !== 'audio');

  // 「含提示词」只在图片 / 视频 / 全部这几个页签有意义：文档也没有提示词，一并收起来
  const hidePromptOnly = (state.kind === 'audio' || state.kind === 'link' ||
                          state.kind === 'skill' || state.kind === 'doc');
  const pw = $('promptOnly');
  if (pw) {
    const wrap = pw.closest('label');
    if (wrap) wrap.hidden = hidePromptOnly;
    if (hidePromptOnly && pw.checked) {   // 别把筛选偷偷带进这几个页签
      pw.checked = false;
      state.promptOnly = false;
    }
  }
  // 「用哪个浏览器打开」只在链接页签露出来
  const lw = $('linkOpenWithWrap');
  if (lw) {
    lw.hidden = state.kind !== 'link';
    if (state.kind === 'link') initLinkOpenWith();
  }
  syncPaneMode();
}

/* AI / 影视这类板块页：整页只留板块自己的内容，筛选项、网格、上传这类入库动作全收起来 */
function syncPaneMode() {  const pane = isPaneKind(state.kind);
  const grid = $('grid'), emp = $('empty'), tb = $('tagbar'), fb = document.querySelector('.filterbar');
  if (fb) fb.hidden = pane;
  if (tb) tb.hidden = pane;
  if (grid) grid.hidden = pane;
  if (emp && pane) emp.hidden = true;
  const sent = $('sentinel');
  if (sent) sent.hidden = pane;
  const sw = document.querySelector('.searchwrap');
  if (sw) sw.hidden = false;     // 顶栏搜索在所有板块都留着（不然页面顶上缺一块，看着怪），只是行为按板块变
  updateSearchHint();
  const up = $('btnUploadOpen');
  if (up) up.hidden = pane;                  // 「上传」是入库动作，板块页不该出现
  const dd = $('btnDocOpen');
  if (dd) dd.hidden = pane || state.kind !== 'doc';
  const ai = $('aiPane'), fl = $('filmPane'), cl = $('cleanPane');
  if (ai) ai.hidden = state.kind !== 'ai';
  if (fl) fl.hidden = state.kind !== 'film';
  if (cl) cl.hidden = state.kind !== 'clean';
  if (state.kind !== 'clean' && window.CLEANUI) window.CLEANUI.leave();
  if (state.kind !== 'clean' && window.DKUI) window.DKUI.leave();
  if (pane) fitPane();
  document.body.classList.toggle('clean-on', state.kind === 'clean');
}

/* 顶栏搜索的提示语：库里搜库；影视里搜当前站点的内容；AI 板块里回车回素材库搜。
   板块页里这块不再空着，四个位置都有搜索，样子统一。 */
function updateSearchHint() {
  const qi = $('q');
  if (!qi) return;
  if (state.kind === 'film') {
    const site = window.__FILM_SITE_NAME || '';
    qi.placeholder = '在「' + (site || '当前站点') + '」里搜，回车';
    // 刚进影视还没渲染过站点标签时，让影视那侧报一次自己的站名
    if (!site && !updateSearchHint._t && window.__FILM_HINT) {
      updateSearchHint._t = setTimeout(() => { updateSearchHint._t = 0; try { window.__FILM_HINT(); } catch (e) {} }, 0);
    }
  } else if (state.kind === 'ai') {
    qi.placeholder = '搜素材库：文件名 / 正文 / 标签…（回车回素材库看结果）';
  } else {
    const lb = (KINDS.find(x => x.key === state.kind) || {}).label || '素材库';
    qi.placeholder = state.searchAll
      ? '全库搜索：文件名 / 正文 / 标签 / 提示词…（清空搜索框就回「' + lb + '」）'
      : ('在「' + lb + '」里搜：文件名 / 正文 / 标签 / 提示词…');
  }
}

/* 播放条出现 / 歌词行切换会让页面底部变高。用户本来贴着底边看的时候，
   把滚动一起跟到底，否则最后一行会被压在播放条下面 */
function keepBottomIfNear() {
  const el = document.scrollingElement;
  if (!el) return;
  if (el.scrollHeight - el.scrollTop - window.innerHeight < 130) {
    window.scrollTo(0, el.scrollHeight);
  }
}

/* 从代码里切板块：当作真点了那个页签，这样离开影视时搬内核窗、收起贴窗这些收尾都不会漏。
   Agent 发来的 ui 动作统一定这里，不要自己去改 state.kind。 */
function goKind(k) {
  if (!k) return false;
  if (state.kind === k) return true;
  const tab = document.querySelector('#kindTabs .kindtab[data-kind="' + k + '"]');
  if (tab) { tab.click(); return true; }
  return false;
}

/* 板块页要占满「标签栏以下」的整块区域：高度按它自己落在哪儿算，不写死；
   底部播放条是 fixed 浮层（68 / 98px），面板高度得跟着扣，
   否则面板底会伸到条下面，或者反过来留出一条空白带 */
function fitPane() {
  const p = state.kind === 'ai' ? $('aiPane')
    : (state.kind === 'film' ? $('filmPane')
      : (state.kind === 'clean' ? $('cleanPane') : null));
  if (!p || p.hidden) return;
  const r = p.getBoundingClientRect();
  const b = document.body;
  const ph = b.classList.contains('has-player')
    ? (b.classList.contains('has-lrc') ? 98 : 68) : 0;
  p.style.height = Math.max(340, window.innerHeight - r.top - ph - 6) + 'px';
}

window.addEventListener('resize', () => { if (isPaneKind(state.kind)) fitPane(); });

function renderChips() {
  const f = state.facets || {};
  const groups = f.type_groups || {};
  const kind = state.kind;
  const bar = $('typeChips');

  bar.style.display = '';

  const countsByKind = {};
  ((f.types_by_kind || {})[kind] || []).forEach(t => countsByKind[t.name] = t.count);

  // 当前类型自己的用途清单（跨库通用的「设定」也在这里）
  const names = (groups[kind] || []).slice();

  let html = `<div class="chip ${state.type === '' ? 'on' : ''}" data-type="">全部用途</div>`;
  names.forEach(n => {
    const c = (countsByKind[n] || 0);
    html += `<div class="chip ${state.type === n ? 'on' : ''}" data-type="${esc(n)}">${esc(n)}`
      + `${c ? `<span class="n">${c}</span>` : ''}`
      + `<span class="chipX" data-deltype="${esc(n)}" title="删掉这个用途标签">×</span></div>`;
  });
  html += `<div class="chip addChip" id="chipAddType" title="新建一个用途标签">+ 新建标签</div>`;
  $('typeChips').innerHTML = html;
}

function renderTags() {
  const f = state.facets || {};
  const byKind = f.sub_groups_by_kind || {};
  const type = state.type || '';
  const tagbarEl = $('tagbar');

  tagbarEl.style.display = '';

  // 子标签三层归属：主标签 → 用途 → 子标签，只看当前页签自己这一份
  const map = Object.keys(byKind).length
    ? (byKind[state.kind] || {})
    : (f.sub_groups || {});          // 老后端兜底

  let list = [], owner = {};       // owner[子标签] = 用途
  const push = (n, t) => { if (list.indexOf(n) < 0) { list.push(n); owner[n] = t; } };
  if (type) {
    (map[type] || []).forEach(n => push(n, type));
  } else {
    Object.keys(map).forEach(t => (map[t] || []).forEach(n => push(n, t)));
  }

  let html = list.map(n => {
    const t = owner[n];
    const del = `<span class="chipX" data-delsub="${esc(n)}" data-subof="${esc(t)}" data-subkind="${esc(state.kind)}"`
      + ` title="删掉这个子标签">×</span>`;
    return `<div class="tagchip ${state.tag === n ? 'on' : ''}" data-tag="${esc(n)}">${esc(n)}${del}</div>`;
  }).join('');

  html += `<div class="tagchip addTag" id="chipAddTag" title="${type ? '给「' + esc(type) + '」新建子标签' : '新建子标签（先点上面一个副标签）'}">+ 新建标签</div>`;
  tagbarEl.innerHTML = html;
}

function openSubTagModal() {
  // 站在「全部用途」时没有归属用途：这里以前会悄悄弹「新建用途」，用户以为在建子标签，
  // 结果标签跑到副标签那一行。现在直接说清楚，不替用户改主意。
  if (!state.type) return toast('先在上一行选一个用途（副标签），子标签挂在它下面；要新用途请点上面那行的「+ 新建标签」', 4600);
  ADD_MODE = 'sub';
  $('tyTitle').textContent = '新建子标签';
  $('tyHint').textContent = `会挂到「${KIND_LABEL[state.kind] || '图片'} → ${state.type}」底下，只在${KIND_LABEL[state.kind] || '图片'}页签里出现，例如「写实 / 3D / 真人」`;
  $('tyName').value = '';
  $('tyName').placeholder = '如：写实、3D、真人、夜景';
  $('typeModal').hidden = false;
  setTimeout(() => $('tyName').focus(), 30);
}

async function delSubTag(name, ofType, ofKind) {
  const ty = ofType || state.type;
  const kd = ofKind !== undefined && ofKind !== null ? ofKind : (state.kind || '');
  if (!confirm(`删掉子标签「${name}」？\n\n• 用它标记的条目：不删、不改\n• 磁盘上的文件夹「${ty ? ty + '/' : ''}${name}」：一起删掉；里面有文件的话先挪回「${ty || '上一级'}」，不丢`)) return;
  try {
    await jfetch(`/api/subtags?type=${encodeURIComponent(ty || '')}&name=${encodeURIComponent(name)}&kind=${encodeURIComponent(kd)}`,
      { method: 'DELETE' });
    const dm = await zcRmdir(kd || 'image', ty, name, 'merge');
    if (state.tag === name) state.tag = '';      // 正拿它筛选的话，筛选一起撤掉
    await loadFacets();
    loadItems(true);
    toast(dm && dm.moved_out
      ? `已删掉子标签「${name}」；文件夹里有 ${dm.moved_out} 个文件，已挪回「${ty || '上一级'}」，没丢`
      : `已删掉子标签「${name}」，文件夹已一并删除`, dm && dm.moved_out ? 5200 : 3200);
  } catch (e) { toast('删除失败：' + (e.message || e), 4000); }
}

/* ------------------------------------------------ 列表 */
/* 入库成功后刷新列表：新条目被搜索词/筛选挡住时，自动清掉搜索词把它亮出来 */
async function refreshAfterInbound(newId) {
  await loadFacets();
  await loadItems(true);
  if (!newId) return;
  if (state.items.some(x => x.id === newId)) return;
  if (state.q) {
    state.q = ''; const qe = $('q'); if (qe) qe.value = '';
    await loadItems(true);
    if (state.items.some(x => x.id === newId)) {
      toast('已清掉搜索词，新条目已显示', 3600);
      return;
    }
  }
  toast('已入库，但被当前筛选挡住：把用途/标签切回「全部」就能看到', 5200);
}

async function loadItems(reset) {
  if (isPaneKind(state.kind)) return;      // AI / 影视板块页不拉资产列表
  if (!state.q) state.searchAll = false;   // 搜索框空了就回到「只搜当前分类」
  if (state.loading) return;
  state.loading = true;
  if (reset) {
    state.offset = 0; state.items = []; state.done = false; state.cur = -1;
    $('grid').innerHTML = '';
    if (MULTI.on && MULTI.ids.size) { MULTI.ids.clear(); multiSync(); }  // 换筛选/页签后旧勾选作废
  }
  const p = new URLSearchParams();
  p.set('limit', state.limit);
  p.set('offset', state.offset);
  p.set('sort', state.sort);
  if (state.q) p.set('q', state.q);
  if (state.kind && !(state.q && state.searchAll)) p.set('kind', state.kind);
  if (state.type) p.set('type', state.type);
  if (state.tag) p.set('tag', state.tag);
  if (state.fav) p.set('fav', '1');
  if (state.promptOnly) p.set('has_prompt', '1');

  try {
    const data = await jfetch('/api/items?' + p.toString());
    const start = state.items.length;
    state.items = state.items.concat(data.items);
    state.offset = state.items.length;
    if (data.items.length < state.limit) state.done = true;
    appendCards(data.items);
    $('empty').hidden = state.items.length > 0;
    if (!state.items.length) emptyHint();
  } catch (e) {
    toast('加载失败：' + e.message, 4000);
  } finally {
    state.loading = false;
  }
}

function emptyHint() {
  const t = $('empty');
  if (!t) return;
  if (state.tag) {
    t.innerHTML = `<div class="emptyTitle">「${esc(state.tag)}」下还没有条目</div>
      <div class="emptyText">就在这儿点右上「上传」，传进来的会自动归到这个子标签里。</div>`;
  } else if (state.type) {
    t.innerHTML = `<div class="emptyTitle">「${esc(state.type)}」下还没有条目</div>
      <div class="emptyText">选一个子标签再上传，或者点「上传」时把用途填成「${esc(state.type)}」。</div>`;
  } else if (state.q) {
    const lb = (KINDS.find(x => x.key === state.kind) || {}).label || '素材库';
    const scope = state.searchAll ? '全部类型' : ('「' + esc(lb) + '」');
    t.innerHTML = `<div class="emptyTitle">${state.searchAll ? '全库也没搜到' : ('「' + esc(lb) + '」里没搜到')}</div>
      <div class="emptyText">当前只在 ${scope} 里找${state.searchAll ? '' : '，别的库里可能还有'}。</div>
      ${state.searchAll ? '' : `<div class="emptyActions"><button class="btn ghost" id="searchAllKinds" type="button">在全部类型里搜「${esc(state.q)}」</button></div>`}`;
    const sb2 = document.getElementById('searchAllKinds');
    if (sb2) sb2.onclick = () => { state.searchAll = true; loadItems(true); updateSearchHint(); try { say('已切到全库搜索：' + state.q, 2400); } catch (e) {} };
  } else {
    t.innerHTML = `<div class="emptyTitle">素材库还是空的</div>
      <div class="emptyText">首次安装后这里还没有内容。上传自己的图片、视频、音乐或文档，就会在这里显示。</div>
      <div class="emptyActions"><button id="emptyUpload" class="btn" type="button">上传第一批素材</button></div>`;
  }
}

function thumbUrl(it) {
  const v = (it.uuid || '').slice(0, 8);
  return '/thumb/' + it.id + (v ? '?v=' + v : '');
}

function mediaHtml(it) {
  const kind = it.kind || 'image';
  const dur = fmtDur(it.duration);
  if (kind === 'image') {
    return `<img loading="lazy" src="${thumbUrl(it)}" alt="">`;
  }
  if (kind === 'video') {
    return `<img loading="lazy" src="${thumbUrl(it)}" alt="">
      <span class="playMark">▶</span>${dur ? `<span class="durBadge">${dur}</span>` : ''}`;
  }
  if (kind === 'audio') {
    return `<div class="audioFace">
        <span class="noteIcon">♪</span>
        <span class="wave"></span>
        <button class="cardPlay" data-play="${it.id}" title="直接播放">▶</button>
      </div>${dur ? `<span class="durBadge">${dur}</span>` : ''}`;
  }  if (kind === 'link') {
    const host = it.dir || '';
    const tail = (it.path || '').replace(/^https?:\/\//, '');
    if (it.uuid) {
      return `<img loading="lazy" src="${thumbUrl(it)}" alt="">
        <span class="hostBadge">${esc(host.slice(0, 24))}</span>`;
    }
    return `<div class="linkFace">
        <span class="hostTag">${esc(host.slice(0, 26))}</span>
        <span class="faceTitle">${esc(tail.slice(0, 90))}</span>
      </div>`;
  }
  const desc = (it.note || '').replace(/\s+/g, ' ').slice(0, 95);
  if (kind === 'doc') {
    const ext = (it.ext || '').toUpperCase() || 'DOC';
    const t = (it.filename || '文档').replace(/\.[^.]+$/, '');
    const sub = (it.tags || []).join(' / ');   // 副行只跟标签走，没标签就不显示，不塞固定值
    return `<div class="docFace">
        <span class="docExt">${esc(ext)}</span>
        <span class="docTitle">${esc(t.slice(0, 60))}</span>
        ${sub ? `<span class="docSub">${esc(sub)}</span>` : ''}
        ${it.hit ? `<span class="docHit">${esc(it.hit)}</span>` : ''}
      </div>`;
  }
  return `<div class="skillFace">
      <span class="skillBadge">SKILL</span>
      <span class="faceTitle">${esc(desc || 'skill')}</span>
    </div>`;
}

/** 音乐条目的「歌曲名 / 歌手」：填过就用填的，没填就从「歌名 - 歌手.ext」拆出来 */
function audioParts(it) {
  const stem = (it.filename || '').replace(/\.[^.]+$/, '');
  const seg = stem.split(/\s+-\s+/);
  const autoName = (seg.length > 1 ? seg[0] : stem).trim() || stem;
  const autoArtist = (seg.length > 1 ? seg.slice(1).join(' - ') : '').trim();
  return {
    name: (it.song_title || '').trim() || autoName,
    artist: (it.song_artist || '').trim() || autoArtist,
  };
}

function cardHtml(it) {
  const kind = it.kind || 'image';
  const hasType = !!it.type;
  const badge = it.type || it.project || KIND_LABEL[kind] || '未分类';
  const dims = (it.width && it.height) ? `${it.width}×${it.height}` : '';
  const dirLast = (it.dir || '').split(/[\\/]/).filter(Boolean).pop() || '';
  let sub = it.subject || dims || dirLast;
  let nm = it.filename;
  if (kind === 'audio') {
    const ap = audioParts(it);
    nm = ap.name;
    sub = [ap.artist, fmtDur(it.duration), fmtSize(it.size)].filter(Boolean).join(' · ') || dirLast;
  }
  if (kind === 'link') sub = it.note ? it.note.slice(0, 44) : (it.dir || '');
  if (kind === 'skill') sub = [it.project, it.type].filter(Boolean).join(' · ') || 'skill';
  if (kind === 'doc') {
    // 文档卡片副行 = 标签（和抽屉里的「标签」字段一一对应），不掺用途/扩展名/项目
    sub = (it.tags || []).join(' / ');
  }
  return `<div class="card kind-${kind}" data-id="${it.id}">
    <div class="cardImg">${mediaHtml(it)}</div>
    <span class="pickBox"></span>
    <span class="badge${hasType ? '' : ' dim'}">${esc(badge)}</span>
    ${kind === 'audio' ? `<button class="cardDl" data-dlitem="${it.id}" title="下载（可选音质）">⭳</button>
    <button class="cardPl" data-plitem="${it.id}" title="加到播放列表（＋）">＋</button>` : ''}
    <button class="cardRn" data-rn="${it.id}" title="改名（磁盘文件一起改）">✎</button>
    <button class="cardDel" data-del="${it.id}" title="从库里移除这条（原文件保留）">×</button>
    ${it.favorite ? '<span class="favMark">★</span>' : ''}
    ${it.prompt && (kind === 'image' || kind === 'video') ? '<span class="hasPrompt">P</span>' : ''}
    <div class="cardMeta">
      <div class="cardName">${esc(nm)}</div>
      <div class="cardSub">${esc(sub)}</div>
    </div>
  </div>`;
}

function appendCards(items) {
  if (!items.length) return;
  const frag = document.createElement('div');
  frag.innerHTML = items.map(cardHtml).join('');
  const grid = $('grid');
  while (frag.firstChild) grid.appendChild(frag.firstChild);
  applyDraggable();
}

/* 只有「手动排序」模式下卡片才能拖 */
function applyDraggable() {
  const on = state.sort === 'manual' && !MULTI.on;   // 多选时先别拖，免得和勾选打架
  document.querySelectorAll('#grid .card').forEach(c => { c.draggable = on; });
}

/* ------------------------------------------------ 抽屉 */
function resetMediaPanes() {
  const v = $('dVideo'), a = $('dAudio'), img = $('dImg');
  v.pause && v.pause(); v.removeAttribute('src'); v.hidden = true;
  a.pause && a.pause(); a.removeAttribute('src'); a.hidden = true;
  img.removeAttribute('src'); img.hidden = false;
  $('dLinkPane').hidden = true;
  $('dTextPane').hidden = true;
  $('dAudioPane').hidden = true;
  $('dImgPane').classList.remove('audioMode');
  $('dImgPane').classList.remove('linkMode');
  $('dLinkPane').innerHTML = '';
  $('dTextPane').textContent = '';
}

async function renderMedia(it) {
  resetMediaPanes();
  const kind = it.kind || 'image';
  if (kind === 'image') {
    $('dImg').src = '/img/' + it.id;
  } else if (kind === 'video') {
    $('dImg').hidden = true;
    const v = $('dVideo');
    v.hidden = false;
    v.src = '/media/' + it.id;
    v.poster = thumbUrl(it);
  } else if (kind === 'audio') {
    $('dImg').hidden = true;
    const pane = $('dAudioPane');
    pane.hidden = false;
    $('dImgPane').classList.add('audioMode');
    $('dAudioName').textContent = it.filename;
    $('dAudioSub').textContent = [fmtDur(it.duration), fmtSize(it.size),
      (it.ext || '').toUpperCase()].filter(Boolean).join(' · ');
    const down = $('dAudioDown');
    down.href = '/download/' + it.id;
    down.setAttribute('download', it.filename);
    $('fAlbum').value = it.type || ((it.tags || [])[0] || '');
    $('dAudioPlay').onclick = () => {
      if (P.id === it.id && !PA().paused) { PA().pause(); updatePlayerUI(); }
      else playItem(it.id, true);
    };
    $('btnMove').onclick = () => moveToFolder(it);
    // 收进播放列表：下拉里选一个列表直接加
    if (!PL.all.length) loadPlaylists().then(() => fillPlSelect($('dPlSel'), PL.sel));
    else fillPlSelect($('dPlSel'), PL.sel);
    $('dPlAdd').onclick = () => plAdd(it.id, Number($('dPlSel').value));
  } else if (kind === 'link') {
    $('dImg').hidden = true;
    $('dImgPane').classList.add('linkMode');
    const pane = $('dLinkPane');
    pane.hidden = false;
    const cover = `<div class="linkCoverWrap">
        ${it.uuid
          ? `<div class="linkCover" title="点击看大图"><img src="/cover/${it.id}?v=${encodeURIComponent(it.updated_at||'')}" alt="封面" onerror="this.onerror=null;this.src='${thumbUrl(it)}'"></div>`
          : `<div class="linkCover empty"><span>还没有封面图</span></div>`}
        <button class="btn ghost coverPick" id="dCoverPick">${it.uuid ? '换封面' : '加封面'}</button>
        <input type="file" id="dCoverFile" accept="image/*" hidden>
      </div>`;
    pane.innerHTML = `${cover}
      <div class="linkBig">
        <div class="hostBig">${esc(it.dir || '')}</div>
        <div class="urlBig">${esc(it.path)}</div>
        <div class="openRow">
          <button class="btn" id="dOpenUrl">打开网页 ↗</button>
          <button class="btn ghost" id="dCopyUrl">复制链接</button>
        </div>
      </div>`;
    const cov = pane.querySelector('.linkCover');
    if (cov && it.uuid) cov.onclick = () => openLightbox('/cover/' + it.id + '?v=' + encodeURIComponent(it.updated_at || ''));
    const pick = pane.querySelector('#dCoverPick');
    const fi = pane.querySelector('#dCoverFile');
    if (pick && fi) {
      pick.onclick = () => fi.click();
      fi.onchange = async () => {
        const f = fi.files && fi.files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append('cover', f, f.name);
        toast('封面上传中…', 3000);
        try {
          const r = await jfetch('/api/item/' + it.id + '/cover', { method: 'POST', body: fd });
          toast(r.old_removed && r.old_removed.length ? '封面已更换，旧封面已删掉' : '封面已更新');
          openDrawer(it.id);
        } catch (e) {
          fi.value = '';
          toast('上传失败：' + e.message, 4000);
        }
      };
    }
    // 打开网页：用「链接」页签工具栏里选好的那个浏览器（在那边选一次就记住）
    const owBtn = pane.querySelector('#dOpenUrl');
    if (owBtn) owBtn.onclick = () => openUrlIn(it.path, OPEN_WITH);
    const b = $('dCopyUrl');
    if (b) b.onclick = async () => {
      try { await navigator.clipboard.writeText(it.path); toast('网址已复制'); }
      catch (e) { toast('复制失败'); }
    };
  } else if (kind === 'doc') {
    $('dImg').hidden = true;
    const pane = $('dTextPane');
    pane.hidden = false;
    const ext = (it.ext || '').toLowerCase();
    pane.innerHTML = (ext === 'html' || ext === 'htm' || ext === 'pdf')
      ? `<iframe class="docFrame" src="/api/item/${it.id}/doc" title="文档预览"></iframe>`
      : `<pre class="docText">读取中…</pre>`;
    if (ext !== 'html' && ext !== 'htm' && ext !== 'pdf') {
      const box = pane.querySelector('.docText');
      fetch('/api/item/' + it.id + '/doc').then(r => r.text()).then(t => {
        const LIMIT = 60000;
        box.textContent = t.slice(0, LIMIT);
        if (t.length > LIMIT) {
          // 长文只渲染前 6 万字，但必须明说，不能静默丢内容
          const tip = document.createElement('div');
          tip.className = 'hintTxt';
          tip.textContent = `仅预览前 ${LIMIT} 字（共 ${t.length} 字），完整内容请点下方「下载原文件」。`;
          pane.insertBefore(tip, box);
        }
      }).catch(e => { box.textContent = '读取失败：' + e.message; });
    }
  } else if (kind === 'skill') {
    $('dImg').hidden = true;
    const pane = $('dTextPane');
    pane.hidden = false;
    pane.innerHTML = `<div class="skBar">
        <span class="skName">${esc(it.filename || 'SKILL.md')}</span>
        <span class="skHint" id="skHint">读取中…</span>
        <button class="btn ghost" id="skSave" disabled>保存到磁盘</button>
      </div>
      <textarea id="skEdit" class="skEdit" spellcheck="false" placeholder="读取中…"></textarea>`;
    const ta = pane.querySelector('#skEdit');
    const btn = pane.querySelector('#skSave');
    const hint = pane.querySelector('#skHint');
    try {
      const res = await fetch('/file/' + it.id);
      const txt = await res.text();
      ta.value = txt;
      hint.textContent = `${txt.length} 字 · 改完点右上保存，磁盘原文件同步改写`;
      btn.disabled = false;
    } catch (e) {
      hint.textContent = '读取失败：' + e.message;
    }
    btn.onclick = async () => {
      btn.disabled = true;
      hint.textContent = '保存中…';
      const oldName = it.filename || '';
      try {
        const r = await jfetch('/api/item/' + it.id + '/content', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: ta.value }),
        });
        const nameChanged = r.name && r.name !== oldName;
        it.filename = r.name || oldName;
        if (r.item) it.updated_at = r.item.updated_at;
        const nm = pane.querySelector('.skName');
        if (nm) nm.textContent = it.filename || 'SKILL.md';
        hint.textContent = `已写回磁盘 · ${r.bytes} 字节 · ${ta.value.length} 字`
          + (nameChanged ? ` · 显示名同步为「${r.name}」` : '');
        toast('已保存，磁盘文件同步改好了');
        if (nameChanged) {
          const idx = state.items ? state.items.findIndex(x => x.id === it.id) : -1;
          if (idx >= 0) state.items[idx] = Object.assign({}, state.items[idx], { filename: r.name });
          try { await loadItems(); } catch (e) {}
        }
      } catch (e) {
        hint.textContent = '保存失败：' + (e.message || e);
        toast('保存失败：' + (e.message || e), 4000);
      }
      btn.disabled = false;
    };
  }
}

function fillTypeSelect(sel, kind, curValue) {
  const groups = ((state.facets || {}).type_groups || {})[kind || 'image'] || [];
  let opts = `<option value="">未设</option>` + groups.map(n =>
    `<option value="${esc(n)}" ${n === curValue ? 'selected' : ''}>${esc(n)}</option>`).join('');
  if (curValue && !groups.includes(curValue)) {
    opts += `<option value="${esc(curValue)}" selected>${esc(curValue)}</option>`;
  }
  sel.innerHTML = opts;
  sel.value = curValue || '';
}

/* 抽屉里的参考图（视频条目带的，可以在这里加 / 删；每张下面带自己的提示词） */
function escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function renderItemRefs(it) {
  const row = $('dRefRow');
  const strip = $('dRefStrip');
  if (!row || !strip) return;
  const isVid = (it && it.kind === 'video');
  const refs = (it && Array.isArray(it.refs)) ? it.refs : [];
  const ps = (it && Array.isArray(it.ref_prompts)) ? it.ref_prompts : [];
  row.hidden = !isVid;                 // 视频条目常显这一项，其他类型不露
  if (!isVid) { strip.innerHTML = ''; return; }
  $('dRefCount').textContent = refs.length ? `${refs.length} 张` : '还没加';
  strip.innerHTML = refs.map((p, i) => {
    const txt = (ps[i] || '').trim();
    return `<div class="refBox">`
      + `<div class="refThumb ${i === 0 ? 'first' : ''}" data-refview="${i}" title="点开：大图 + 这张图的提示词">`
      + `<img src="/api/item/${it.id}/ref/${i}" alt="" loading="lazy">`
      + `<span class="num">${i + 1}</span>`
      + `<span class="x" data-refdel="${i}" title="去掉这张">×</span></div>`
      + `<div class="rpText" data-refpedit="${i}" title="点开：大图 + 这张图的提示词">`
      + (txt ? escHtml(refBrief(txt)) : '<span class="rpEmpty">+ 写这张图的提示词</span>')
      + `</div></div>`;
  }).join('')
    + `<button type="button" class="refAdd refAddSm" id="dRefAdd" title="加参考图">+ 参考图</button>`;
}

/* 点参考图（或它下面的小字）→ 大图 + 这张图的提示词 一起弹出来，可以直接复制 */
const RV = { id: 0, idx: 0, n: 0, ps: [] };

function openRefViewer(i) {
  const id = Number($('drawer').dataset.id || (drawerItem && drawerItem.id));
  if (!id || !drawerItem) return;
  const refs = drawerItem.refs || [];
  if (!refs.length) return;
  RV.id = id;
  RV.n = refs.length;
  RV.ps = (drawerItem.ref_prompts || []).slice();
  while (RV.ps.length < RV.n) RV.ps.push('');
  rvShow(i);
  $('refViewModal').hidden = false;
}

function rvShow(i) {
  RV.idx = Math.max(0, Math.min(i, RV.n - 1));
  $('rvHead').textContent = `参考图 ${RV.idx + 1} / ${RV.n}`;
  $('rvImg').src = `/api/item/${RV.id}/ref/${RV.idx}`;
  $('rvText').value = RV.ps[RV.idx] || '';
  $('rvWc').textContent = `${$('rvText').value.length} 字`;
  $('rvPrev').hidden = RV.idx <= 0;
  $('rvNext').hidden = RV.idx >= RV.n - 1;
}

async function rvSave(silent) {
  const v = $('rvText').value;
  try {
    const r = await jfetch(`/api/item/${RV.id}/ref/${RV.idx}/prompt`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: v }),
    });
    RV.ps[RV.idx] = v;
    if (drawerItem) drawerItem.ref_prompts = r.ref_prompts || RV.ps;
    renderItemRefs(drawerItem);
    if (!silent) toast('这张图的提示词存好了', 2400);
    return true;
  } catch (e) { toast('存失败：' + (e.message || e), 4000); return false; }
}

/* 翻页前先把改过的存掉，免得来回切丢字 */
async function rvStep(d) {
  const cur = $('rvText').value;
  if (cur !== (RV.ps[RV.idx] || '')) await rvSave(true);
  rvShow(RV.idx + d);
}

async function rvCopy() {
  const v = $('rvText').value || '';
  if (!v.trim()) return toast('这张还没写提示词', 2200);
  try {
    await navigator.clipboard.writeText(v);
    toast('提示词已复制', 2200);
  } catch (e) {
    const t = $('rvText');
    t.focus(); t.select();
    try { document.execCommand('copy'); toast('提示词已复制', 2200); }
    catch (er) { toast('复制失败，手动选中复制吧', 3000); }
  }
}

function closeRefViewer() { $('refViewModal').hidden = true; }

async function addDrawerRefs() {
  const id = Number($('drawer').dataset.id || (drawerItem && drawerItem.id));
  if (!id) return toast('先开一条视频');
  const fl = $('dRefInput').files;
  if (!fl || !fl.length) return;
  const fd = new FormData();
  for (const f of fl) fd.append('files', f, f.name);
  $('dRefInput').value = '';
  try {
    const r = await jfetch(`/api/item/${id}/refs`, { method: 'POST', body: fd });
    if (drawerItem) drawerItem.refs = (drawerItem.refs || []).concat(new Array(r.added || 0).fill(''));
    toast(`加了 ${r.added} 张参考图，现在 ${r.refs} 张`, 3200);
    const it = await jfetch('/api/item/' + id);
    drawerItem = it;
    renderItemRefs(it);
  } catch (e) { toast('加参考图失败：' + (e.message || e), 4000); }
}

async function delDrawerRef(i) {
  const id = Number($('drawer').dataset.id || (drawerItem && drawerItem.id));
  if (!id) return;
  try {
    const r = await jfetch(`/api/item/${id}/ref/${i}`, { method: 'DELETE' });
    const it = await jfetch('/api/item/' + id);
    drawerItem = it;
    renderItemRefs(it);
    toast(`去掉了，还剩 ${r.refs} 张`, 2600);
  } catch (e) { toast('删除失败：' + (e.message || e), 4000); }
}

async function openDrawer(id) {
  let it = state.items.find(x => x.id === id);
  if (!it) {
    try { it = await jfetch('/api/item/' + id); } catch (e) { return toast('读取失败'); }
  }
  state.cur = state.items.findIndex(x => x.id === id);
  const detail = await jfetch('/api/item/' + id).catch(() => it);
  it = detail || it;
  drawerItem = it;

  $('dTitle').textContent = it.filename;
  await renderMedia(it);
  $('fType').value = it.type || '';
  fillTypeSelect($('fType'), it.kind || 'image', it.type || '');
  $('fProject').value = it.project || '';
  $('fSubject').value = it.subject || '';
  $('fTags').value = (it.tags || []).join(',');
  $('fPrompt').value = it.prompt || '';
  renderItemRefs(it);
  // 字段显隐按「页签 × 字段」统一收口，别再各页签各打一块补丁
  const kind = it.kind || 'image';
  const isVid = kind === 'video';
  const isDoc = kind === 'doc';
  const isSk = kind === 'skill';
  const isLink = kind === 'link';
  const isAudio = kind === 'audio';
  const showRow = (id, on) => { const el = $(id); if (el) el.hidden = !on; };
  // 用途所有页签都能填；「项目」这一栏全部收起（音乐本来也没用它，其余页签明确不要）
  showRow('mRowType', true);
  showRow('mProjectCell', false);
  $('mRowType').classList.add('one');   // 项目收起后，「用途」独占整行
  // 标签：只在音乐、文档里保留；图片 / 视频 / 链接 / skill 不再显示这一栏
  showRow('mTagsRow', isAudio || isDoc);
  // 角色主体：只有图片有；负面提示词 / 模型 / 参数 已按用户要求从图片里整栏去掉
  showRow('mSubjectRow', kind === 'image');
  showRow('mNegWrap', false);
  showRow('mRowModel', false);
  // 提示词：只有图片、视频有
  showRow('mPromptRow', kind === 'image' || isVid);
  // 备注：只剩音乐可改；图片 / 链接 按要求收起
  showRow('mNoteRow', isAudio);
  // 链接的账号密码块
  showRow('mLinkAuth', isLink);
  const metaBlocks = $('mBlocks');
  if (metaBlocks) metaBlocks.hidden = false;
  // 文档：下载入口挪到最下方按钮行，和收藏/保存/移出库并排
  const ddl = $('dDocDownload');
  if (ddl) {
    ddl.hidden = !isDoc;
    ddl.href = '/download/' + it.id;
    ddl.setAttribute('download', it.filename || '');
  }
  // 抽屉版式：预览占满上方 + 字段区贴底
  const drawerEl = $('drawer');
  if (drawerEl) {
    drawerEl.classList.toggle('docMode', isDoc);
    drawerEl.classList.toggle('skillMode', isSk);
  }
  $('fNegative').value = it.negative || '';
  $('fModel').value = it.model || '';
  $('fParams').value = it.params || '';
  $('fNote').value = it.note || '';
  $('fAccountName').value = it.account_name || '';
  $('fAccount').value = it.account || '';
  $('fPassword').value = it.password || '';
  const pw = $('fPassword');
  pw.type = 'password';
  $('btnPwEye').textContent = '显示密码';
  $('dFav').textContent = it.favorite ? '已收藏 ★' : '收藏';
  const dims = (it.width && it.height) ? `${it.width}×${it.height}` : '尺寸未知';
  const dur = fmtDur(it.duration);
  const kindTxt = KIND_LABEL[kind] || '图片';
  const stamp = `入库 ${it.created_at}　更新 ${it.updated_at}`;
  $('dInfo').innerHTML = isLink
    ? `链接　${stamp}`
    : `${kindTxt}　${dims}${dur ? `　${dur}` : ''}　${fmtSize(it.size)}　${(it.ext || '').toUpperCase()}<br>${stamp}` +
      (it.path_exists === false ? '<br><span style="color:#c4574f">源文件已不存在</span>' : '');
  $('dPath').textContent = it.path;
  // 文档 / skill 条目：文件信息行不需要显示
  const infoEl = $('dInfo');
  if (infoEl) infoEl.hidden = isDoc || isSk;

  $('drawer').hidden = false;
  $('mask').hidden = false;
  $('drawer').dataset.id = it.id;
}

function closeDrawer() {
  $('drawer').hidden = true;
  $('mask').hidden = true;
  resetMediaPanes();
}

function step(dir) {
  if (state.cur < 0) return;
  const n = state.cur + dir;
  if (n < 0 || n >= state.items.length) return;
  openDrawer(state.items[n].id);
}

async function saveCurrent() {
  const id = Number($('drawer').dataset.id);
  if (!id) return;
  const it = state.items.find(x => x.id === id) || {};
  // 链接条目只有备注可改，其它字段已收起，不参与提交
  const isLink = (it.kind || 'image') === 'link';
  const tags = $('fTags').value.split(',').map(s => s.trim()).filter(Boolean);
  const payload = isLink ? {
    type: $('fType').value,
    project: $('fProject').value.trim(),
    tags: tags,
    note: $('fNote').value,
    account_name: $('fAccountName').value,
    account: $('fAccount').value,
    password: $('fPassword').value,
  } : {
    type: $('fType').value,
    project: $('fProject').value,
    subject: $('fSubject').value,
    tags: tags,
    prompt: $('fPrompt').value,
    negative: $('fNegative').value,
    model: $('fModel').value,
    params: $('fParams').value,
    note: $('fNote').value,
  };
  try {
    const updated = await jfetch('/api/item/' + id, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const idx = state.items.findIndex(x => x.id === id);
    if (idx >= 0) state.items[idx] = Object.assign(state.items[idx], updated);
    refreshCard(id, updated);
    $('dFav').textContent = updated.favorite ? '已收藏 ★' : '收藏';
    // 链接条目额外写回 links.json，避免下次扫描被旧值覆盖（统一走上传接口）
    if ((updated.kind === 'link') && updated.path) {
      const fd = new FormData();
      fd.append('url', updated.path);
      fd.append('title', updated.filename || '');
      fd.append('type', updated.type || '');
      fd.append('project', updated.project || '');
      fd.append('tags', (updated.tags || []).join(','));
      fd.append('note', updated.note || '');
      fd.append('account_name', updated.account_name || '');
      fd.append('account', updated.account || '');
      fd.append('password', updated.password || '');
      fd.append('replace', '1');
      await jfetch('/api/upload_link', { method: 'POST', body: fd }).catch(() => {});
    }
    toast('已保存');
    // 改完用途/标签就把文件挪到对应目录（链接/文档/skill 不参与）
    if (['image', 'video', 'audio'].indexOf(updated.kind) >= 0) {
      await zcMove([id], updated.kind, updated.type || '', zcTagFor(updated, null));
    }
    loadFacets();
  } catch (e) {
    toast('保存失败：' + e.message, 4000);
  }
}

function refreshCard(id, it) {
  const el = document.querySelector(`.card[data-id="${id}"]`);
  if (!el) return;
  const kind = it.kind || 'image';
  // doc / skill / 音乐 / 链接堵副行有各自的拼法，整张卡重画最稳，别用通用规则硬套
  if (kind === 'doc' || kind === 'skill' || kind === 'audio' || kind === 'link') {
    const wasSel = el.classList.contains('sel');
    el.insertAdjacentHTML('beforebegin', cardHtml(it));
    const neo = el.previousElementSibling;
    if (neo) {
      if (wasSel) neo.classList.add('sel');
      if (el.getAttribute('draggable') === 'true') neo.setAttribute('draggable', 'true');
    }
    el.remove();
    applyDraggable();
    return;
  }
  const badge = el.querySelector('.badge');
  badge.textContent = it.type || it.project || KIND_LABEL[it.kind || 'image'] || '未分类';
  badge.classList.toggle('dim', !it.type);
  const dirLast = (it.dir || '').split(/[\\/]/).filter(Boolean).pop() || '';
  const dims = (it.width && it.height) ? `${it.width}×${it.height}` : '';
  el.querySelector('.cardSub').textContent = it.subject || dims || dirLast;
  const old = el.querySelector('.hasPrompt');
  if (it.prompt && !old) {
    const s = document.createElement('span');
    s.className = 'hasPrompt'; s.textContent = 'P';
    el.appendChild(s);
  } else if (!it.prompt && old) old.remove();
}

async function toggleFav() {
  const id = Number($('drawer').dataset.id);
  if (!id) return;
  const idx = state.items.findIndex(x => x.id === id);
  const cur = idx >= 0 ? (state.items[idx].favorite || 0) : 0;
  try {
    const it = await jfetch('/api/item/' + id, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ favorite: cur ? 0 : 1 }),
    });
    if (idx >= 0) state.items[idx].favorite = it.favorite;
    $('dFav').textContent = it.favorite ? '已收藏 ★' : '收藏';
    const card = document.querySelector(`.card[data-id="${id}"]`);
    if (card) {
      const m = card.querySelector('.favMark');
      if (it.favorite && !m) {
        const s = document.createElement('span');
        s.className = 'favMark'; s.textContent = '★'; card.appendChild(s);
      } else if (!it.favorite && m) m.remove();
    }
    loadFacets();
  } catch (e) { toast('操作失败：' + e.message); }
}

async function unlinkCurrent() {
  const id = Number($('drawer').dataset.id);
  if (!id) return;
  if (!confirm('把这条从库里移除？（磁盘上的原文件不会被删除）')) return;
  try {
    await jfetch('/api/item/' + id + '/unlink', { method: 'DELETE' });
    state.items = state.items.filter(x => x.id !== id);
    document.querySelector(`.card[data-id="${id}"]`)?.remove();
    closeDrawer();
    loadFacets();
    toast('已移出库（原文件保留）');
  } catch (e) { toast('移除失败：' + e.message); }
}

const DELETE_CONFIRM = { resolve: null };
function confirmDiskDelete(detail) {
  return new Promise(resolve => {
    let first = true;
    try { first = localStorage.getItem('zc.diskDeleteWarningSeen') !== '1'; } catch (e) {}
    $('delTitle').textContent = first ? '首次删除提醒' : '确认永久删除';
    $('delFirst').hidden = !first;
    $('delDetail').textContent = detail + '\n\n此操作不可恢复。';
    DELETE_CONFIRM.resolve = resolve;
    $('deleteModal').hidden = false;
  });
}
function finishDiskDelete(ok) {
  $('deleteModal').hidden = true;
  if (ok) { try { localStorage.setItem('zc.diskDeleteWarningSeen', '1'); } catch (e) {} }
  const done = DELETE_CONFIRM.resolve;
  DELETE_CONFIRM.resolve = null;
  if (done) done(!!ok);
}

/* 卡片右上角 × ：删条目 + 磁盘原文件一起删（不可恢复） */
async function cardUnlink(id, card) {
  const it = state.items.find(x => x.id === id) || {};
  const name = it.filename || it.path || ('#' + id);
  const isLink = (it.kind || 'image') === 'link';
  const body = isLink
    ? 'links.json 里的记录和封面图会一起删掉。'
    : (it.size ? `文件大小 ${fmtSize(it.size)}。` : '') + '磁盘上的原文件会被一并删除。';
  const detail = `${name}\n${body}`;
  if (!await confirmDiskDelete(detail)) return;
  try {
    const res = await jfetch('/api/item/' + id + '/purge', { method: 'DELETE' });
    state.items = state.items.filter(x => x.id !== id);
    card?.remove();
    loadFacets();
    if (res && res.failed && res.failed.length) {
      toast(`条目已删，但有 ${res.failed.length} 个文件删不掉（可能正被占用）`, 4500);
    } else {
      toast(res && res.freed_bytes ? `已删除，释放 ${fmtSize(res.freed_bytes)}` : '已删除');
    }
  } catch (e) {
    toast('删除失败：' + e.message, 4000);
  }
}

/* ------------------------------------------------ 扫描状态 */
function pollScan() {
  clearInterval(state.scanTimer);
  state.scanTimer = setInterval(async () => {
    let st;
    try { st = await jfetch('/api/scan/status'); } catch (e) { return; }
    if (st.running) {
      const s = st.stats || {};
      if ($('statline')) $('statline').textContent = `扫描中 ${s.seen || 0} 个 · 新增 ${s.added || 0} · 跳过 ${s.skipped || 0}`;
      return;
    }
    clearInterval(state.scanTimer);
    if (st.total) {
      toast(`扫描完成：新增 ${st.total.added || 0}，跳过 ${st.total.skipped || 0}，失败 ${st.total.failed || 0}，配对提示词 ${st.total.prompts || 0}`, 4200);
    } else if (st.error) {
      toast('扫描出错：' + st.error, 6000);
    }
    loadFacets();
    loadItems(true);
  }, 1600);
}

/* ------------------------------------------------ 多选批量归类（把一批文件挪到副标签，可选再加子标签） */
const MULTI = { on: false, ids: new Set() };
const BULK = { type: '', tags: new Set() };   // type = 副标签（每件一个）；tags = 子标签（可多个）

function multiSync() {
  document.querySelectorAll('#grid .card').forEach(c => {
    c.classList.toggle('picked', MULTI.ids.has(Number(c.dataset.id)));
  });
  const n = MULTI.ids.size;
  const cnt = $('multiCount');
  if (cnt) cnt.textContent = n ? `已选 ${n} 个` : '还没选';
  const btn = $('btnMultiTag');
  if (btn) {
    btn.disabled = !n;
    btn.textContent = n ? `批量归类（${n}）` : '批量归类';
  }
  const dbtn = $('btnMultiDel');
  if (dbtn) {
    dbtn.disabled = !n;
    dbtn.textContent = n ? `批量删除（${n}）` : '批量删除';
  }
}

function multiSet(on) {
  MULTI.on = !!on;
  if (!MULTI.on) MULTI.ids.clear();
  document.body.classList.toggle('multimode', MULTI.on);
  const b = $('btnMulti');
  if (b) {
    b.classList.toggle('on', MULTI.on);
    b.textContent = MULTI.on ? '多选中' : '多选';
  }
  const acts = $('multiActs');
  if (acts) acts.hidden = !MULTI.on;
  applyDraggable();
  multiSync();
  if (MULTI.on) toast('点卡片就是勾选：要归类点「批量归类」，要删点「批量删除」', 3600);
}

function togglePick(id) {
  if (MULTI.ids.has(id)) MULTI.ids.delete(id); else MULTI.ids.add(id);
  multiSync();
}

/** 批量删除：勾中的条目连同磁盘原文件一起抹掉，删完找不回来，所以先问一遍 */
async function multiPurge() {
  const n = MULTI.ids.size;
  if (!n) return toast('先在卡片上勾几个文件');
  const ids = [...MULTI.ids];
  if (!await confirmDiskDelete(`将删除勾中的 ${n} 个文件。\n条目和磁盘上的原文件会一起永久删除。`)) return;
  try {
    const r = await jfetch('/api/items/purge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids }),
    });
    multiSet(false);
    await loadFacets();
    loadItems(true);
    let msg = `删掉 ${r.count} 个，腾出 ${r.freed_mb} MB`;
    if ((r.missing || []).length) msg += `，${r.missing.length} 个没找到（可能已经删过了）`;
    if ((r.failed || []).length) msg += `，${r.failed.length} 个的原文件没删成（被占用？）`;
    toast(msg, 5000);
  } catch (e) { toast('删除失败：' + (e.message || e), 5000); }
}

/** 副标签（用途）池：预设用途 + 库里实际用过的用途；全页签时取并集 */
function bulkUsePool() {
  const f = state.facets || {};
  const groups = f.type_groups || {};
  const counts = {};
  Object.keys(f.types_by_kind || {}).forEach(k => {
    if (state.kind && k !== state.kind) return;
    (f.types_by_kind[k] || []).forEach(t => { if (t.name) counts[t.name] = (counts[t.name] || 0) + t.count; });
  });
  let names = [];
  if (state.kind) names = (groups[state.kind] || []).slice();
  else Object.keys(groups).forEach(k => (groups[k] || []).forEach(n => { if (!names.includes(n)) names.push(n); }));
  Object.keys(counts).forEach(n => { if (!names.includes(n)) names.push(n); });
  return names.map(n => ({ name: n, count: counts[n] || 0 }));
}

/** 副标签那一排：单选，第一项是「不改」 */
function renderBulkUses() {
  const box = $('bkUses');
  if (!box) return;
  const pool = bulkUsePool();
  const items = [{ name: '', count: 0, none: true }].concat(pool);
  box.innerHTML = items.map(u => {
    const on = (BULK.type || '') === (u.name || '');
    const label = u.none ? '不改副标签' : `${esc(u.name)}${u.count ? ' ' + u.count : ''}`;
    return `<div class="bkTag${on ? ' on' : ''}${u.none ? ' use' : ''}" data-bkuse="${esc(u.name)}" title="${u.none ? '保持原来的副标签不动' : '把这批文件挪到「' + esc(u.name) + '」里'}">${label}</div>`;
  }).join('');
}

/** 选中副标签下面挂的子标签池：和左边标签栏同一套归属（手建的子标签在前，这批文件已用过的标签在后） */
function bulkSubPool() {
  const f = state.facets || {};
  const byKind = f.sub_groups_by_kind || {};
  const usedByKind = f.sub_tags_by_type || {};
  const type = BULK.type || '';
  if (!type) return [];
  const list = [];
  const add = n => { if (n && list.indexOf(n) < 0) list.push(n); };
  if (state.kind) {
    ((byKind[state.kind] || {})[type] || []).forEach(add);
    ((usedByKind[state.kind] || {})[type] || []).forEach(add);
  } else {
    Object.keys(byKind).forEach(k => ((byKind[k] || {})[type] || []).forEach(add));
    Object.keys(usedByKind).forEach(k => ((usedByKind[k] || {})[type] || []).forEach(add));
    ((f.sub_groups || {})[type] || []).forEach(add);   // 老后端兜底
  }
  return list;
}

/** 当前板块里已知的子标签 + 它挂在哪个副标签下（只列本板块的，绝不跨板块混） */
function bulkAllSubs() {
  const f = state.facets || {};
  const kd = state.kind || '';
  const out = [];
  const push = (type, name) => {
    if (!type || !name) return;
    if (out.some(x => x.type === type && x.name === name)) return;
    out.push({ type, name });
  };
  const byKind = f.sub_groups_by_kind || {};
  Object.keys(byKind).forEach(k => {
    if (kd && k !== kd) return;                 // 图片页只看图片的子标签
    const m = byKind[k] || {};
    Object.keys(m).forEach(t => (m[t] || []).forEach(n => push(t, n)));
  });
  const usedByKind = f.sub_tags_by_type || {};
  Object.keys(usedByKind).forEach(k => {
    if (kd && k !== kd) return;
    const m = usedByKind[k] || {};
    Object.keys(m).forEach(t => (m[t] || []).forEach(n => push(t, n)));
  });
  if (!kd) {                                    // 老后端兜底只在「没有具体板块」时用，避免串味
    const legacy = f.sub_groups || {};
    Object.keys(legacy).forEach(t => (legacy[t] || []).forEach(n => push(t, n)));
  }
  return out;
}

/** 子标签那一排：多选，只列「当前选中的副标签」下面的子标签 */
function renderBulkTags() {
  const box = $('bkTags');
  if (!box) return;
  const all = bulkSubPool();
  const type = BULK.type || '';
  if (!type) {
    // 还没选副标签时也要能看见已建好的子标签，否则用户会以为「刚建的标签没生效」
    const every = bulkAllSubs();
    box.innerHTML = every.length
      ? `<span class="bkEmpty">「${esc(KIND_LABEL[state.kind] || '本板块')}」自己的子标签：点一下会自动归到它所属的副标签（也可以先点上面的副标签）</span>`
        + every.map(s => `<div class="bkTag" data-bktag="${esc(s.name)}" data-bktag-parent="${esc(s.type)}"`
          + ` title="挂在「${esc(s.type)}」下；点一下 = 选它，并把副标签切到「${esc(s.type)}」">`
          + `${esc(s.type)} · ${esc(s.name)}</div>`).join('')
      : '<span class="bkEmpty">还没有子标签，去左边的标签栏新建</span>';
    return;
  }
  box.innerHTML = all.length
    ? all.map(t => `<div class="bkTag${BULK.tags.has(t) ? ' on' : ''}" data-bktag="${esc(t)}" title="点一下加这个子标签">${esc(t)}</div>`).join('')
    : `<span class="bkEmpty">「${esc(type)}」下面还没有子标签，去左边的标签栏新建</span>`;
}

function openBulk() {
  if (!MULTI.ids.size) return toast('先在卡片上勾几个文件');
  // 左边正好在筛某个副标签，就带进来：这样一打开就能看到它下面的子标签
  BULK.type = state.type || '';
  BULK.tags = new Set();
  $('bkCount').textContent = `对勾中的 ${MULTI.ids.size} 个文件生效`;
  renderBulkUses();
  renderBulkTags();
  $('bulkModal').hidden = false;
}

function closeBulk() {
  if ($('bulkModal')) $('bulkModal').hidden = true;
}

async function doBulkApply() {
  const ids = [...MULTI.ids];
  if (!ids.length) return toast('还没勾文件');
  const type = BULK.type;
  const tags = [...BULK.tags];
  if (tags.length && !type) return toast('选子标签前先选它挂在哪个副标签下');
  if (!type && !tags.length) return toast('副标签和子标签都没选，没东西可改');
  const body = { ids };
  if (type) body.type = type;                 // 挪到副标签；不选 = 不动
  if (tags.length) body.tags_add = tags;      // 子标签追加，不删原来的
  // 列表一会儿会被重载，先留一份快照，好在磁盘上按 kind/用途/子标签分组挪文件
  const snap = {};
  ids.forEach(i => {
    const it = state.items.find(x => x.id === i);
    if (it) snap[i] = { id: it.id, kind: it.kind, type: it.type, tags: (it.tags || []).slice() };
  });
  try {
    const r = await jfetch('/api/bulk', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const moved = await zcMoveIds(ids, { type: type || undefined, tags, snapshot: snap });
    closeBulk();
    multiSet(false);
    await loadFacets();
    loadItems(true);
    const what = [];
    if (type) what.push(`挪到副标签「${type}」`);
    if (tags.length) what.push(`加了子标签 ${tags.join(' / ')}`);
    const dirMsg = (moved && moved.moved && moved.moved.length) ? `，磁盘上挪了 ${moved.moved.length} 个` : '';
    toast(`已归类 ${r.updated || ids.length} 个文件：${what.join('，')}${dirMsg}`, 4200);
  } catch (e) { toast('归类失败：' + e.message, 4200); }
}

function bindMultiOnce() {
  $('btnMulti').addEventListener('click', () => multiSet(!MULTI.on));
  $('btnMultiExit').addEventListener('click', () => multiSet(false));
  $('btnMultiTag').addEventListener('click', openBulk);
  $('btnMultiDel').addEventListener('click', multiPurge);
  $('bkClose').addEventListener('click', closeBulk);
  $('bkDo').addEventListener('click', doBulkApply);
  $('bkUses').addEventListener('click', e => {
    const c = e.target.closest('[data-bkuse]');
    if (!c) return;
    const t = c.dataset.bkuse || '';
    BULK.type = (BULK.type === t) ? '' : t;     // 再点一次取消
    // 换了副标签：之前勾的子标签如果不在新副标签底下，一并清掉
    const pool = bulkSubPool();
    BULK.tags = new Set([...BULK.tags].filter(x => pool.includes(x)));
    renderBulkUses();
    renderBulkTags();
  });
  $('bkTags').addEventListener('click', e => {
    const c = e.target.closest('[data-bktag]');
    if (!c) return;
    const t = c.dataset.bktag;
    const par = c.dataset.bktagParent || '';
    // 没先选副标签时点「父·子」：先把副标签切到这个父级，再勾上子标签
    if (par && par !== BULK.type) {
      BULK.type = par;
      const pool = bulkSubPool();
      BULK.tags = new Set([...BULK.tags].filter(x => pool.includes(x)));
      renderBulkUses();
    }
    if (BULK.tags.has(t)) BULK.tags.delete(t); else BULK.tags.add(t);
    renderBulkTags();
  });
}

/* ------------------------------------------------ 视频上传：预览 + 参考图 + 提示词 */
const UP_REFS = { files: [], urls: [], prompts: [] };
let UP_VID_URL = '';

function clearUpRefs() {
  UP_REFS.files = [];
  UP_REFS.urls.forEach(u => { try { URL.revokeObjectURL(u); } catch (e) {} });
  UP_REFS.urls = [];
  UP_REFS.prompts = [];
  renderUpRefs();
}

/* 小框只放两行摘要，全文在点开的大框里 */
function refBrief(s) {
  const t = String(s || '').replace(/\s+/g, ' ').trim();
  return t.length > 22 ? t.slice(0, 22) + '…' : t;
}

/* 每张参考图自己一张卡：缩略图 + 这张图专用的提示词（跟视频提示词分开） */
function renderUpRefs() {
  const strip = $('upRefStrip');
  if (!strip) return;
  strip.innerHTML = UP_REFS.files.map((f, i) =>
    `<div class="refCard">`
    + `<div class="refThumb ${i === 0 ? 'first' : ''}">`
    + `<img src="${UP_REFS.urls[i]}" alt="">`
    + `<span class="num">${i + 1}</span>`
    + `<span class="x" data-reftrash="${i}" title="去掉这张">×</span></div>`
    + `<div class="refPrompt" data-refprompt="${i}" title="点一下在大框里写 / 粘贴">`
    + ((UP_REFS.prompts[i] || '').trim()
        ? escHtml(refBrief(UP_REFS.prompts[i]))
        : `<span class="refPromptEmpty">点一下，在大框里写参考图${i + 1} 的提示词</span>`)
    + `</div>`
    + `</div>`).join('');
  $('upRefAdd').hidden = false;
  syncMatMeta();
}

/* 卡脚那行：分辨率 · 时长 · 参考图几 张 */
const UP_VID_META = { res: '', dur: '' };
function syncMatMeta() {
  const el = $('upMatMeta');
  if (!el) return;
  const seg = [];
  if (UP_VID_META.res) seg.push(UP_VID_META.res);
  if (UP_VID_META.dur) seg.push(UP_VID_META.dur);
  seg.push(`参考图 ${UP_REFS.files.length} 张`);
  el.innerHTML = seg.map(s => `<b>${s}</b>`).join(' · ');
}

function upWordCount() {
  const v = $('upPromptV');
  if (!v) return;
  const n = (v.value || '').replace(/\s/g, '').length;
  $('upWc').textContent = `总字数 ${n}`;
}

/* ------------------------------------------------ 大提示词框（小框点一下就弹，整段粘贴用） */
let PM_SINK = null;
function pmCount() {
  const n = ($('pmText').value || '').length;
  $('pmWc').textContent = `${n} 字`;
}
function openPromptBig(head, get, set) {
  PM_SINK = { set, get };
  $('pmHead').textContent = head || '提示词';
  $('pmText').value = (get && get()) || '';
  pmCount();
  $('pmModal').hidden = false;
  setTimeout(() => {
    const t = $('pmText');
    try { t.focus(); t.setSelectionRange(t.value.length, t.value.length); } catch (e) {}
  }, 40);
}
function closePromptBig(commit) {
  if (commit && PM_SINK && PM_SINK.set) PM_SINK.set($('pmText').value);
  $('pmModal').hidden = true;
  PM_SINK = null;
}
/* 参考图卡上第 i 张的小框 → 弹大框 */
function openRefPromptBig(i) {
  openPromptBig(`参考图${i + 1} 的提示词`,
    () => UP_REFS.prompts[i] || '',
    v => {
      UP_REFS.prompts[i] = v;
      renderUpRefs();
    });
}

function loadVidPreview(file) {
  const prev = $('upVidPrev');
  const empty = $('upVidEmpty');
  if (UP_VID_URL) { try { URL.revokeObjectURL(UP_VID_URL); } catch (e) {} UP_VID_URL = ''; }
  if (!file) {
    prev.hidden = true;
    prev.removeAttribute('src');
    empty.hidden = false;
    $('upVidRes').textContent = '— × —';
    return;
  }
  if (file.nativePath) {
    prev.src = '/api/native_file?path=' + encodeURIComponent(file.nativePath);
  } else {
    UP_VID_URL = URL.createObjectURL(file);
    prev.src = UP_VID_URL;
  }
  prev.hidden = false;
  empty.hidden = true;
  const showMeta = () => {
    const w = prev.videoWidth, h = prev.videoHeight;
    const d = prev.duration;
    const dur = (isFinite(d) && d > 0)
      ? `${Math.floor(d / 60)}:${String(Math.round(d % 60)).padStart(2, '0')}`
      : '';
    $('upVidRes').textContent = `${w || '—'} × ${h || '—'}${dur ? `   ${dur}` : ''}`;
    UP_VID_META.res = `${w || '—'} × ${h || '—'}`;
    UP_VID_META.dur = dur || '';
    syncMatMeta();
  };
  prev.onloadedmetadata = showMeta;
  prev.onloadeddata = showMeta;
}

/* ------------------------------------------------ 上传（字段随当前类型固定） */
const UP_ANY = 'image/*,video/*,audio/*';
const UPLOAD_SPEC = {
  image: {
    head: '上传图片', accept: UP_ANY, fileLabel: '图片 / 视频 / 音频都行，可多选',
    emptyLead: '还没选图片：点击',
    blocks: ['file', 'type', 'prompt'], doLabel: '确认上传',
    hint: '按文件自己的类型归位：图片进图片、视频进视频、音频进音乐，跟你停在哪个标签无关。用途默认用当前标签，可以改。',
  },
  video: {
    head: '上传视频', accept: UP_ANY, fileLabel: '视频文件，可多选',
    emptyLead: '还没选视频：点击',
    blocks: ['file'], doLabel: '确认上传', vid: true,
    hint: '视频自动抽首帧当封面、读出时长；参考图按 1、2、3 挂在这次传的这个视频上，不单独进图片库。',
  },
  audio: {
    head: '上传音乐', accept: UP_ANY, fileLabel: '音频 / 视频 / 图片都行，可多选',
    emptyLead: '还没选音乐：点击',
    blocks: ['file', 'song', 'artist'], doLabel: '确认上传',
    hint: '音频进音乐库，歌名不填就用文件名；在别的标签传进来的音频也一样。',
  },
  link: {
    head: '收藏一个网址', accept: '', fileLabel: '', emptyLead: '',
    blocks: ['url', 'title', 'cover'], doLabel: '存进链接库',
    hint: '网址 + 封面图 + 说明；封面不填就显示成域名卡片。',
  },
  skill: {
    head: '导入 skill', accept: '.md,.markdown', fileLabel: 'SKILL.md 本身，可多选',
    emptyLead: '还没选 SKILL.md：点击',
    blocks: ['file'], doLabel: '导入',
    hint: '这里只收 SKILL.md 文件本身；带配套脚本的目录请先整理好再单独上传 SKILL.md。',
  },
  doc: {
    head: '上传文档', accept: '.html,.htm,.md,.markdown,.txt,.pdf',
    fileLabel: '.html / .htm / .md / .markdown / .txt / .pdf，可多选',
    emptyLead: '还没选文档：点击',
    blocks: ['file'], doLabel: '上传进文档库',
    hint: '常见文档格式都能收：HTML、Markdown、纯文本、PDF。选完直接传，分类和标签都不用在这里填，进库后随时能改。要收网上的扣子分享页，用「收文档」那个入口。',
  },
};

/* ============ 统一的「选择文件 + 舞台」：所有带文件的页签共用 ============ */
const UP_FILE_URLS = [];
function extOf(name) { const m = /\.([^.\\/]+)$/.exec(name || ''); return m ? m[1].toUpperCase() : 'FILE'; }
function clearUpFileURLs() {
  UP_FILE_URLS.forEach(u => { try { URL.revokeObjectURL(u); } catch (e) {} });
  UP_FILE_URLS.length = 0;
}
let NATIVE_UP_FILES = [];
function nativeFileName(p) { return String(p || '').split(/[\\/]/).pop() || p; }
function nativeMediaType(name) {
  if (/\.(png|jpe?g|gif|webp|bmp|avif|tiff?)$/i.test(name)) return 'image/';
  if (/\.(mp4|mov|mkv|avi|webm|flv|m4v|wmv)$/i.test(name)) return 'video/';
  if (/\.(mp3|wav|flac|m4a|aac|ogg|opus|wma)$/i.test(name)) return 'audio/';
  return '';
}
function nativeDescriptor(path) {
  const name = nativeFileName(path);
  return { nativePath: path, name, size: 0, type: nativeMediaType(name) };
}
function uploadSourceWarning(r) {
  const n = r && r.source_remove_failed ? r.source_remove_failed.length : 0;
  return n ? `；${n} 个文件已入库，但源文件删除失败，原位置仍有副本` : '';
}
/* 选完文件后：空态文字消失，舞台里出「缩略图 + 文件名 + 大小」的卡片 */
function renderUpFiles() {
  if (!$('upFileList')) return;
  const kind = state.upKind || state.kind || 'image';
  const sp = UPLOAD_SPEC[kind] || UPLOAD_SPEC.image;
  const native = NATIVE_UP_FILES.length > 0;
  // 只有从本机选文件（原生路径）才涉及"移动还是复制"，浏览器选文件本来就是复制
  const modeRow = $('upModeRow');
  if (modeRow) modeRow.hidden = !native;
  if ($('upModeWarn')) $('upModeWarn').hidden = true;
  const fl = native ? NATIVE_UP_FILES : Array.from(($('upFiles').files) || []);
  const empty = $('upStageEmpty'), panel = $('upPickPanel'), list = $('upFileList'), meta = $('upPickMeta');
  clearUpFileURLs();
  if ($('upEmptyLead')) $('upEmptyLead').textContent = sp.emptyLead || '还没选文件：点击';
  if (!fl.length) {
    list.innerHTML = '';
    panel.hidden = true;
    empty.hidden = false;
    if (meta) { meta.textContent = ''; meta.classList.remove('on'); }
    return;
  }
  empty.hidden = true;
  panel.hidden = false;
  const total = fl.reduce((a, f) => a + (f.size || 0), 0);
  meta.textContent = native
    ? `已选 ${fl.length} 个 · ${upModeMove() ? '上传后删除源文件' : '复制进来，源文件保留'}`
    : `已选 ${fl.length} 个 · ${fmtSize(total)}`;
  meta.classList.add('on');
  list.innerHTML = fl.map(f => {
    let face = `<span class="ufExt">${extOf(f.name)}</span>`;
    if (/^image\//.test(f.type || '')) {
      const u = f.nativePath ? '/api/native_file?path=' + encodeURIComponent(f.nativePath) : URL.createObjectURL(f);
      if (!f.nativePath) UP_FILE_URLS.push(u);
      face = `<img class="ufImg" src="${esc(u)}" alt="">`;
    } else if (/^video\//.test(f.type || '')) {
      const u = f.nativePath ? '/api/native_file?path=' + encodeURIComponent(f.nativePath) : URL.createObjectURL(f);
      if (!f.nativePath) UP_FILE_URLS.push(u);
      face = `<video class="ufImg" src="${esc(u)}" preload="metadata" muted playsinline></video>`;
    }
    return `<div class="ufItem">${face}<span class="ufName" title="${esc(f.nativePath || f.name)}">${esc(f.name)}</span><span class="ufSize">${f.nativePath ? '迁移' : fmtSize(f.size)}</span></div>`;
  }).join('');
}

async function pickUploadFiles() {
  const kind = state.upKind || state.kind || 'image';
  const host = zcNativeHost();
  if (!host || kind === 'skill') {
    NATIVE_UP_FILES = [];
    $('upFiles').click();
    return;
  }
  try {
    const raw = await host.PickFiles('');
    if (!raw) return;
    const known = new Set(NATIVE_UP_FILES.map(f => f.nativePath.toLowerCase()));
    String(raw).split(/\r?\n/).map(s => s.trim()).filter(Boolean).forEach(p => {
      if (!known.has(p.toLowerCase())) NATIVE_UP_FILES.push(nativeDescriptor(p));
      known.add(p.toLowerCase());
    });
    $('upFiles').value = '';
    renderUpFiles();
    if ($('uploadModal').classList.contains('videomode')) {
      const vids = NATIVE_UP_FILES.filter(f => /^video\//.test(f.type || ''));
      loadVidPreview(vids[0] || null);
      if (vids.length > 1) toast(`这次选了 ${vids.length} 个视频，上面预览的是第 1 个；参考图会挂给它`, 4200);
      if (!vids.length) toast('选中的不是视频，播放器出不来', 3200);
    }
  } catch (e) { toast('选择文件失败：' + e); }
}

/* 链接页的封面：同一个舞台，选了就出大图预览 */
let UP_COVER_URL = '';
function renderUpCover() {
  if (!$('upCoverEmpty')) return;
  const f = $('upCover').files[0];
  const empty = $('upCoverEmpty'), prev = $('upCoverPrev'), img = $('upCoverImg'), meta = $('upCoverMeta');
  if (UP_COVER_URL) { try { URL.revokeObjectURL(UP_COVER_URL); } catch (e) {} UP_COVER_URL = ''; }
  if (!f) {
    empty.hidden = false;
    prev.hidden = true;
    img.removeAttribute('src');
    meta.textContent = '';
    return;
  }
  UP_COVER_URL = URL.createObjectURL(f);
  img.src = UP_COVER_URL;
  empty.hidden = true;
  prev.hidden = false;
  meta.textContent = `${f.name} · ${fmtSize(f.size)}`;
}

function openUpload() {
  const kind = state.kind || 'image';
  const sp = UPLOAD_SPEC[kind] || UPLOAD_SPEC.image;
  state.upKind = kind;
  $('upHead').textContent = sp.head;
  $('upDo').textContent = sp.doLabel;
  $('upHint').textContent = sp.hint + (zcNativeHost() && ['image', 'video', 'audio', 'doc'].includes(kind)
    ? ' 默认复制进来，原文件保留；选「移动」才会在入库后删除原文件。' : '');
  // 导入方式默认「复制」，避免默认删掉用户的原文件
  const modeRow0 = $('upModeRow');
  if (modeRow0) modeRow0.hidden = true;
  const modeCopy0 = document.querySelector('input[name="upmode"][value="copy"]');
  if (modeCopy0) modeCopy0.checked = true;
  const modeWarn0 = $('upModeWarn');
  if (modeWarn0) modeWarn0.hidden = true;

  const hasFile = !!sp.accept;
  // 视频页的「选择文件」长在播放器空态里，这块表单整体让位
  $('upBlkFile').hidden = (!hasFile || kind === 'video');
  if (hasFile) {
    const fi = $('upFiles');
    fi.accept = sp.accept;
    fi.multiple = true;
    fi.value = '';
    $('upFileFmt').textContent = sp.fileLabel;
  } else {
    $('upFiles').accept = '';
    $('upFiles').value = '';
    $('upFileFmt').textContent = '';
  }
  // 视频有自己的大播放器当舞台（「选择文件」按钮就在那里面），其余页签用统一舞台
  $('upStage').hidden = (kind === 'video');
  $('upFileFmt').hidden = (kind === 'video');
  NATIVE_UP_FILES = [];
  renderUpFiles();
  $('upBlkUrl').hidden = !sp.blocks.includes('url');
  $('upBlkTitle').hidden = !sp.blocks.includes('title');
  $('upBlkCover').hidden = !sp.blocks.includes('cover');
  $('upBlkType').hidden = !sp.blocks.includes('type');
  $('upBlkProject').hidden = !sp.blocks.includes('project');
  $('upBlkTags').hidden = !sp.blocks.includes('tags');
  $('upBlkPrompt').hidden = !sp.blocks.includes('prompt');
  $('upBlkSong').hidden = !sp.blocks.includes('song');
  $('upBlkArtist').hidden = !sp.blocks.includes('artist');
  $('upBlkNote').hidden = true;   // 上传时不再填「说明」：按种类该收的都收了，进库后还有需要再在别处补
  $('upRowTwo').hidden = $('upBlkType').hidden && $('upBlkProject').hidden;
  $('upRowTwo').classList.toggle('one', $('upBlkProject').hidden);   // 项目收起时「用途」独占整行

  $('upUrl').value = '';
  $('upTitleIn').value = '';
  $('upCover').value = '';
  renderUpCover();
  $('upProject').value = '';
  $('upTags').value = state.tag || '';      // 站在哪个子标签下上传，就默认挂这个子标签
  $('upPrompt').value = '';
  $('upNote').value = '';
  $('upSongName').value = '';
  $('upSongArtist').value = '';

  // 视频：换成「大播放器 + 参考图 + 提示词」那套，其余类型还是原来的表单
  const vidMode = !!sp.vid;
  $('uploadModal').classList.toggle('videomode', vidMode);
  $('upVidWrap').hidden = !vidMode;
  if (vidMode) {
    clearUpRefs();
    loadVidPreview(null);
    $('upPromptV').value = '';
    $('upVidNo').textContent = '1';
    UP_VID_META.res = ''; UP_VID_META.dur = '';
    syncMatMeta();
    upWordCount();
  } else if (UP_VID_URL) {
    try { URL.revokeObjectURL(UP_VID_URL); } catch (e) {}
    UP_VID_URL = '';
    $('upVidPrev').removeAttribute('src');
    $('upVidPrev').hidden = true;
    $('upVidEmpty').hidden = false;
  }

  fillTypeSelect($('upType'), kind, state.type || '');   // 副标签也默认带上
  const first = $('upType').querySelector('option[value=""]');
  if (first) first.textContent = '未分类';
  // 视频上传界面不露用途，但保留「站在哪个用途下上传就归哪个」的隐式归属
  if (!sp.blocks.includes('type') && kind !== 'video') $('upType').innerHTML = '<option value=""></option>';
  // 卡脚的方角标签显示这次会归到哪个用途
  const tSel = $('upType');
  const tVal = (tSel && tSel.value) || '';
  const tText = tVal ? (tSel.selectedOptions[0] || {}).textContent || tVal : '未分类';
  $('upMatType').textContent = tText.trim();
  $('upMatType').title = tVal ? `这次上传会归到「${tText.trim()}」` : '站在「全部用途」上传，归到未分类';

  $('uploadModal').hidden = false;
}

function closeUpload() { $('uploadModal').hidden = true; }

function upModeMove() {
  const el = document.querySelector('input[name="upmode"]:checked');
  return !!(el && el.value === 'move');
}

async function doUpload() {
  const kind = state.upKind || state.kind || 'image';
  const type = $('upType').value;
  const note = $('upNote').value.trim();
  try {
    if (kind === 'link') {
      const url = $('upUrl').value.trim();
      if (!url) return toast('先填网址');
      const fd = new FormData();
      fd.append('url', url);
      fd.append('title', $('upTitleIn').value.trim());
      fd.append('type', $('upType').value);
      fd.append('project', $('upProject').value.trim());
      fd.append('tags', $('upTags').value);
      fd.append('note', note);
      const cv = $('upCover').files[0];
      if (cv) fd.append('cover', cv);
      await jfetch('/api/upload_link', { method: 'POST', body: fd });
      toast('已存进链接库');
    } else if (kind === 'skill') {
      const fl = $('upFiles').files;
      if (!fl.length) return toast('先选 SKILL.md');
      const fd = new FormData();
      for (const f of fl) fd.append('files', f);
      fd.append('type', type);
      fd.append('note', note);
      const r = await jfetch('/api/skill/upload', { method: 'POST', body: fd });
      toast(`导入 ${r.saved.length} 个${r.skipped.length ? `，跳过 ${r.skipped.length} 个非 .md` : ''}`, 3500);
    } else if (kind === 'doc') {
      const fl = $('upFiles').files;
      if (!fl.length && !NATIVE_UP_FILES.length) return toast('先选文档：.html / .htm / .md / .txt / .pdf 都行');
      const fd = new FormData();
      for (const f of fl) fd.append('files', f, f.name);
      if (NATIVE_UP_FILES.length) fd.append('src_paths', NATIVE_UP_FILES.map(f => f.nativePath).join('\n'));
      fd.append('type', $('upType').value);
      fd.append('tags', $('upTags').value);
      fd.append('project', $('upProject').value.trim());
      fd.append('mode', NATIVE_UP_FILES.length ? (upModeMove() ? 'move' : 'copy') : 'copy');
      const r = await jfetch('/api/doc/import', { method: 'POST', body: fd });
      let msg = `收进文档库 ${r.saved.length} 个`;
      if (r.skipped && r.skipped.length) msg += `，跳过 ${r.skipped.length} 个（只认 html / md / txt / pdf）`;
      toast(msg + uploadSourceWarning(r), 4200);
    } else {
      const fl = $('upFiles').files;
      if (!fl.length && !NATIVE_UP_FILES.length) return toast('先选文件');
      const fd = new FormData();
      for (const f of fl) fd.append('files', f);
      if (NATIVE_UP_FILES.length) {
        // 原生选择器给的只是磁盘路径，没有 File 对象；后端 /api/upload 只认 files 字段。
        // 用本地服务把自己选的文件读回来，按真正的文件 part 提交，否则后端只会回「已入库 0 个」。
        let got = 0;
        for (const nf of NATIVE_UP_FILES) {
          try {
            const rr = await fetch('/api/native_file?path=' + encodeURIComponent(nf.nativePath));
            if (!rr.ok) throw new Error('HTTP ' + rr.status);
            const blob = await rr.blob();
            fd.append('files', new File([blob], nf.name, { type: blob.type || nf.type || 'application/octet-stream' }));
            got++;
          } catch (e) {
            toast('读源文件失败：' + nf.name + '（' + e.message + '）', 5000);
          }
        }
        if (!got) return;
        fd.append('src_paths', NATIVE_UP_FILES.map(f => f.nativePath).join('\n'));
        fd.append('mode', upModeMove() ? 'move' : 'copy');
      }
      fd.append('kind', kind);
      fd.append('type', type);
      fd.append('project', $('upProject').value.trim());
      fd.append('tags', $('upTags').value);
      // 视频弹窗用下面那个大提示词框；参考图挂在这次传的视频上
      const isVidUI = (state.upKind === 'video');
      fd.append('prompt', isVidUI ? $('upPromptV').value : $('upPrompt').value);
      fd.append('note', note);
      fd.append('song_title', $('upSongName').value.trim());
      fd.append('song_artist', $('upSongArtist').value.trim());
      if (isVidUI) {
        UP_REFS.files.forEach(f => fd.append('refs', f, f.name));
        fd.append('ref_prompts', JSON.stringify(UP_REFS.prompts.slice(0, UP_REFS.files.length)));
      }
      const r = await jfetch('/api/upload', { method: 'POST', body: fd });
      let msg = `已入库 ${r.saved.length} 个`;
      if (isVidUI && r.refs) msg += `，带参考图 ${r.refs} 张`;
      const other = (r.kinds || []).filter(k => k !== kind);
      if (other.length) {
        const names = other.map(k => KIND_LABEL[k] || k);
        msg += `，其中 ${other.length} 个进了${[...new Set(names)].join(' / ')}`;
      }
      if (r.skipped && r.skipped.length) msg += `，跳过 ${r.skipped.length} 个（认不出格式或迁移失败）`;
      toast(msg + uploadSourceWarning(r), 5200);
      // 入库后按「用途 / 子标签」把它们放进对应文件夹（标签即目录）
      const savedIds = (r.saved || []).map(x => (x && x.id) || x).filter(Boolean);
      if (savedIds.length) {
        const firstTag = String($('upTags').value || '').split(',').map(s => s.trim()).filter(Boolean)[0] || '';
        const snap = {};
        savedIds.forEach(i => { snap[i] = { id: i, kind, type, tags: firstTag ? [firstTag] : [] }; });
        const mv = await zcMoveIds(savedIds, { type, tags: firstTag ? [firstTag] : [], snapshot: snap });
        if (mv && mv.moved && mv.moved.length) toast(`已按标签放进对应文件夹（${mv.moved.length} 个）`, 3600);
      }
    }
    closeUpload();
    NATIVE_UP_FILES = [];
    $('upFiles').value = '';
    if (state.upKind === 'video') { clearUpRefs(); loadVidPreview(null); $('upPromptV').value = ''; upWordCount(); }
    loadFacets();
    loadItems(true);
  } catch (e) { toast('上传失败：' + e.message, 4000); }
}

/* ------------------------------------------------ 链接 */
/* ------------------------------------------------ 自定义用途 */
function openTypeModal() {
  ADD_MODE = 'type';
  const kind = state.kind;
  $('tyTitle').textContent = '新建用途';
  $('tyName').placeholder = '如：表情、打光、武器、机甲';
  $('tyHint').textContent = `会加到「${KIND_LABEL[kind] || '图片'}」这类条目的用途里`;
  $('tyName').value = '';
  $('typeModal').hidden = false;
  setTimeout(() => $('tyName').focus(), 30);
}
function closeTypeModal() {
  $('typeModal').hidden = true;
  ADD_MODE = 'type';
  $('tyTitle').textContent = '新建用途';
  $('tyName').placeholder = '如：表情、打光、武器、机甲';
}

async function doAddType() {
  const name = $('tyName').value.trim();
  if (!name) return toast('先填用途名称');
  if (ADD_MODE === 'sub') {
    if (!state.type) return toast('先点上面一个副标签，子标签挂在它底下');
    try {
      const r = await jfetch('/api/subtags', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: state.kind || 'image', type: state.type, name }),
      });
      await zcEnsure(state.kind || 'image', state.type, name);   // 标签就是磁盘目录：建同名文件夹
      closeTypeModal();
      await loadFacets();
      // 批量归类弹窗要是开着，顺手选中这个新标签，省得用户找不到
      if ($('bulkModal') && !$('bulkModal').hidden) {
        BULK.type = state.type;
        BULK.tags.add(name);
        renderBulkUses();
        renderBulkTags();
      }
      toast(`已在「${state.type}」下新建子标签「${name}」`);
    } catch (e) { toast('添加失败：' + (e.message || e), 4000); }
    return;
  }
  const kind = state.kind;
  try {
    const r = await jfetch('/api/types', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind, name }),
    });
    if (!r.ok) return toast(r.error || '添加失败');
    await zcEnsure(kind, name, '');                            // 用途一级目录
    closeTypeModal();
    await loadFacets();
    toast(`已添加用途「${name}」`);
  } catch (e) { toast('添加失败：' + e.message, 4000); }
}

async function delType(name) {
  const kind = state.kind || 'image';
  if (!confirm(`删掉用途标签「${name}」？\n\n• 用它标记的条目：不删、不改\n• 磁盘上的文件夹「${name}」：一起删掉；里面有文件的话先挪回上一级，不丢\n• 以后想用，可以在「+ 新建标签」里重建同名`)) return;
  try {
    await jfetch(`/api/types?kind=${encodeURIComponent(kind)}&name=${encodeURIComponent(name)}`,
      { method: 'DELETE' });
    const dm = await zcRmdir(kind, name, '', 'merge');
    if (state.type === name) { state.type = ''; loadItems(true); }
    await loadFacets();
    toast(dm && dm.moved_out
      ? `已删除用途「${name}」；文件夹里有 ${dm.moved_out} 个文件，已挪回上一级，没丢`
      : '已删除该用途，对应文件夹一并删除', dm && dm.moved_out ? 5200 : 3200);
  } catch (e) { toast('删除失败：' + e.message, 4000); }
}

/* ------------------------------------------------ 事件绑定 */
document.addEventListener('click', (e) => {
  if (suppressClick) return;
  // 多选模式：点卡片 = 勾选 / 取消（不播放、不开抽屉、不弹下载/列表选择器）
  if (MULTI.on) {
    const mc = e.target.closest('#grid .card');
    if (mc) {
      e.preventDefault();
      e.stopPropagation();
      return togglePick(Number(mc.dataset.id));
    }
  }
  // 播放列表选择器：点某一行 = 加到那个列表；点「新建列表」；点空白处收起
  const pkRow = e.target.closest('[data-pkadd]');
  if (pkRow) {
    e.stopPropagation();
    closePlPick();
    const _pid = Number(pkRow.dataset.pkadd);
    if (PLPICK.song) return plAddOnline(PLPICK.song, _pid);
    return plAdd(PLPICK.itemId, _pid);
  }
  if (e.target.closest('#plPickNew')) {
    e.stopPropagation();
    return plPickNewList();
  }
  if (!e.target.closest('#plPick') && !e.target.closest('[data-plitem]') && !e.target.closest('#pFav')) {
    closePlPick();
  }
  if (!e.target.closest('#qPick') && !e.target.closest('[data-dlitem]') && !e.target.closest('#pDownload')) {
    closeQPick();
  }
  const pb = e.target.closest('.cardPlay');
  if (pb) { playItem(pb.dataset.play, true); return; }
  const delx = e.target.closest('[data-deltype]');
  if (delx) { delType(delx.dataset.deltype); return; }
  if (e.target.closest('#chipAddType')) { openTypeModal(); return; }
  const delSub = e.target.closest('[data-delsub]');
  if (delSub) { delSubTag(delSub.dataset.delsub, delSub.dataset.subof, delSub.dataset.subkind); return; }
  if (e.target.closest('#chipAddTag')) { openSubTagModal(); return; }
  const kt = e.target.closest('#kindTabs .kindtab');
  if (kt) {
    const prev = state.kind;
    const nk = kt.dataset.kind || '';
    if (!isPaneKind(nk)) KIND_LIB_LAST.value = nk;      // 记住素材库停在哪个页签
    state.kind = nk;
    state.type = '';
    state.tag = '';
    state.searchAll = false;                              // 换页签就回到「只搜当前分类」
    renderKindTabs(); renderChips(); renderTags();
    // 影视板块只有动漫一个 iframe：切走时在播就交给独立内核窗（mpv）接着放，实例保留
    if (prev === 'film' && nk !== 'film') {
      window.__FILM_LEAVE = true;
      if (window.__ANIME_DETACH) window.__ANIME_DETACH();
      if (window.__FILM_LEAVE_DOCK) window.__FILM_LEAVE_DOCK();   // 宿主站点变画中画小窗
      // 兜底：如果这次没进面板流程，别让标记一直留着影响下一次收起
      setTimeout(() => { window.__FILM_LEAVE = false; }, 2000);
    }
    if (isPaneKind(nk)) {
      window.scrollTo(0, 0);
      if (window.__PANELUI) window.__PANELUI.enter(nk);
    } else {
      loadItems(true);
    }
    return;
  }
  const chip = e.target.closest('#typeChips .chip');
  if (chip) {
    state.type = chip.dataset.type || '';
    state.tag = '';          // 换副标签，原来选的子标签就作废
    renderChips(); renderTags(); loadItems(true); return;
  }
  const tag = e.target.closest('#tagbar .tagchip');
  if (tag) {
    const v = tag.dataset.tag;
    if (!v) return;      // 「+ 用途」那个没有 data-tag
    // 空子标签也要能选上：选了才能往里传东西，列表空就空着
    state.tag = state.tag === v ? '' : v;
    renderTags(); loadItems(true);
    if (state.tag) {
      const has = ((state.facets || {}).tags || []).some(t => t.name === v);
      if (!has) toast(`「${v}」下还没有条目，在这里点上传就会归进这个子标签`, 4200);
    }
    return;
  }
  const delBtn = e.target.closest('.cardDel');
  if (delBtn) {
    e.stopPropagation();
    cardUnlink(Number(delBtn.dataset.del), delBtn.closest('.card'));
    return;
  }
  const rnBtn = e.target.closest('[data-rn]');
  if (rnBtn) {
    e.stopPropagation();
    const id = Number(rnBtn.dataset.rn);
    const it = state.items.find(x => x.id === id);
    openRename(it || { id, kind: state.kind || 'image', filename: '', path: '' });
    return;
  }
  const dlItem = e.target.closest('[data-dlitem]');
  if (dlItem) {
    e.stopPropagation();
    return openQPick(Number(dlItem.dataset.dlitem), dlItem);
  }
  const qRow = e.target.closest('[data-qdl]');
  if (qRow) {
    e.stopPropagation();
    const id = QPICK.itemId, q = qRow.dataset.qdl;
    closeQPick();
    return startDownload(id, q);
  }
  const plItem = e.target.closest('[data-plitem]');
  if (plItem) {
    e.stopPropagation();
    return openPlPick(Number(plItem.dataset.plitem), plItem);
  }
  const card = e.target.closest('.card');
  if (card) {
    const id = Number(card.dataset.id);
    const it = (state.items || []).find(x => x.id === id);
    // 音乐：点卡片就是播 / 停，不弹详情抽屉；要归档、改备注走右上「⋯」
    if (it && (it.kind || '') === 'audio') return playItem(id, true);
    openDrawer(id);
    return;
  }
});

$('q').addEventListener('input', debounce(() => {
  if (isPaneKind(state.kind)) return;        // 板块页里顶栏搜的是站点/回库，不做实时搜库
  state.q = $('q').value.trim();
  state.searchAll = false;          // 手动改搜索词 = 回到当前分类搜索
  loadItems(true);
}, 300));

/* 板块页顶栏搜索：影视 = 搜当前站点（回车）；AI = 搜素材库（回车回库看结果） */
$('q').addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' || !isPaneKind(state.kind)) return;
  e.preventDefault();
  const kw = ($('q').value || '').trim();
  if (!kw) return;
  if (state.kind === 'film') { const fs0 = window.__FILM_SEARCH; if (fs0) fs0(kw); }
  else jumpToLibSearch(kw);
});

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/* 上一次停在哪个「素材库」页签：AI 板块回车搜库时回到那里，而不是硬跳图片。
   （state.kind 是 image/video/audio/link/skill/doc 之一） */
const KIND_LIB_LAST = { value: 'image' };
function jumpToLibSearch(kw) {
  const k = (!isPaneKind(KIND_LIB_LAST.value) && KIND_LIB_LAST.value) || 'image';
  state.q = kw;
  const tab = document.querySelector('#kindTabs .kindtab[data-kind="' + k + '"]');
  if (tab) { $('q').value = kw; tab.click(); }
  else { state.kind = k; loadItems(true); }
  try { say('在素材库里搜「' + kw + '」', 2600); } catch (e) {}
}

$('sortSel').addEventListener('change', e => {
  state.sort = e.target.value;
  try { localStorage.setItem('lib.sort', state.sort); } catch (x) {}
  loadItems(true);
  if (state.sort === 'manual') toast('手动排序：拖动卡片就能换位置', 3200);
});
$('favOnly').addEventListener('change', e => { state.fav = e.target.checked; loadItems(true); });
$('promptOnly').addEventListener('change', e => { state.promptOnly = e.target.checked; loadItems(true); });

// 顶栏现在只留「资产库 / 搜索 / 上传」三样；扫描、导出、备份、skill 目录导入的入口都去掉了
const onIf = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
onIf('btnUploadOpen', openUpload);
onIf('btnSettings', openStorageSettings);
onIf('storageClose', closeStorageSettings);
onIf('storageBrowse', browseStorage);
onIf('storageSave', saveStorage);

/* 设置里的「界面」开关：影视入口默认关，想用再打开 */
(function bindUiPrefs() {
  const cb = $('showExtras');
  if (!cb) return;
  cb.checked = uiExtrasOn();
  cb.addEventListener('change', () => {
    try { localStorage.setItem('zc.showExtras', cb.checked ? '1' : '0'); } catch (e) {}
    applyExtrasVisibility();
    if (!cb.checked && state.kind === 'film') {
      const img = document.querySelector('#kindTabs .kindtab[data-kind="image"]');
      if (img) img.click();
    }
  });
})();

/* 全局 Esc：关掉当前打开的大弹层（调音抽屉另有自己的监听） */
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  const fm = $('frameModal');
  if (fm && !fm.hidden) { closeFrame(); return; }
  const um = $('uploadModal');
  if (um && !um.hidden) { closeUpload(); return; }
  const sm = $('storageModal');
  if (sm && !sm.hidden) { closeStorageSettings(); return; }
});
onIf('delClose', () => finishDiskDelete(false));
onIf('delCancel', () => finishDiskDelete(false));
onIf('delOk', () => finishDiskDelete(true));
$('empty').addEventListener('click', e => {
  if (e.target.closest('#emptyUpload')) openUpload();
});
$('upClose').addEventListener('click', closeUpload);
$('upDo').addEventListener('click', doUpload);
// 选「移动」才亮红字提醒：默认复制，不再默认删原文件
document.querySelectorAll('input[name="upmode"]').forEach(r => {
  r.addEventListener('change', () => {
    const w = $('upModeWarn');
    if (w) w.hidden = !upModeMove();
  });
});
['upPickBtn', 'upPickBtnV', 'upPickMore'].forEach(id => {
  const b = document.getElementById(id);
  if (b) b.addEventListener('click', pickUploadFiles);
});
['upCoverBtn', 'upCoverMore'].forEach(id => {
  const b = document.getElementById(id);
  if (b) b.addEventListener('click', () => $('upCover').click());
});
$('upCover').addEventListener('change', renderUpCover);

/* 视频弹窗：选文件就出播放器、加参考图、提示词补字数 */
$('upFiles').addEventListener('change', () => {
  NATIVE_UP_FILES = [];
  renderUpFiles();
  if (!$('uploadModal').classList.contains('videomode')) return;
  const fl = $('upFiles').files;
  const vids = [...fl].filter(f => /^video\//.test(f.type || '') || /\.(mp4|mov|mkv|avi|webm|flv|m4v|wmv)$/i.test(f.name));
  loadVidPreview(vids[0] || null);
  if (vids.length > 1) toast(`这次选了 ${vids.length} 个视频，上面预览的是第 1 个；参考图会挂给它`, 4200);
  if (!vids.length && fl.length) toast('选中的不是视频，播放器出不来', 3200);
});
$('upRefAdd').addEventListener('click', () => $('upRefs').click());
$('upRefs').addEventListener('change', () => {
  const fl = $('upRefs').files;
  for (const f of fl) {
    if (f.type && !/^image\//.test(f.type)) continue;
    UP_REFS.files.push(f);
    UP_REFS.urls.push(URL.createObjectURL(f));
    UP_REFS.prompts.push('');
  }
  $('upRefs').value = '';
  renderUpRefs();
});
$('upRefStrip').addEventListener('click', e => {
  const rp = e.target.closest('[data-refprompt]');
  if (rp) { openRefPromptBig(Number(rp.dataset.refprompt)); return; }
  const t = e.target.closest('[data-reftrash]');
  if (!t) return;
  const i = Number(t.dataset.reftrash);
  try { URL.revokeObjectURL(UP_REFS.urls[i]); } catch (er) {}
  UP_REFS.files.splice(i, 1);
  UP_REFS.urls.splice(i, 1);
  UP_REFS.prompts.splice(i, 1);
  renderUpRefs();
});
// 每张参考图自己的提示词：边打边存进 UP_REFS.prompts，删图/重排不会串位
$('upRefStrip').addEventListener('input', e => {
  const ta = e.target.closest('[data-refprompt]');
  if (!ta) return;
  const i = Number(ta.dataset.refprompt);
  if (i >= 0 && i < UP_REFS.prompts.length) UP_REFS.prompts[i] = ta.value;
});
$('upPromptV').addEventListener('input', upWordCount);
// 大提示词框
$('pmText').addEventListener('input', pmCount);
$('pmClose').addEventListener('click', () => closePromptBig(false));
$('pmCancel').addEventListener('click', () => closePromptBig(false));
$('pmOk').addEventListener('click', () => closePromptBig(true));
$('pmModal').addEventListener('click', e => { if (e.target.id === 'pmModal') closePromptBig(false); });
$('pmText').addEventListener('keydown', e => {
  if (e.key === 'Escape') { e.preventDefault(); closePromptBig(false); }
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); closePromptBig(true); }
});
// 「⤢ 大框」按钮：把普通上传面板那个提示词框放大
document.addEventListener('click', e => {
  const b = e.target.closest('[data-pmopen]');
  if (!b) return;
  e.preventDefault();
  const el = $(b.dataset.pmopen);
  if (!el) return;
  openPromptBig('提示词', () => el.value, v => {
    el.value = v;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
});
$('tyClose').addEventListener('click', closeTypeModal);
$('tyDo').addEventListener('click', doAddType);
$('tyName').addEventListener('keydown', e => { if (e.key === 'Enter') doAddType(); });

$('dClose').addEventListener('click', closeDrawer);
$('mask').addEventListener('click', closeDrawer);
$('dPrev').addEventListener('click', () => step(-1));
$('dNext').addEventListener('click', () => step(1));
$('dSave').addEventListener('click', saveCurrent);
$('dFav').addEventListener('click', toggleFav);
$('dUnlink').addEventListener('click', unlinkCurrent);
$('dImg').addEventListener('click', () => {
  const id = $('drawer').dataset.id;
  if (id && !$('dImg').hidden) openLightbox('/img/' + id);
});
$('dRefStrip').addEventListener('click', e => {
  const del = e.target.closest('[data-refdel]');
  if (del) { e.stopPropagation(); delDrawerRef(Number(del.dataset.refdel)); return; }
  const vw = e.target.closest('[data-refview]');
  if (vw) { openRefViewer(Number(vw.dataset.refview)); return; }
  const pe = e.target.closest('[data-refpedit]');
  if (pe) { openRefViewer(Number(pe.dataset.refpedit)); return; }
  if (e.target.closest('#dRefAdd')) { $('dRefInput').click(); return; }
});
// 参考图查看弹窗
$('rvClose').addEventListener('click', closeRefViewer);
$('rvCancel').addEventListener('click', closeRefViewer);
$('rvPrev').addEventListener('click', () => rvStep(-1));
$('rvNext').addEventListener('click', () => rvStep(1));
$('rvCopy').addEventListener('click', rvCopy);
$('rvSave').addEventListener('click', () => rvSave(false));
$('rvText').addEventListener('input', () => {
  $('rvWc').textContent = `${$('rvText').value.length} 字`;
});
$('refViewModal').addEventListener('click', e => { if (e.target.id === 'refViewModal') closeRefViewer(); });
$('dRefInput').addEventListener('change', addDrawerRefs);
$('lightbox').addEventListener('click', closeLightbox);
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const rvm = $('refViewModal');
  if (rvm && !rvm.hidden) return closeRefViewer();
  const dm = $('docModal');
  if (dm && !dm.hidden) return closeDocModal();
  const rm = $('rnModal');
  if (rm && !rm.hidden) return closeRename();
  if (!$('lightbox').hidden) return closeLightbox();
  if ($('plPick') && !$('plPick').hidden) closePlPick();
  if ($('qPick') && !$('qPick').hidden) closeQPick();
  if ($('bulkModal') && !$('bulkModal').hidden) closeBulk();
});
window.addEventListener('resize', () => { closePlPick(); closeQPick(); });
// 页面滚动时选择器跟着卡片走会错位，直接收起；选择器自己内部滚动不算
window.addEventListener('scroll', (e) => {
  const t = e.target;
  if (t && t.closest && (t.closest('#plPick') || t.closest('#qPick'))) return;
  closePlPick(); closeQPick();
}, true);

/* ------------------------------------------------ 在线找歌（多音源自动搜，无需手选平台） */
const SONG = { kw: '', page: 1, total: 0, list: [], qual: {}, errs: [], done: false };

const songPlatLabel = it => (it && (it.via || (it.platform === 'wyy' ? '网易云' : '酷我'))) || '多音源';

/** 拼后端代理地址：stream 只要够拿直链的参数，download 再加歌名歌手用于文件名 */
function songParams(it, m, act) {
  const p = new URLSearchParams({
    platform: it.platform, songid: String(it.songid), format: m.format,
    bitrate: String(m.bitrate), time: String(it.time), sign: it.sign || '',
  });
  if (it.src) p.set('src', it.src);      // lx 来的歌直接走音源，不用先白试站点
  if (it.lxsrc) p.set('lxsrc', it.lxsrc);  // 这条歌出自哪家曲库，换直链必须用同一个源
  if (it.album) p.set('album', it.album);
  p.set('name', it.name || '');          // 音源换链要靠歌名+歌手定位，stream 也得带上
  p.set('artist', it.artist || '');
  if (m.size) p.set('size', m.size);   // 后端靠它识破站点偶发的试听片段
  return `/api/music/${act}?` + p.toString();
}

/* 音质固定三档：无损 / 320K / 128K。
   以前下拉框是照着站点返回的 minfo 原样铺，酷我只给 128、酷狗只给 320/128，
   用户看到的就是「怎么只剩 320K 和 128K」。现在三档固定在场，源站没有的那档
   由后端去音源按档重取，实在取不到再顺次降级。 */
const QUAL_TIERS = [
  { format: 'flac', bitrate: '', label: '无损 FLAC' },
  { format: 'mp3', bitrate: '320', label: '320K' },
  { format: 'mp3', bitrate: '128', label: '128K' },
];

function sameTier(m, t) {
  const f = String((m && m.format) || '').toLowerCase();
  if (t.format === 'flac') return f === 'flac';
  if (f === 'flac') return false;
  const b = String((m && m.bitrate) || '').replace(/[^\d]/g, '');
  return b === t.bitrate;
}

/** 这首歌在某一档上的真实条目；源站没这一档就返回一个占位（后端会去音源重取） */
function tierInfo(it, k) {
  const t = QUAL_TIERS[k] || QUAL_TIERS[2];
  const hit = (it.option || []).find(m => sameTier(m, t));
  return hit || { format: t.format, bitrate: t.bitrate, size: '' };
}

/** 默认落到哪一档：优先「源站标的最好那档」对应的一档，其次第一档有货的，最后 128K */
function defaultTier(it) {
  const best = it.best || (it.option || [])[0] || null;
  if (best) {
    const k = QUAL_TIERS.findIndex(t => sameTier(best, t));
    if (k >= 0) return k;
  }
  const k2 = QUAL_TIERS.findIndex(t => (it.option || []).some(m => sameTier(m, t)));
  return k2 >= 0 ? k2 : 2;
}

function songQualAt(i) {
  const it = SONG.list[i];
  if (!it) return null;
  let k = SONG.qual[i];
  if (k == null) {
    const sel = document.querySelector(`#songList .sQual[data-srow="${i}"]`);
    k = sel ? Number(sel.value) : defaultTier(it);
  }
  return tierInfo(it, Number(k));
}

function renderSongs() {
  const box = $('songResults');
  if (!box) return;
  $('songTitle').textContent = SONG.kw
    ? `「${SONG.kw}」· 多音源 · 共 ${SONG.total} 首 · 已列出 ${SONG.list.length}`
    : '在线找歌';
  $('songMore').hidden = SONG.done || !(SONG.list.length && SONG.list.length < SONG.total);
  if (!$('songMore').hidden) $('songMore').textContent = `加载更多（已列 ${SONG.list.length} / 共 ${SONG.total}）`;
  if (!SONG.list.length) {
    $('songList').innerHTML = '<div class="srEmpty">没有结果，换个关键词或换音源试试</div>';
    return;
  }
  const playing = (P.mode === 'url' && P.qi >= 0) ? P.qi : -1;
  $('songList').innerHTML = SONG.list.map((it, i) => {
    const picked = (SONG.qual[i] != null) ? Number(SONG.qual[i]) : defaultTier(it);
    const options = QUAL_TIERS.map((t, j) => {
      const hit = (it.option || []).find(m => sameTier(m, t));
      const size = hit && hit.size ? ` · ${hit.size}` : '';
      return `<option value="${j}"${j === picked ? ' selected' : ''}>${t.label}${size}</option>`;
    }).join('');
    return `<div class="sRow${i === playing ? ' playing' : ''}" data-row="${i}">
      <div class="sIdx">${i + 1}</div>
      <div class="sMeta">
        <div class="sName" title="${esc(it.name)}">${esc(it.name)}</div>
        <div class="sSub"><span class="sVia">${esc(songPlatLabel(it))}</span>${esc(it.artist || '未知歌手')}${it.album ? ' · ' + esc(it.album) : ''} · ${fmtDur(it.duration)}</div>
      </div>
      <select class="sQual" data-srow="${i}" title="音质">${options}</select>
      <div class="sAct">
        <button class="sBtn play" data-play="${i}">试听</button>
        <button class="sBtn pl" data-plsong="${i}" title="把这首歌收进播放列表（不下载，直接记着，点开就能听）">＋列表</button>
        <button class="sBtn save" data-save="${i}">下载入库</button>
        <button class="sBtn lyric" data-lyc="${i}">歌词</button>
      </div>
    </div>`;
  }).join('');
}

/** 播搜索结果里的第 i 首（走底部播放条，和库内音乐同一套控件） */
function playSongAt(i) {
  const it = SONG.list[i];
  if (!it) return;
  const m = songQualAt(i);
  if (!m) return toast('这首歌没有可用音质');
  P.queue = SONG.list;
  P.qi = i;
  playUrl(songParams(it, m, 'stream'),
    it.name || '在线试听',
    ['在线试听', (m.format || '').toUpperCase(), songPlatLabel(it), fmtDur(it.duration)]
      .filter(Boolean).join(' · '),
    songParams(it, m, 'download'));
  renderSongs();
}

async function songSearch(more) {
  const kw = ($('songInput').value || '').trim();
  if (!kw) { toast('先输入歌名或歌手'); $('songInput').focus(); return; }
  const btn = $('songSearchBtn');
  const page = more ? SONG.page + 1 : 1;
  btn.disabled = true; btn.textContent = '搜索中';
  $('songResults').hidden = false;
  $('songTitle').textContent = `正在多音源搜「${kw}」…`;
  if (!more) { SONG.kw = kw; SONG.list = []; SONG.qual = {}; SONG.done = false; $('songList').innerHTML = ''; }
  // 后端自己会降级，这里再兜一层：18 秒还没回就把按钮救回来，别让用户一直看着转圈
  const ctl = new AbortController();
  const tid = setTimeout(() => ctl.abort(), 18000);
  try {
    // 不带 platform：后端会同时问酷我和网易云，自动合并去重
    const d = await jfetch(`/api/music/search?q=${encodeURIComponent(kw)}&page=${page}`,
      { signal: ctl.signal });
    SONG.page = page;
    SONG.total = d.total || 0;
    SONG.errs = d.errors || [];
    const got = d.items || [];
    // 翻页时把已经列出来的歌剔掉，免得往下拉看到一堆重复
    let fresh = got;
    if (more) {
      const seen = new Set(SONG.list.map((x) => `${x.platform}|${x.songid}`));
      fresh = got.filter((x) => {
        const k = `${x.platform}|${x.songid}`;
        if (seen.has(k)) return false;
        seen.add(k); return true;
      });
    }
    if (more && !fresh.length) { SONG.done = true; toast(got.length ? '这页都是已经列过的歌，再点一次试试' : '没有更多结果了', 3000); }
    SONG.list = more ? SONG.list.concat(fresh) : fresh;
    renderSongs();
  } catch (e) {
    const timedOut = e && e.name === 'AbortError';
    const msg = timedOut ? '搜索超时，请重试或换个关键词' : (e.message || '搜索失败');
    $('songTitle').textContent = '在线找歌';
    if (more && SONG.list.length) {
      toast(msg, 4200);      // 翻页超时别把已列出的歌清掉
    } else {
      $('songList').innerHTML = `<div class="srEmpty">${esc(msg)}</div>`;
    }
  } finally {
    clearTimeout(tid);
    btn.disabled = false; btn.textContent = '搜索';
  }
}

function closeSongResults() {
  const box = $('songResults');
  if (!box) return;
  box.hidden = true;
  SONG.list = [];
  SONG.kw = '';
  SONG.qual = {};
  SONG.done = false;
  $('songList').innerHTML = '';
  // 关搜索结果不停试听：要停只认底部播放条上的 ✕
}

/** 从响应的 Content-Disposition 里抠出文件名（后端用的是 filename*=utf-8''） */
function cdName(resp, fallback) {
  const cd = resp.headers.get('Content-Disposition') || '';
  const star = /filename\*=utf-8''([^;]+)/i.exec(cd);
  if (star) { try { return decodeURIComponent(star[1]); } catch (e) { /* ignore */ } }
  const plain = /filename="?([^";]+)"?/i.exec(cd);
  return plain ? plain[1] : fallback;
}

/** 在页面内把文件拉下来，失败就提示，不把用户甩到错误页 */
async function grabSongFile(i, act) {
  const it = SONG.list[i], m = songQualAt(i);
  if (!it || !m) return;
  const btn = document.querySelector(act === 'lyric'
    ? `#songList .sBtn.lyric[data-lyc="${i}"]`
    : `#songList [data-dl="${i}"]`);
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = act === 'lyric' ? '取歌词…' : '下载中…'; }
  try {
    const r = await fetch(songParams(it, m, act));
    if (!r.ok) {
      let msg = 'HTTP ' + r.status;
      try { const j = await r.json(); msg = j.detail || msg; } catch (e) { /* ignore */ }
      throw new Error(msg);
    }
    const blob = await r.blob();
    const label = (it.name || 'track') + (it.artist ? ' - ' + it.artist : '');
    const fallback = label + (act === 'lyric' ? '.lrc'
      : (m.format === 'flac' ? '.flac' : (m.format === 'mp4' ? '.m4a' : '.mp3')));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = cdName(r, fallback);
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    if (act === 'lyric') toast('歌词已下载：' + a.download, 3600);
  } catch (e) {
    toast((act === 'lyric' ? '歌词拿不到：' : '下载失败：') + (e.message || e), 4600);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = old || (act === 'lyric' ? '歌词' : '下载'); }
  }
}

async function saveSongToLib(i) {
  const it = SONG.list[i];
  if (!it) return;
  const m = songQualAt(i);
  if (!m) return toast('这首歌没有可用音质');
  const btn = document.querySelector(`#songList .sBtn.save[data-save="${i}"]`);
  if (btn) { btn.disabled = true; btn.textContent = '入库中…'; }
  try {
    const r = await jfetch('/api/music/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        platform: it.platform, songid: it.songid, format: m.format,
        bitrate: m.bitrate, time: it.time, sign: it.sign,
        name: it.name, artist: it.artist, album: it.album,
        size: m.size || '', src: it.src || '', lxsrc: it.lxsrc || '',
        type: (state.kind === 'audio' ? (state.type || '') : ''),
      }),
    });
    const sz = r.size >= 1048576 ? (r.size / 1048576).toFixed(2) + ' MB' : Math.round(r.size / 1024) + ' KB';
    const nm = it.name || '这首歌';
    toast(`《${nm}》${sz} 已入库`, 3200);
    if (btn) { btn.disabled = true; btn.textContent = '已入库'; }
    refreshAfterInbound(r.id);
  } catch (e) {
    toast('入库失败：' + (e.message || e), 4800);
    if (btn) { btn.disabled = false; btn.textContent = '下载入库'; }
  }
}

/* ------------------------------------------------ 收文档（贴链接，抓成本地文件入库） */
function openDocModal() {
  $('docUrl').value = '';
  $('docModal').hidden = false;
  setTimeout(() => { try { $('docUrl').focus(); } catch (e) {} }, 60);
}

function closeDocModal() { $('docModal').hidden = true; }

/* ------------------------------------------------ 改名（磁盘文件同步改） */
const RN = { id: 0, kind: 'image', path: '' };

function openRename(target) {
  const it = target || drawerItem;
  if (!it) return;
  RN.id = it.id; RN.kind = it.kind || 'image'; RN.path = it.path || '';
  $('rnName').value = (it.filename || '').replace(/\.[^.]+$/, '');
  const isLink = (it.kind === 'link') || /^https?:/i.test(it.path || '');
  const isSkill = (it.kind === 'skill');
  $('rnHead').textContent = isLink ? '改标题' : (isSkill ? '改 skill 名字' : '改名字');
  $('rnHint').textContent = isLink
    ? '链接条目只改显示标题，网址不会动。'
    : (isSkill
      ? '目录名、SKILL.md 里的 name、卡片显示名三处一起改；SKILL.md 文件名不动（扫描器靠它认条目）。'
      : '会连磁盘上的原文件一起改名，扩展名不动；缩略图、参考图、标签都保留。');
  $('rnPath').textContent = isLink ? (it.path || '') : `当前：${it.path || ''}`;
  $('rnModal').hidden = false;
  const inp = $('rnName');
  inp.focus(); inp.select();
}

function closeRename() { $('rnModal').hidden = true; }

async function doRename() {
  const name = $('rnName').value.trim();
  if (!name) return toast('名字不能空着', 2600);
  try {
    const r = await jfetch(`/api/item/${RN.id}/rename`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    closeRename();
    const it = r.item || {};
    const idx = state.items.findIndex(x => x.id === RN.id);
    if (idx >= 0) state.items[idx] = Object.assign({}, state.items[idx], it);
    const card = document.querySelector(`#grid .card[data-id="${RN.id}"]`);
    if (card && idx >= 0) {
      const holder = document.createElement('div');
      holder.innerHTML = cardHtml(state.items[idx]);
      card.replaceWith(holder.firstElementChild);
      applyDraggable();
    }
    const msg = r.how === 'title' ? '标题改好了'
      : r.how === 'name' ? 'skill 名字已改：SKILL.md 里的 name 和卡片名一起同步了'
      : '改名完成，磁盘文件已同步';
    toast(msg + (r.path && r.how !== 'title' ? `：${r.path}` : ''), 5200);
    if (!$('drawer').hidden && drawerItem && drawerItem.id === RN.id) await openDrawer(RN.id);
  } catch (e) {
    toast('改名失败：' + (e.message || e), 4800);
  }
}

/* ------------------------------------------------ 从链接收文档（收文档面板的第一入口） */
/* 粘贴过来的东西经常不干净：括号包一层、前后带中文说明、同一段粘两遍
   （http://a/(http://a/）。这里只认第一段合法链接，剩下的全丢掉。 */
function pickUrl(s) {
  const m = String(s || '').match(/https?:\/\/[^\s<>"'`（）()\[\]【】《》，。；、]+/i);
  if (!m) return '';
  return m[0].replace(/[.,;:!?]+$/, '');
}

async function doDocFromUrl() {
  const typed = $('docUrl').value.trim();
  const url = pickUrl(typed);
  if (!url) return toast('里面没有找到链接，要 http:// 或 https:// 开头的整段网址', 3600);
  if (url !== typed) { $('docUrl').value = url; toast('已从粘贴内容里取出链接：' + url, 3200); }
  const btn = $('docUrlGo');
  if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
  try {
    const r = await jfetch('/api/doc/from_url', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }),
    });
    closeDocModal();
    toast(`收进来了：${r.name}（${fmtSize(r.bytes)}）· 已存成本地 ${(r.file || '').split('.').pop()}`, 5200);
    if (r.warn) setTimeout(() => toast(r.warn, 8000), 1200);
    if (state.kind !== 'doc') { state.kind = 'doc'; state.type = ''; state.tag = ''; renderKindTabs(); }
    loadFacets();
    loadItems(true);
  } catch (e) {
    toast('抓取失败：' + (e.message || e), 6000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '抓下来入库'; }
  }
}

function bindDocBox() {
  const open = $('btnDocOpen');
  if (!open) return;
  open.addEventListener('click', openDocModal);
  $('docClose').addEventListener('click', closeDocModal);
  $('docCancel').addEventListener('click', closeDocModal);
  $('docModal').addEventListener('click', e => { if (e.target.id === 'docModal') closeDocModal(); });
  // 改名
  const rnBtn = $('dRename');
  if (rnBtn) rnBtn.addEventListener('click', () => openRename());
  $('rnClose').addEventListener('click', closeRename);
  $('rnCancel').addEventListener('click', closeRename);
  $('rnOk').addEventListener('click', doRename);
  $('rnName').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); doRename(); }
    if (e.key === 'Escape') { e.preventDefault(); closeRename(); }
  });
  $('rnModal').addEventListener('click', e => { if (e.target.id === 'rnModal') closeRename(); });
  // 从链接收文档（面板唯一入口）
  $('docUrlGo').addEventListener('click', doDocFromUrl);
  $('docUrl').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); doDocFromUrl(); }
  });
}

/* ------------------------------------------------ 搜索联想（历史 + 站点联想）
   输入时下拉一列候选，点一条就填进搜索框直接搜；最近搜过的词留 12 条可单条删。 */
let SUG_ST = { seq: 0, timer: 0, ctl: null, idx: -1, items: [] };

function tipsHtml(sug) {
  const kw = ($('songInput').value || '').trim();
  let html = '';
  if (kw && sug && sug.length) {
    html += '<div class="stCat"><span>搜索候选</span></div>';
    sug.forEach(s => {
      const kindCn = s.kind === 'album' ? '专辑' : (s.kind === 'artist' ? '歌手' : '');
      const sub = kindCn ? (s.artist ? s.artist + ' · ' + kindCn : kindCn) : (s.artist || '');
      html += '<div class="stRow" data-pick="' + esc(s.text) + '">'
        + '<span class="stIco">🔎</span><span class="stTxt">' + esc(s.name) + '</span>'
        + (sub ? '<span class="stSub">' + esc(sub) + '</span>' : '') + '</div>';
    });
  } else if (kw) {
    html += '<div class="stRow" data-pick="' + esc(kw) + '"><span class="stIco">🔎</span>'
      + '<span class="stTxt">直接搜「' + esc(kw) + '」</span></div>';
  }
  return html;
}

function renderSongTips(sug) {
  const box = $('songTips');
  if (!box) return;
  const html = tipsHtml(sug);
  if (!html.trim()) { box.hidden = true; box.innerHTML = ''; return; }
  box.innerHTML = html;
  box.hidden = false;
  SUG_ST.idx = -1;
}

function hideSongTips() {
  const box = $('songTips');
  if (box) { box.hidden = true; box.innerHTML = ''; }
  SUG_ST.idx = -1;
}

function pickSongTip(text) {
  const t = (text || '').trim();
  if (!t) return;
  $('songInput').value = t;
  hideSongTips();
  songSearch(false);
}

async function suggestSong() {
  const kw = ($('songInput').value || '').trim();
  const seq = ++SUG_ST.seq;
  if (!kw) { renderSongTips([]); return; }
  renderSongTips([]);                  // 先把历史+「直接搜」摆出来，别等接口
  if (SUG_ST.ctl) SUG_ST.ctl.abort();
  SUG_ST.ctl = new AbortController();
  try {
    const r = await jfetch('/api/music/suggest?q=' + encodeURIComponent(kw),
      { signal: SUG_ST.ctl.signal });
    if (seq !== SUG_ST.seq) return;    // 又敲了新字，这轮结果作废
    renderSongTips((r && r.items) || []);
  } catch (e) {
    if (seq === SUG_ST.seq) renderSongTips([]);
  }
}

function bindSongSuggest() {
  const inp = $('songInput');
  const box = $('songTips');
  if (!inp || !box) return;
  inp.addEventListener('focus', () => renderSongTips([]));
  inp.addEventListener('input', () => {
    clearTimeout(SUG_ST.timer);
    const kw = (inp.value || '').trim();
    if (!kw) { renderSongTips([]); return; }
    renderSongTips([]);
    SUG_ST.timer = setTimeout(suggestSong, 220);
  });
  inp.addEventListener('keydown', e => {
    if (e.key === 'Escape') { hideSongTips(); inp.blur(); return; }
    if (box.hidden) return;
    const rows = Array.from(box.querySelectorAll('.stRow'));
    if (!rows.length) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      SUG_ST.idx = e.key === 'ArrowDown'
        ? (SUG_ST.idx + 1) % rows.length
        : (SUG_ST.idx <= 0 ? rows.length - 1 : SUG_ST.idx - 1);
      rows.forEach((r, i) => r.classList.toggle('on', i === SUG_ST.idx));
      rows[SUG_ST.idx].scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'Enter' && SUG_ST.idx >= 0) {
      e.preventDefault();
      pickSongTip(rows[SUG_ST.idx].dataset.pick);
    }
  });
  box.addEventListener('mousedown', e => {
    // 用 mousedown：input 的 blur 会先触发、把下拉关掉
    const row = e.target.closest('[data-pick]');
    if (row) { e.preventDefault(); pickSongTip(row.dataset.pick); }
  });
  document.addEventListener('mousedown', e => {
    if (e.target === inp || box.contains(e.target)) return;
    hideSongTips();
  });
}

/* 调音抽屉：v1.9 调音台整块装进来，音频图直接挂到播放条那块 <audio> 上。
   抽屉收起后 iframe 不销毁 —— 调过的 EQ / 压缩继续作用在整首歌上，
   想还原就把调音台里那个开关关掉（原始音源直通）。 */
function tuneOpen() {
  const dr = $('tuneDrawer'), fr = $('tuneFrame'), btn = $('tuneBtn');
  if (!dr || !fr) return;
  if (fr.getAttribute('src') === 'about:blank') fr.src = '/static/tuner.html?v=202612101745';
  dr.classList.add('on');
  if (btn) btn.classList.add('on');
}

function tuneClose() {
  const dr = $('tuneDrawer'), btn = $('tuneBtn');
  if (dr) dr.classList.remove('on');
  if (btn) btn.classList.remove('on');
}

function bindTuneDrawer() {
  const btn = $('tuneBtn'), dr = $('tuneDrawer');
  if (!btn || !dr) return;
  btn.addEventListener('click', e => {
    e.stopPropagation();
    if (dr.classList.contains('on')) tuneClose(); else tuneOpen();
  });
  // 抽屉右上角的 ✕：以前只能靠切页签或点抽屉外面才收得起来
  const cl = $('tuneClose');
  if (cl) cl.addEventListener('click', e => { e.stopPropagation(); tuneClose(); });
  // 展开状态下，点抽屉外面的任何地方（主界面卡片、播放条、空白）都收起抽屉
  document.addEventListener('mousedown', e => {
    if (!dr.classList.contains('on')) return;
    if (dr.contains(e.target)) return;
    tuneClose();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && dr.classList.contains('on')) tuneClose();
  });
}

function bindSongBar() {
  const btn = $('songSearchBtn');
  if (!btn) return;
  btn.addEventListener('click', () => songSearch(false));
  $('songInput').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); songSearch(false); }
    if (e.key === 'Escape') $('songInput').blur();
  });
  $('songMore').addEventListener('click', () => songSearch(true));
  $('songClose').addEventListener('click', closeSongResults);
  bindSongSuggest();

  // 正在试听的那首换音质，直接重播
  $('songList').addEventListener('change', e => {
    const sel = e.target.closest('.sQual');
    if (!sel) return;
    const i = Number(sel.dataset.srow);
    SONG.qual[i] = Number(sel.value);
    if (P.mode === 'url' && P.qi === i) playSongAt(i);
  });

  $('songList').addEventListener('click', e => {
    const p = e.target.closest('[data-play]');
    if (p) return playSongAt(Number(p.dataset.play));
    const pl = e.target.closest('[data-plsong]');
    if (pl) return openPlPickSong(Number(pl.dataset.plsong), pl);
    const l = e.target.closest('[data-lyc]');
    if (l) return grabSongFile(Number(l.dataset.lyc), 'lyric');   // 存成「歌名 - 歌手.lrc」
    const s = e.target.closest('[data-save]');
    if (s) return saveSongToLib(Number(s.dataset.save));
  });
}

/* ------------------------------------------------ 视频链接提取（yt-dlp，视频页签专用） */
const VID = { info: null, job: '', timer: null, poll: 0, doneUrl: '', active: false, pctText: '', lastUrl: '' };

async function vidProbe() {
  const raw = ($('vidInput').value || '').trim();
  if (!raw) return toast('先把视频链接粘进来');
  // 抖音/快手分享出来是一整段文案（标题+表情+链接），只取里面那条 http(s) 链接去解析
  const hit = raw.match(/https?:\/\/[^\s"'<>，。；、）)】]+/);
  const url = hit ? hit[0] : '';
  if (!url) return toast('这段文字里没找到 http(s) 链接');
  const btn = $('vidProbeBtn');
  btn.disabled = true; btn.textContent = '解析中';
  VID.info = null;
  $('vidResults').hidden = false;
  $('vidList').innerHTML = '<div class="vidEmpty">解析中…</div>';
  try {
    const r = await jfetch('/api/video/probe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }),
    });
    VID.info = r;
    renderVid();
    vidGrab(true);          // 解析成功就按选中的档位（默认 1080P）直接入库
  } catch (e) {
    const msg = (e && e.message) || String(e);
    $('vidList').innerHTML = `<div class="vidEmpty">${esc(msg)}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = '解析';
  }
}

function renderVid() {
  const r = VID.info;
  if (!r) return;
  const via = [];
  if (r.impersonate && r.impersonate !== 'off') via.push('指纹 ' + r.impersonate);
  if (r.proxy) via.push('代理 ' + r.proxy);
  if (!via.length) via.push('直连');
  const hs = (r.heights || []).slice();
  // 默认 1080P：挑列表里 ≤1080 的最高那档；整表都比 1080 高才退到最低档。
  // 4K 要用户自己在下拉里选，不再一上来就拉几百 MB。
  const defH = hs.length ? (hs.find(x => x <= 1080) || hs[hs.length - 1]) : 0;
  const opts = (hs.length
    ? hs.map(h => `<option value="${h}"${h === defH ? ' selected' : ''}>${h}P${h === 1080 ? '（默认）' : ''}</option>`).join('')
    : '<option value="0">原始画质</option>') + '<option value="0">最高（不封顶）</option>';
  const thumb = r.thumbnail
    ? `style="background-image:url('/api/video/cover?url=${encodeURIComponent(r.thumbnail)}')"`
    : '';
  const head = `${r.extractor}${r.heights.length ? ' · 共 ' + r.heights.length + ' 档清晰度' : ''}`;
  $('vidList').innerHTML = `
    <div class="sRow vidRow">
      <div class="vidThumb" ${thumb}></div>
      <div class="sMeta">
        <div class="sName">${esc(r.title || '(没标题)')}</div>
        <div class="sSub">${esc(r.extractor)}${r.uploader ? ' · ' + esc(r.uploader) : ''} · ${fmtDur(r.duration)}${r.live ? ' · 直播' : ''}${hs.length ? ' · 最高 ' + hs[0] + 'P' : ''}${via.length ? ' · ' + esc(via.join(' + ')) : ''}</div>
      </div>
      <div class="sQual"><select class="sQual sel" id="vidQual">${opts}</select></div>
      <div class="sAct"><button class="sBtn save" id="vidSave">下载入库</button></div>
    </div>
    <div class="vidNote">${esc(head)} · ${esc(r.source_page || r.webpage_url)}</div>`;
}

async function vidGrab(auto) {
  if (!VID.info) return;
  // 解析完自动入库那一次，同一条链接不重复下
  if (auto && VID.doneUrl === VID.info.webpage_url) return;
  VID.lastUrl = VID.info.webpage_url;
  const btn = $('vidSave');
  const h = Number(($('vidQual') || {}).value || 0);
  btn.disabled = true; btn.textContent = '排队中…';
  VID.poll = 0;
  try {
    const r = await jfetch('/api/video/grab', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: VID.info.webpage_url, height: h }),
    });
    VID.job = r.job_id;
    VID.active = true;
    VID.pctText = '排队中…';
    vidCancelSync();
    pollVid();
  } catch (e) {
    toast('提取失败：' + (e.message || e), 5200);
    btn.disabled = false; btn.textContent = '下载入库';
  }
}

// 「取消」只在有下载任务时出现
function vidCancelSync() {
  const c = $('vidCancel');
  if (c) c.hidden = !VID.active;
}

// 停掉前端轮询。后端没有取消接口，正在跑的下载会继续，只是不再等它
function vidCancelPoll() {
  if (!VID.active) return;
  clearTimeout(VID.timer);
  VID.timer = null;
  VID.active = false;
  VID.poll = 0;
  VID.pctText = '';
  const btn = $('vidSave');
  if (btn && !(VID.doneUrl && VID.lastUrl && VID.doneUrl === VID.lastUrl)) {
    btn.disabled = false; btn.textContent = '下载入库';
  }
  vidCancelSync();
  toast('已停止等待。后端下载无法中断，会继续在后台完成', 5200);
}

function pollVid() {
  clearTimeout(VID.timer);
  const btn = $('vidSave');
  VID.timer = setTimeout(async () => {
    if (!VID.active) return;            // 已经点了取消 / 已结束，别再续轮询
    try {
      const s = await jfetch(`/api/video/grab/${VID.job}`);
      if (!VID.active) return;          // 请求在飞的时候被取消
      if (s.status === 'ok') {
        VID.active = false; VID.pctText = '';
        VID.doneUrl = VID.lastUrl || (VID.info ? VID.info.webpage_url : '');
        toast(`已入库：${s.title || ''}（${fmtSize(s.size)}，${(s.height || 0) ? s.height + 'P' : '原画质'}）· 在视频页签里往下翻就能看到`, 5600);
        if (btn) { btn.textContent = '已入库'; }
        vidCancelSync();
        refreshAfterInbound(s.id);
        return;
      }
      if (s.status === 'err') {
        VID.active = false; VID.pctText = '';
        toast('提取失败：' + (s.err || '未知错误'), 6000);
        if (btn) { btn.disabled = false; btn.textContent = '下载入库'; }
        vidCancelSync();
        return;
      }
      const pct = s.pct ? s.pct.toFixed(0) + '%' : (s.got ? '已下 ' + fmtSize(s.got) : '取链中');
      VID.pctText = `${pct}${s.speed ? ' · ' + s.speed : ''}`;
      if (btn) btn.textContent = VID.pctText;
      if (VID.poll++ < 1000) {
        pollVid();                       // 1000 次 × 1 秒，最多等约 15 分钟
      } else {
        VID.active = false; VID.pctText = '';
        toast('解析超时（约 15 分钟）：可以重试，或换一条链接', 7000);
        if (btn) { btn.disabled = false; btn.textContent = '下载入库'; }
        vidCancelSync();
      }
    } catch (e) {
      VID.active = false; VID.pctText = '';
      if (btn) { btn.disabled = false; btn.textContent = '下载入库'; }
      vidCancelSync();
      toast('查询下载进度失败：' + (e.message || e), 5200);
    }
  }, 1000);
}

// 切回「视频」页签时把上次的解析卡片和下载进度接回来（后台任务一直都在跑）
function vidRestore() {
  if (!VID.info) return;
  const box = $('vidResults'), list = $('vidList');
  if (box) box.hidden = false;
  // 只有面板被重建过才重画，避免把正在刷新的按钮覆盖掉
  if (list && !list.querySelector('.vidRow')) renderVid();
  const btn = $('vidSave');
  const url = VID.info.webpage_url || '';
  if (btn) {
    if (VID.doneUrl && VID.doneUrl === url) {
      btn.disabled = true; btn.textContent = '已入库';
    } else if (VID.active) {
      btn.disabled = true;
      btn.textContent = VID.pctText || '下载中…';
    }
  }
  vidCancelSync();
}

function closeVidResults() {
  // 只清 UI：面板关掉，解析信息、下载进度和后台轮询都留着，下完照样提示、照样刷新列表
  const box = $('vidResults');
  if (box) box.hidden = true;
  const list = $('vidList');
  if (list) list.innerHTML = '';
}

function vidParseOpen() { vidProbe(); }

function bindVidBar() {
  const btn = $('vidProbeBtn'), inp = $('vidInput');
  if (btn) btn.addEventListener('click', vidParseOpen);
  if (inp) {
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); vidParseOpen(); }
      if (e.key === 'Escape') inp.blur();
    });
  }
  const cl = $('vidClose');
  if (cl) cl.addEventListener('click', closeVidResults);
  const cx = $('vidCancel');
  if (cx) cx.addEventListener('click', vidCancelPoll);
  const vl = $('vidList');
  if (vl) vl.addEventListener('click', e => {
    if (e.target.closest('#vidSave')) vidGrab();
  });
}

/* ------------------------------------------------ 自定义播放列表 */
function fillPlSelect(sel, cur) {
  if (!sel) return;
  if (!PL.all.length) {
    sel.innerHTML = '<option value="0">还没有列表</option>';
    return;
  }
  sel.innerHTML = PL.all.map(p =>
    `<option value="${p.id}">${esc(p.name)}（${p.count}）</option>`).join('');
  if (cur && PL.all.some(p => p.id === cur)) sel.value = String(cur);
}

function renderPlChips() {
  const box = $('plChips');
  if (!box) return;
  box.innerHTML = PL.all.length
    ? PL.all.map(p =>
        `<button class="plChip${p.id === PL.sel ? ' on' : ''}" data-pl="${p.id}">${esc(p.name)} <span class="n">${p.count}</span></button>`).join('')
    : '<div class="plEmpty">还没有列表，点右上「＋ 新建列表」</div>';
}

function renderPlList() {
  const box = $('plList');
  if (!box) return;
  const online = PL.online || [];
  const total = PL.items.length + online.length;
  $('plCount').textContent = total ? `共 ${total} 首` : '';
  if (!total) {
    box.innerHTML = `<div class="plEmpty">这个列表还是空的<br>
      点音乐卡片、播放条或搜索结果上的 ＋，选一个列表就把这首收进来</div>`;
    return;
  }
  const playing = P.mode === 'item' ? String(P.id) : '';
  const onRows = online.map((it, i) => `
    <div class="plRow online" data-pkey="${esc(it._key || '')}">
      <div class="plIdx">${PL.items.length + i + 1}</div>
      <div class="plCover">☁</div>
      <div>
        <div class="plSong" title="${esc(it.name || '')}">${esc(it.name || '')}</div>
        <div class="plInfo">${esc([it.artist, songPlatLabel(it), fmtDur(it.duration)].filter(Boolean).join(' · '))} · 在线</div>
      </div>
      <div class="plActs">
        <button class="pplay" data-plsongplay="${i}">播放</button>
        <button data-plsongrm="${esc(it._key || '')}">移除</button>
      </div>
    </div>`).join('');
  box.innerHTML = PL.items.map((it, i) => {
    const ap = audioParts(it);
    return `
    <div class="plRow${String(it.id) === playing ? ' playing' : ''}" data-id="${it.id}" draggable="true">
      <div class="plIdx">${i + 1}</div>
      <div class="plCover">${it.uuid ? `<img src="/thumb/${it.id}" alt="">` : '♪'}</div>
      <div>
        <div class="plSong" title="${esc(it.filename)}">${esc(ap.name)}</div>
        <div class="plInfo">${esc([ap.artist, fmtDur(it.duration), fmtSize(it.size)].filter(Boolean).join(' · ') || '本地音乐')}</div>
      </div>
      <div class="plActs">
        <button class="pplay" data-plplay="${it.id}">播放</button>
        <button data-plrm="${it.id}">移除</button>
      </div>
    </div>`;
  }).join('') + onRows;
}

/** 把搜索结果里的一首在线歌收进列表：只记歌名/歌手/源/音质，不下载、不占盘，点开照样能听 */
async function plAddOnline(it, pid) {
  if (!PL.all.length) await loadPlaylists();
  pid = Number(pid) || PL.sel || (PL.all[0] && PL.all[0].id) || 0;
  if (!pid) {
    toast('还没有播放列表，先点「播放列表」建一个');
    return;
  }
  const key = `${it.platform || ''}|${it.songid || ''}|${it.src || ''}`;
  const payload = {
    platform: it.platform || '', via: it.via || '', src: it.src || '',
    lxsrc: it.lxsrc || '', songid: it.songid || '', name: it.name || '',
    artist: it.artist || '', album: it.album || '',
    duration: it.duration || 0, option: it.option || [], best: it.best || {},
    time: it.time || 0, sign: it.sign || '', link: it.link || '',
  };
  try {
    const r = await jfetch(`/api/playlists/${pid}/online`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key, payload }),
    });
    const nm = (PL.all.find(p => p.id === pid) || {}).name || '列表';
    toast(r.already ? `已经在「${nm}」里了` : `已加进「${nm}」`, 3200);
    await loadPlaylists();
    if (PL.sel === pid) await loadPlItems(pid);
    else renderPlChips();
  } catch (e) {
    toast('加进列表失败：' + (e.message || e), 4400);
  }
}

async function loadPlaylists() {
  try {
    const d = await jfetch('/api/playlists');
    PL.all = d.items || [];
  } catch (e) {
    toast('读播放列表失败：' + (e.message || e), 4200);
    return;
  }
  if (!PL.all.length) {          // 第一次用：自动建一个默认列表，避免空面板没法收歌
    try {
      const r = await jfetch('/api/playlists', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: '我的最爱' }),
      });
      PL.all = (await jfetch('/api/playlists')).items || [];
      PL.sel = r.id;
    } catch (e) { /* 建不了就空着 */ }
  }
  if (!PL.sel || !PL.all.some(p => p.id === PL.sel)) {
    PL.sel = PL.all.length ? PL.all[0].id : 0;
  }
  renderPlChips();
}

async function loadPlItems(pid) {
  PL.sel = Number(pid) || 0;
  PL.items = [];
  PL.online = [];
  if (PL.sel) {
    try {
      const d = await jfetch('/api/playlists/' + PL.sel);
      PL.items = d.items || [];
      PL.online = d.online || [];
      $('plName').textContent = d.name || '—';
    } catch (e) {
      toast('读列表内容失败：' + (e.message || e), 4200);
    }
  } else {
    $('plName').textContent = '—';
  }
  renderPlChips();
  renderPlList();
  const s = $('dPlSel');
  if (s) fillPlSelect(s, PL.sel);
}

async function openPlPanel() {
  $('plPanel').hidden = false;
  await loadPlaylists();
  await loadPlItems(PL.sel);
}

/** 把库里的一首收进某个列表（pid 为空则用当前选中的） */
async function plAdd(itemId, pid) {
  if (!PL.all.length) await loadPlaylists();
  pid = Number(pid) || PL.sel || (PL.all[0] && PL.all[0].id) || 0;
  if (!pid) {
    toast('还没有播放列表，先点「播放列表」建一个');
    return;
  }
  try {
    const r = await jfetch(`/api/playlists/${pid}/items`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_id: Number(itemId) }),
    });
    const nm = (PL.all.find(p => p.id === pid) || {}).name || '列表';
    toast(r.already ? `已经在「${nm}」里了` : `已收进「${nm}」`, 3200);
    await loadPlaylists();
    if (PL.sel === pid) await loadPlItems(pid);
    else renderPlChips();
    updatePlayerUI();
  } catch (e) {
    toast('收进列表失败：' + (e.message || e), 4400);
  }
}

/** 点 ＋ 弹出「加到哪个列表」选择器 —— 不再默认塞进当前选中的列表 */
const PLPICK = { itemId: 0, song: null };

/** 搜索结果行上的「＋列表」：先记下这条结果，选完列表原样存进去（不下载、不占盘） */
function openPlPickSong(i, anchor) {
  const it = SONG.list[i];
  if (!it) return;
  PLPICK.song = it;
  return openPlPick(0, anchor);
}

async function openPlPick(itemId, anchor) {
  PLPICK.itemId = Number(itemId) || 0;
  if (PLPICK.itemId) PLPICK.song = null;      // 库内条目模式，别把上一条在线歌带进来
  if (!PLPICK.itemId && !PLPICK.song) return;
  await loadPlaylists();
  renderPlPick();
  const box = $('plPick');
  box.hidden = false;
  if (anchor && anchor.getBoundingClientRect) {
    const r = anchor.getBoundingClientRect();
    const w = box.offsetWidth || 230, h = box.offsetHeight || 180;
    let left = r.right - w;
    if (left < 10) left = Math.min(r.left, window.innerWidth - w - 10);   // 卡片靠左时贴按钮左侧
    let top = r.bottom + 6;
    if (top + h > window.innerHeight - 10) top = Math.max(10, r.top - h - 6);
    box.style.left = Math.max(10, Math.min(left, window.innerWidth - w - 10)) + 'px';
    box.style.top = Math.max(10, top) + 'px';
  }
  // 高亮当前选中列表，方便看出「默认」是哪个
  const on = box.querySelector('.pkRow.on');
  if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest' });
}

function renderPlPick() {
  const box = $('plPickList');
  if (!box) return;
  box.innerHTML = PL.all.length
    ? PL.all.map(p => `<button type="button" class="pkRow${p.id === PL.sel ? ' on' : ''}" data-pkadd="${p.id}">
        <span class="pkName">${esc(p.name)}</span><span class="pkCount">${p.count} 首</span>
      </button>`).join('')
    : '<div class="pkEmpty">还没有列表，点下面新建一个</div>';
}

function closePlPick() {
  const b = $('plPick');
  if (b) b.hidden = true;
}

/** 选择器里的「新建列表」：建完直接把这首歌加进去 */
async function plPickNewList() {
  const name = (prompt('新列表叫什么名字？（比如：我的最爱 / DJ / 轻音乐）', '') || '').trim();
  if (!name) return;
  try {
    const r = await jfetch('/api/playlists', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    await loadPlaylists();
    closePlPick();
    if (PLPICK.song) await plAddOnline(PLPICK.song, r.id);
    else if (PLPICK.itemId) await plAdd(PLPICK.itemId, r.id);
    else toast('已新建列表「' + r.name + '」');
  } catch (e) {
    toast('新建失败：' + (e.message || e), 4200);
  }
}

/* 点 ⭳ 弹出「下载哪个音质」—— 原文件直给，其它音质从在线音源重取一份 */
const QPICK = { itemId: 0, item: null };

function openQPick(itemId, anchor) {
  const it = (state.items || []).find(x => x.id === Number(itemId));
  if (!it) return;
  QPICK.itemId = it.id;
  QPICK.item = it;
  renderQPick(it);
  const box = $('qPick');
  box.hidden = false;
  if (anchor && anchor.getBoundingClientRect) {
    const r = anchor.getBoundingClientRect();
    const w = box.offsetWidth || 240, h = box.offsetHeight || 200;
    let left = r.right - w;
    if (left < 10) left = Math.min(r.left, window.innerWidth - w - 10);
    let top = r.bottom + 6;
    if (top + h > window.innerHeight - 10) top = Math.max(10, r.top - h - 6);
    box.style.left = Math.max(10, Math.min(left, window.innerWidth - w - 10)) + 'px';
    box.style.top = Math.max(10, top) + 'px';
  }
}

function renderQPick(it) {
  const box = $('qPickList');
  if (!box) return;
  const ext = ((it.filename || '').split('.').pop() || '').toUpperCase();
  const size = fmtSize(it.size);
  const rows = [
    ['orig', '原文件', [ext, size].filter(Boolean).join(' · ') || '库里这份'],
    ['flac', '无损 FLAC', '音源能给的最高规格'],
    ['320k', '高码率（请求 320K）', '体积偏大'],
    ['128k', '低码率（请求 128K）', '体积小'],
  ];
  box.innerHTML = rows.map(([q, t, s]) =>
    `<button type="button" class="pkRow" data-qdl="${q}">
       <span class="pkName">${t}</span><span class="pkCount">${esc(s)}</span>
     </button>`).join('');
}

function closeQPick() {
  const b = $('qPick');
  if (b) b.hidden = true;
}

/** 真正开始下载：attachment 响应会直接存盘；失败时后端给一张说明页，另开标签显示，不弄丢库页面 */
function startDownload(itemId, q) {
  const url = q && q !== 'orig'
    ? `/api/music/redl/${itemId}?q=${encodeURIComponent(q)}`
    : `/download/${itemId}`;
  const it = QPICK.item || (state.items || []).find(x => x.id === Number(itemId));
  if (q && q !== 'orig') {
    const qname = { flac: '无损 FLAC', '320k': '高码率 320K', '128k': '低码率 128K' }[q] || q;
    toast(`正在从在线音源取 ${qname}，取到就开始下载；音源不一定按码率给，文件名里标的是实际格式和码率`, 4600);
  }
  const a = document.createElement('a');
  a.href = url;
  a.target = '_blank';
  a.rel = 'noopener';
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => a.remove(), 800);
  if (it) QPICK.item = null;
}

async function plRemove(itemId) {
  if (!PL.sel) return;
  try {
    await jfetch(`/api/playlists/${PL.sel}/items/${itemId}`, { method: 'DELETE' });
    PL.items = PL.items.filter(x => x.id !== Number(itemId));
    if (P.list) P.list = PL.items.slice();
    const p = PL.all.find(x => x.id === PL.sel);
    if (p) p.count = PL.items.length + (PL.online || []).length;
    renderPlChips();
    renderPlList();
    toast('已从列表移除（库里文件还在）', 3200);
  } catch (e) {
    toast('移除失败：' + (e.message || e), 4200);
  }
}

/** 从列表里拿掉一首「在线歌」（只删记录，不涉及任何文件） */
async function plRemoveOnline(key) {
  if (!PL.sel) return;
  try {
    await jfetch(`/api/playlists/${PL.sel}/online/${encodeURIComponent(key)}`, { method: 'DELETE' });
    PL.online = (PL.online || []).filter(x => x._key !== key);
    const p = PL.all.find(x => x.id === PL.sel);
    if (p) p.count = PL.items.length + PL.online.length;
    renderPlChips();
    renderPlList();
    toast('已从列表移除', 2600);
  } catch (e) {
    toast('移除失败：' + (e.message || e), 4200);
  }
}

/** 播列表里的某首「在线歌」（走搜索结果同一套代理流，不用先入库） */
function playPlOnline(i) {
  const it = (PL.online || [])[i];
  if (!it) return;
  const m = it.best || (it.option || [])[0] || {};
  if (!m) return toast('这首歌没有可用音质');
  P.queue = [];
  P.qi = -1;
  playUrl(songParams(it, m, 'stream'),
    it.name || '在线试听',
    ['在线试听', (m.format || '').toUpperCase(), songPlatLabel(it), fmtDur(it.duration)]
      .filter(Boolean).join(' · '),
    songParams(it, m, 'download'));
}

/** 从这个列表第 fromIndex 首开始，列表循环听 */
function playPlaylist(fromIndex) {
  if (!PL.items.length) return toast('这个列表还是空的');
  const i = Math.min(Math.max(0, Number(fromIndex) || 0), PL.items.length - 1);
  P.list = PL.items.slice();
  P.loop = 0;                 // 列表循环
  P.id = null;                // 清掉，避免 playItem 当成「同一首 = 暂停」
  playItem(PL.items[i].id, true, true);
  updatePlayerUI();
}

function bindPlPanel() {
  const btn = $('btnPlaylist');
  if (!btn) return;
  btn.addEventListener('click', () => openPlPanel());
  $('plClose').addEventListener('click', () => { $('plPanel').hidden = true; });
  // 点面板以外的任何地方都收起播放列表（点「播放列表」按钮本身不算，否则刚打开就被收起）
  document.addEventListener('click', e => {
    const p = $('plPanel');
    if (!p || p.hidden) return;
    if (p.contains(e.target) || btn.contains(e.target)) return;
    p.hidden = true;
  });

  $('plChips').addEventListener('click', e => {
    const c = e.target.closest('[data-pl]');
    if (c) loadPlItems(Number(c.dataset.pl));
  });

  $('plPlayAll').addEventListener('click', () => playPlaylist(0));

  $('plNew').addEventListener('click', async () => {
    const name = (prompt('新列表叫什么名字？', '新歌单') || '').trim();
    if (!name) return;
    try {
      const r = await jfetch('/api/playlists', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      await loadPlaylists();
      await loadPlItems(r.id);
      toast('已新建列表「' + r.name + '」');
    } catch (e) {
      toast('新建失败：' + (e.message || e), 4200);
    }
  });

  $('plRename').addEventListener('click', async () => {
    if (!PL.sel) return toast('先选一个列表');
    const cur = (PL.all.find(p => p.id === PL.sel) || {}).name || '';
    const name = (prompt('改成什么名字？', cur) || '').trim();
    if (!name || name === cur) return;
    try {
      await jfetch('/api/playlists/' + PL.sel, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      await loadPlaylists();
      await loadPlItems(PL.sel);
      toast('已改名为「' + name + '」');
    } catch (e) {
      toast('改名失败：' + (e.message || e), 4200);
    }
  });

  $('plDel').addEventListener('click', async () => {
    if (!PL.sel) return toast('先选一个列表');
    const cur = (PL.all.find(p => p.id === PL.sel) || {}).name || '';
    if (!confirm(`删掉列表「${cur}」？\n只解散这个列表，库里的歌和文件都不动。`)) return;
    try {
      await jfetch('/api/playlists/' + PL.sel, { method: 'DELETE' });
      PL.sel = 0; PL.items = []; PL.all = [];
      await loadPlaylists();
      await loadPlItems(PL.sel);
      toast('列表已删除');
    } catch (e) {
      toast('删除失败：' + (e.message || e), 4200);
    }
  });

  $('plList').addEventListener('click', e => {
    const p = e.target.closest('[data-plplay]');
    if (p) {
      const id = Number(p.dataset.plplay);
      const idx = PL.items.findIndex(x => x.id === id);
      return playPlaylist(Math.max(0, idx));
    }
    const sp = e.target.closest('[data-plsongplay]');
    if (sp) return playPlOnline(Number(sp.dataset.plsongplay));
    const sr = e.target.closest('[data-plsongrm]');
    if (sr) return plRemoveOnline(sr.dataset.plsongrm);
    const r = e.target.closest('[data-plrm]');
    if (r) return plRemove(Number(r.dataset.plrm));
  });

  // 拖动排序：拖到谁前面，就插到谁前面（只改这一首的顺序）
  let dragId = null;
  $('plList').addEventListener('dragstart', e => {
    const row = e.target.closest('.plRow');
    if (!row) return;
    dragId = Number(row.dataset.id);
    row.classList.add('dragging');
    try {
      e.dataTransfer.setData('text/plain', String(dragId));
      e.dataTransfer.effectAllowed = 'move';
    } catch (x) {}
  });
  $('plList').addEventListener('dragend', e => {
    const row = e.target.closest('.plRow');
    if (row) row.classList.remove('dragging');
    dragId = null;
  });
  $('plList').addEventListener('dragover', e => {
    if (dragId) { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }
  });
  $('plList').addEventListener('drop', async e => {
    e.preventDefault();
    const to = e.target.closest('.plRow');
    if (!to || !dragId) return;
    const toIdx = PL.items.findIndex(x => x.id === Number(to.dataset.id));
    if (toIdx < 0 || PL.items[toIdx].id === dragId) return;
    const prev = toIdx > 0 ? PL.items[toIdx - 1] : null;
    const next = PL.items[toIdx];
    if (prev && prev.id === dragId) return;      // 拖到原来位置的下一行 = 没动
    try {
      await jfetch(`/api/playlists/${PL.sel}/items/${dragId}/order`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prev_id: prev ? prev.id : null, next_id: next.id }),
      });
      await loadPlItems(PL.sel);
    } catch (err) {
      toast('调整顺序失败：' + (err.message || err), 4200);
    }
  });
}

/* ------------------------------------------------ 拖动排序（仅手动模式） */
let dragCard = null;
let suppressClick = false;

$('grid').addEventListener('dragstart', e => {
  const c = e.target.closest('.card');
  if (!c || state.sort !== 'manual') { e.preventDefault(); return; }
  dragCard = c;
  suppressClick = true;
  c.classList.add('dragging');
  try {
    e.dataTransfer.setData('text/plain', c.dataset.id);
    e.dataTransfer.effectAllowed = 'move';
  } catch (x) {}
});

$('grid').addEventListener('dragend', () => {
  if (dragCard) dragCard.classList.remove('dragging');
  document.querySelectorAll('#grid .card.dropTarget')
    .forEach(c => c.classList.remove('dropTarget'));
  dragCard = null;
  setTimeout(() => { suppressClick = false; }, 160);
});

$('grid').addEventListener('dragover', e => {
  if (!dragCard) return;
  e.preventDefault();
  const t = e.target.closest('.card');
  document.querySelectorAll('#grid .card.dropTarget')
    .forEach(c => { if (c !== t) c.classList.remove('dropTarget'); });
  if (t && t !== dragCard) t.classList.add('dropTarget');
});

$('grid').addEventListener('drop', async e => {
  if (!dragCard) return;
  e.preventDefault();
  const t = e.target.closest('.card');
  if (!t || t === dragCard) return;
  const rect = t.getBoundingClientRect();
  const after = e.clientX > rect.left + rect.width / 2;
  if (after) t.after(dragCard); else t.before(dragCard);
  const id = Number(dragCard.dataset.id);
  const prev = dragCard.previousElementSibling;
  const next = dragCard.nextElementSibling;
  const i = state.items.findIndex(x => x.id === id);
  if (i >= 0) {
    const [it] = state.items.splice(i, 1);
    const ni = next ? state.items.findIndex(x => x.id === Number(next.dataset.id)) : -1;
    if (ni >= 0) state.items.splice(ni, 0, it); else state.items.push(it);
  }
  try {
    // 只传 prev/next 没法在「两条都是 0」时算出新位置，所以直接把这批卡片的完整顺序交上去
    const ids = [...$('grid').querySelectorAll('.card')].map(c => Number(c.dataset.id));
    await jfetch('/api/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, prev_id: prev ? Number(prev.dataset.id) : null,
                             next_id: next ? Number(next.dataset.id) : null, ids }),
    });
  } catch (err) {
    toast('排序没保存上：' + err.message, 4000);
  }
});
$('btnPwEye').addEventListener('click', () => {
  const p = $('fPassword');
  const show = p.type === 'password';
  p.type = show ? 'text' : 'password';
  $('btnPwEye').textContent = show ? '隐藏密码' : '显示密码';
});

$('btnPwCopy').addEventListener('click', async () => {
  const p = $('fPassword');
  if (!p.value) return toast('没有密码可复制');
  try {
    await navigator.clipboard.writeText(p.value);
    return toast('密码已复制');
  } catch (e) {
    // 兜底：临时显露、选中、execCommand 复制，再改回打码
    const wasPw = p.type === 'password';
    p.type = 'text';
    p.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e2) { ok = false; }
    if (wasPw) p.type = 'password';
    toast(ok ? '密码已复制' : '复制失败，手动选中复制');
  }
});

$('btnCopyPrompt').addEventListener('click', async () => {
  const text = $('fPrompt').value.trim();
  if (!text) return toast('没有提示词');
  try {
    await navigator.clipboard.writeText(text);
    toast('提示词已复制');
  } catch (e) {
    const ta = $('fPrompt');
    ta.select();
    document.execCommand('copy');
    toast('提示词已复制');
  }
});

document.addEventListener('keydown', (e) => {
  if ($('drawer').hidden) return;
  const tag = (e.target.tagName || '').toLowerCase();
  const editing = tag === 'input' || tag === 'textarea' || tag === 'select';
  if (e.key === 'Escape') { closeDrawer(); return; }
  if (editing) return;
  if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1); }
  if (e.key === 'ArrowRight') { e.preventDefault(); step(1); }
});

/* ------------------------------------------------ 无限滚动 */
const io = new IntersectionObserver((entries) => {
  if (entries.some(en => en.isIntersecting) && !state.done && !state.loading) {
    loadItems(false);
  }
}, { rootMargin: '400px' });
io.observe($('sentinel'));

/* ------------------------------------------------ 启动 */
bindPlayerOnce();
applyVol();                                     // 上次调的音量接着用，刷新也不回 100%
bindMultiOnce();
bindSongBar();
bindTuneDrawer();
bindVidBar();
bindDocBox();
bindPlPanel();
(async function boot() {
  try {
    // 上次用的排序方式接着用，别一刷新就退回「最新入库」（手动排过的顺序要能看见）
    $('sortSel').value = state.sort;
    await loadFacets();
    await loadItems(true);
    try { await restoreLastMusic(); } catch (e) {}
    const st = await jfetch('/api/scan/status');
    if (st && st.running) pollScan();
  } catch (e) {
    toast('连接服务失败：' + e.message, 6000);
  }
})();

/* ------------------------------------------------ 多选模式下的框选 */
/* 多选打开后：在卡片区按住鼠标拖出一个矩形，松手把框到的卡片一起勾上；
   原地单击仍然是单选/取消（没拖动就当点击，交给 click 处理）。 */
(function marqueeSelect() {
  const grid = $('grid');
  let active = false, moved = false, x0 = 0, y0 = 0, box = null;

  const boxEl = () => {
    if (!box) { box = document.createElement('div'); box.id = 'marqueeBox'; document.body.appendChild(box); }
    return box;
  };
  const reset = () => { active = false; moved = false; if (box) box.style.display = 'none'; };

  grid.addEventListener('mousedown', e => {
    if (!MULTI.on || e.button !== 0) return;
    if (e.target.closest('.cardDel, [data-rn], [data-dlitem], [data-qdl], [data-plitem], .cardPlay, a, video, audio')) return;
    active = true; moved = false;
    x0 = e.clientX; y0 = e.clientY;
    e.preventDefault();          // 别把拖拽当成选中文字
  });

  document.addEventListener('mousemove', e => {
    if (!active) return;
    const dx = e.clientX - x0, dy = e.clientY - y0;
    if (!moved && Math.abs(dx) < 6 && Math.abs(dy) < 6) return;
    moved = true;
    const b = boxEl();
    b.style.display = 'block';
    b.style.left = Math.min(x0, e.clientX) + 'px';
    b.style.top = Math.min(y0, e.clientY) + 'px';
    b.style.width = Math.abs(dx) + 'px';
    b.style.height = Math.abs(dy) + 'px';
  });

  document.addEventListener('mouseup', e => {
    if (!active) return;
    const wasMoved = moved;
    const l = Math.min(x0, e.clientX), t = Math.min(y0, e.clientY);
    const r = Math.max(x0, e.clientX), btm = Math.max(y0, e.clientY);
    reset();
    if (!wasMoved) return;                     // 单击：让 click 去单选
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 220);
    const hit = [];
    document.querySelectorAll('#grid .card').forEach(c => {
      const q = c.getBoundingClientRect();
      if (q.left < r && q.right > l && q.top < btm && q.bottom > t) hit.push(Number(c.dataset.id));
    });
    if (!hit.length) { toast('这一框没框到卡片', 1400); return; }
    hit.forEach(id => MULTI.ids.add(id));
    multiSync();
    toast(`框选到 ${hit.length} 个（再点一下单张可以取消）`, 1800);
  });

  // 鼠标拖出窗口/切换窗口时别把框选一直挂住
  window.addEventListener('blur', () => { if (active) reset(); });
})();

// ===== 板块页：AI（副标签 豆包 / 扣子 / DeepSeek / 椒图AI）、
// 影视（副标签 动漫 / B站；抖音 / 红果 只留按钮，未接入） =====
// 豆包、扣子官网允许被嵌，直接用 iframe 铺开，各自一个常驻实例；
// DeepSeek 写死了 CSP frame-ancestors 'none'，iframe 登录后会被整页跳转打断，
// 改用「同位置独立内嵌窗口」贴着内容区显示：视觉一样，登录/扫码/聊天全走官方链路。
(() => {
  const g = id => document.getElementById(id);
  const say = (m, ms) => { try { if (typeof toast === 'function') toast(m, ms || 2400); } catch (_) {} };

  const ASSIST = [
    { t: 'doubao', name: '豆包', host: 'doubao.com', url: 'https://www.doubao.com/login', embed: true },
    // 扣子 / 椒图 都允许被嵌，各自一个常驻 iframe；
    // 扣子的 crypto.randomUUID 需要安全上下文：客户端是 127.0.0.1（本机可信），成立
    { t: 'coze', name: '扣子', host: 'coze.cn', url: 'https://www.coze.cn/', embed: true },
    // DeepSeek 的扫码走微信 JS-SDK，回调要落在真域名上：客户端内核已把
    // chat.deepseek.com 解析到本机网关、并只对这张自签证书放行，所以客户端里用真域名；
    // 普通浏览器做不到这两件事，退回同源反代（手机号/密码登录可用，扫码不可用）。
    { t: 'deepseek', name: 'DeepSeek', host: 'chat.deepseek.com',
      url: window.__ZC_NATIVE__ ? 'https://chat.deepseek.com/' : '/api/proxy/deepseek/',
      fallback: '/api/proxy/deepseek/', embed: true, dock: true },
    // 椒图按 outerWidth/innerWidth 判「页面缩放」，反代里把 outer 尺寸按成 iframe 自己的
    { t: 'jiaotu', name: '椒图', host: 'jiaotuai.cn', url: '/api/proxy/jiaotu/', embed: true },
  ];
  let aiCur = '';
  const AI_FRAMES = {};

  function aiFrameHideAll() {
    const first = g('aiFrame');
    if (first) first.hidden = true;
    Object.keys(AI_FRAMES).forEach(k => { AI_FRAMES[k].hidden = true; });
  }

  // 客户端内核把这个域名解析到本机网关。网关是随服务一起起的，偶发还没监听完成时
  // iframe 会永久停在「拒绝了我们的连接请求」——不会自己重试。所以先探活再给 src。
  const ZC_GATEWAY_HOSTS = ['chat.deepseek.com'];
  function zcProbe(origin, tries) {
    return new Promise(resolve => {
      let n = 0;
      const once = () => {
        n++;
        fetch(origin + '/__zc_ping?t=' + Date.now(), { mode: 'no-cors', cache: 'no-store' })
          .then(() => resolve(true))
          .catch(() => { if (n >= tries) resolve(false); else setTimeout(once, 700); });
      };
      once();
    });
  }

  function aiFrameFor(a) {
    let fr = AI_FRAMES[a.t] || (a.t === 'doubao' ? g('aiFrame') : null);
    if (!fr) {
      fr = document.createElement('iframe');
      fr.id = 'aiFrame-' + a.t;
      fr.className = 'panelFrame';
      fr.title = a.name;
      fr.referrerPolicy = 'no-referrer';
      // 跨域 iframe 里 navigator.clipboard.writeText 要这条委托才放行，否则「复制链接」静默失败，
      // 剪贴板里还是上一次的内容（粘贴出来是一段旧聊天）。
      fr.allow = 'clipboard-write; clipboard-read; autoplay; fullscreen; encrypted-media';
      fr.hidden = true;
      fr.dataset.aiFrame = a.t;
      const nt = g('aiNotice');
      nt.parentNode.insertBefore(fr, nt);
    }
    AI_FRAMES[a.t] = fr;
    // 创建/预热的 iframe 往往在用户点开前就加载完了，监听必须一开始就挂上；
    // 豆包是 index.html 里自带的 iframe，以前没走到创建分支、没挂 load 监听，
    // 预热门槛一旦变早就永远发现不了「已加载」。这里统一只挂一次。
    if (!fr.dataset.aiLoadHooked) {
      fr.dataset.aiLoadHooked = '1';
      fr.addEventListener('load', () => {
        fr.dataset.aiLoaded = '1';
        fr.dataset.aiLoadedSrc = fr.getAttribute('src') || '';
      });
    }
    // 走本机网关的两站：先探活再给 src，避免把「拒绝连接」错误页载进内核后不会自愈。
    if (window.__ZC_NATIVE__ && ZC_GATEWAY_HOSTS.indexOf(a.host) >= 0 && fr.dataset.zcProbe !== 'ok') {
      if (fr.dataset.zcProbe !== 'wait') {
        fr.dataset.zcProbe = 'wait';
        zcProbe('https://' + a.host, 30).then(ok => {
          fr.dataset.zcProbe = 'ok';
          const want = ok ? a.url : (a.fallback || a.url);
          // 把这次选定的地址记在 dataset 上：探活只做一次，后面每次切回来都必须
          // 沿用同一个地址，否则网关没起来时会被覆盖回真域名 → 满屏「拒绝连接」
          fr.dataset.zcSrc = want;
          if (!ok) { try { say('网关未就绪，已切备用地址', 2600); } catch (e) {} }
          if (fr.getAttribute('src') !== want) fr.src = want;
          if (!fr.hidden) aiLoading(a, fr);
        });
      }
      return fr;
    }
    // 探活已完成：直接用当时选定的地址（真域名或备用反代），不再重新判断
    if (fr.dataset.zcSrc) {
      if (!fr.getAttribute('src')) {
        fr.src = fr.dataset.zcSrc;
        if (!fr.hidden) aiLoading(a, fr);
      }
      return fr;
    }
    // 反代页加个会话戳：不加的话 WebView2/浏览器拿着缓存里的旧 HTML，
    // 服务端新注入的脚本永远不生效（DeepSeek 扫码块就是这么一直没被收掉）。
    // 戳必须是「本次启动」一个固定值：以前每次取 Date.now()，导致每次切回椒图
    // src 都变一次 → 整页重载 → 一闪一闪、页面还停在半截没渲染完。
    let src = a.url;
    if (src.indexOf('/api/proxy/') === 0 && src.indexOf('_zc=') < 0) {
      window.__ZC_BOOT__ = window.__ZC_BOOT__ || String(Date.now());
      src += (src.indexOf('?') >= 0 ? '&' : '?') + '_zc=' + window.__ZC_BOOT__;
    }
    if (fr.getAttribute('src') !== src) fr.src = src;
    return fr;
  }

  function aiSwitch(t) {
    const a = ASSIST.find(x => x.t === t) || ASSIST[0];
    aiCur = a.t;
    document.querySelectorAll('#aiSubTabs .chip').forEach(c => c.classList.toggle('on', c.dataset.ai === a.t));
    const nt = g('aiNotice');
    if (!nt) return;
    aiFrameHideAll();
    // DeepSeek 走「宿主窗口贴进板块」：微信扫码在真窗口里走完整条链路（不会再被外壳
    // 拦一跳、也不会二次消费 code），登录完就停在自己的对话页，不经过任何遮罩。
    if (a.dock && window.__ZC_NATIVE__) {
      const box0 = g('aiLoading');
      if (box0) box0.hidden = true;
      nt.hidden = false;
      nt.textContent = a.name + ' 正在载入…';
      dockShow('deepseek', nt.parentNode,
        t2 => { nt.textContent = t2 || ''; },
        () => state.kind === 'ai');
      return;
    }
    if (DOCK.site === 'deepseek') dockHide();
    const fr = aiFrameFor(a);
    nt.hidden = true;
    fr.hidden = false;
    aiLoading(a, fr);
  }

  // AI 站点都是整站加载，扣子首页冷启动十几秒；先给个「正在打开」，别让用户对着白屏
  function aiLoading(a, fr) {
    const box = g('aiLoading'), txt = g('aiLoadingText');
    if (!box) return;
    // 「加载完」必须对应当前地址：以前只记一个 aiLoaded 标记，
    // about:blank 或上一次的 load 会把标记置 1，之后真正的站点还在白屏，
    // 加载层却已经撤了 —— 用户看到的就是纯白/纯黑一片。
    const cur = fr.getAttribute('src') || '';
    if (fr.dataset.aiLoaded === '1' && cur && cur !== 'about:blank' && fr.dataset.aiLoadedSrc === cur) {
      box.hidden = true; return;
    }
    box.hidden = false;
    if (txt) txt.textContent = '正在打开' + a.name + '…';
    if (fr.dataset.aiHook !== '1') {
      fr.dataset.aiHook = '1';
      fr.addEventListener('load', () => {
        fr.dataset.aiLoaded = '1';
        fr.dataset.aiLoadedSrc = fr.getAttribute('src') || '';
        if (!fr.hidden) {
          const b = g('aiLoading');
          if (!b) return;
          // 登录回来这一段站点往往会连跳两次（回调 → 主页），第一次 load 就撤层的话
          // 中间那一下会露出整片白页 = 用户说的「登录后闪得厉害」。这里留一小段静默期。
          const hold = Number(window.__ZC_HOLD_MS__) || 0;
          clearTimeout(aiLoading._h);
          if (hold > 0) {
            aiLoading._h = setTimeout(() => { b.hidden = true; window.__ZC_HOLD_MS__ = 0; }, hold);
          } else {
            b.hidden = true;
          }
        }
      });
    }
    // 兜底：有的站点会被 X-Frame-Options / 网络问题卡住，load 事件可能永不到来。
    // 20 秒后无论如何把加载层撤掉，让用户看到真实页面状态（而不是无限转圈）。
    clearTimeout(aiLoading._t);
    const tok = fr;
    aiLoading._t = setTimeout(() => {
      if (tok === fr && !fr.hidden) {
        try { fr.dataset.aiLoaded = '1'; } catch (e) {}
        box.hidden = true;
      }
    }, 20000);
  }

  // 手动刷新当前 AI 站点：站点偶发白屏、卡在半截、或者换了网络，用户可以自己刷一次，
  // 不用退出程序。走本机网关的两站顺手重新探活一遍，避免刷出一个「拒绝连接」错误页。
  function aiReloadCurrent() {
    const a = ASSIST.find(x => x.t === aiCur) || ASSIST[0];
    // DeepSeek 是宿主窗口：关掉进程再贴回来 = 真刷新
    if (a.dock && window.__ZC_NATIVE__) {
      try { jfetch('/api/panel/bili/close?site=deepseek', { method: 'POST' }); } catch (e) {}
      dockHide(true);
      setTimeout(() => { if (aiCur === a.t && state.kind === 'ai') aiSwitch(a.t); }, 600);
      try { say('已刷新 ' + a.name, 1400); } catch (e) {}
      return;
    }
    const fr = AI_FRAMES[a.t] || (a.t === 'doubao' ? g('aiFrame') : null);
    if (!fr) return;
    const old = fr.getAttribute('src');
    delete fr.dataset.zcProbe;          // 让探活重来
    delete fr.dataset.zcSrc;            // 上次选定的地址也作废，重探后再定
    fr.removeAttribute('src');          // 先卸载，同一个地址再赋一次不会触发重载
    setTimeout(() => {
      fr.dataset.aiLoaded = '';         // 卸载时那次 load 已经过去，这里重置才算数
      if (window.__ZC_NATIVE__ && ZC_GATEWAY_HOSTS.indexOf(a.host) >= 0) {
        aiFrameFor(a);                  // 内部会探活，通了才给真域名
      } else if (old) {
        fr.setAttribute('src', old);
      } else {
        aiFrameFor(a);
      }
      if (!fr.hidden) aiLoading(a, fr);
    }, 120);
    try { say('已刷新 ' + a.name, 1600); } catch (e) {}
  }

  // 影视板块同理：宿主站点关掉进程重贴 = 真刷新；动漫重挂 iframe 地址
  function filmReloadCurrent() {
    if (isFilmDock(BILI.site)) {
      const k = BILI.site;
      try { jfetch('/api/panel/bili/close?site=' + encodeURIComponent(k), { method: 'POST' }); } catch (e) {}
      filmDockHideAll(true);
      setTimeout(() => { if (BILI.site === k && biliPaneOn()) filmDockShow(k); }, 600);
      try { say('已刷新' + (FILM_NAME[k] || ''), 1400); } catch (e) {}
      return;
    }
    if (!isFilmIframe(BILI.site)) {
      try { say(FILM_NOTICE[BILI.site] || '当前板块暂未接入', 1600); } catch (e) {}
      return;
    }
    const fr = filmFrameFor(BILI.site);
    const url = filmUrl(BILI.site);
    fr.removeAttribute('src');
    setTimeout(() => { try { fr.setAttribute('src', url); } catch (e) {} }, 120);
    try { say('已刷新' + (FILM_NAME[BILI.site] || ''), 1600); } catch (e) {}
  }

  // 站内播放器（B站）自己的全屏请求一律拒掉：它会把整个界面顶掉，还很难退回来。
  // 文案说的「满屏」按钮已按用户要求下线，影视板块就跟着主界面走。
  (function refuseSiteFullscreen() {
    document.addEventListener('fullscreenchange', () => {
      const fe = document.fullscreenElement;
      if (fe && fe.classList && fe.classList.contains('panelFrame')) {
        try { document.exitFullscreen(); } catch (e) {}
      }
    });
  })();

  // 用户要求「四站点开就要像豆包一样快」：豆包 iframe 在页面上一直都在，
  // 剩下三站以前是点开才创建 → 冷启动十几秒全让人干等。改成启动后空闲时间
  // 依次在后台把三站的 iframe 建出来（隐藏着加载），点开时大概率已经热了。
  (function bindReloadButtons() {
    const a = g('aiReload'), f = g('filmReload');
    if (a) a.addEventListener('click', ev => {
      ev.preventDefault(); ev.stopPropagation(); aiReloadCurrent();
    });
    if (f) f.addEventListener('click', ev => {
      ev.preventDefault(); ev.stopPropagation(); filmReloadCurrent();
    });
  })();

  // 站点把「整个窗口」导航到自己的登录回调时（DeepSeek 扫码成功后就是这样），
  // 外壳会把这一跳交给一个独立登录视图走完（微信的 code 一次性，必须在同一处消费），
  // 走完之后回调这里：把对应站点的帧重载一次，登录态已经在同一个 profile 里了。
  window.__ZC_LOGIN_DONE__ = function (kind) {
    try {
      const a = ASSIST.find(x => x.t === kind) || ASSIST.find(x => x.t === 'deepseek');
      if (!a) return false;
      aiCur = a.t;
      document.querySelectorAll('#aiSubTabs .chip').forEach(c => c.classList.toggle('on', c.dataset.ai === a.t));
      const nt = g('aiNotice');
      if (nt) nt.hidden = true;
      aiFrameHideAll();
      const fr = aiFrameFor(a);
      fr.hidden = false;
      delete fr.dataset.aiLoaded;
      delete fr.dataset.zcProbe;
      delete fr.dataset.zcSrc;        // 登录完重探一次，网关状态可能刚变好
      fr.removeAttribute('src');
      setTimeout(() => {
        fr.dataset.aiLoaded = '';
        aiFrameFor(a);
        if (!fr.hidden) aiLoading(a, fr);
      }, 150);
      try { say('登录成功，正在载入 ' + a.name, 3000); } catch (e) {}
      return true;
    } catch (e) { return false; }
  };

  function aiPreload() {
    // 豆包是 AI 板块的默认页，以前没被预热：用户第一次点进 AI 要现场等整站加载，
    // 实测能卡五六秒。改成四个站都预热，豆包排第一。
    const order = ASSIST.slice().sort((a, b) => (a.t === 'doubao' ? -1 : 0) - (b.t === 'doubao' ? -1 : 0));
    order.forEach((a, i) => setTimeout(() => {
      try { aiFrameFor(a); } catch (e) {}
    }, 1200 + i * 1500));
  }

  // ===== 窗口最小化 / 是否能贴窗的判断（影视板块的独立内核窗还在用这套）=====
  function panelWinMinimized() {
    // 原生客户端由主窗口直接报告最小化，不能再用浏览器的 -32000 坐标猜测。
    if (window.__ZC_NATIVE__) return window.__ZC_MINIMIZED__ === true;
    // 浏览器仍用 Windows 最小化坐标判断；此时不能截图校准或换算位置。
    return window.screenX < -10000 || window.screenY < -10000 ||
           !window.outerWidth || !window.outerHeight;
  }
  function panelCanDock() {
    return !document.hidden && !panelWinMinimized() &&
           window.innerWidth > 120 && window.innerHeight > 120;
  }
  function withNativeOwner(body) {
    const b = Object.assign({}, body || {});
    if (window.__ZC_NATIVE__) b.owner = Number(window.__ZC_OWNER__) || 0;
    return b;
  }
  async function nativeStageRect(r) {
    const host = window.chrome && window.chrome.webview &&
                 window.chrome.webview.hostObjects && window.chrome.webview.hostObjects.zcHost;
    if (!host) throw new Error('原生窗口桥接还没就绪');
    const raw = await host.MapRect(r.left, r.top, r.width, r.height);
    const d = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return { x: Number(d.x), y: Number(d.y), w: Number(d.w), h: Number(d.h) };
  }
  /* 舞台矩形，两种运行环境各一条路：
     - 客户端：外壳的 MapRect 精确换算（含 DPI 与副屏偏移）；
     - 浏览器：窗口几何自己算（screenX/Y + 边框补偿），算出来不自洽就退回截图校准。 */
  async function stageRect(el, r) {
    if (window.__ZC_NATIVE__) return nativeStageRect(r);
    const dpr = window.devicePixelRatio || 1;
    const fw = Math.max(0, window.outerWidth - window.innerWidth);
    const fh = Math.max(0, window.outerHeight - window.innerHeight);
    const rect = {
      x: Math.round((window.screenX + fw / 2 + r.left) * dpr),
      y: Math.round((window.screenY + fh + r.top) * dpr),
      w: Math.round(r.width * dpr),
      h: Math.round(r.height * dpr),
    };
    if (biliRectOk(rect, r)) return rect;
    return await biliCalibrate(el, r);
  }
  const BILI = { site: 'anime', on: false, busy: false, float: false, floatCheck: false, css: null, floated: '' };
  // 影视板块：动漫 / B站 / 红果 走站内 iframe（助手是网页层，天然盖在它们上面，不打架）；
  // 抖音官网 JS 反嵌，iframe 里只有禁止图标，只能走「宿主窗口贴进板块」。
  const FILM_IFRAME = { anime: '/anime' };
  const FILM_DOCK = {
    douyin: 'https://www.douyin.com/jingxuan',
  };
  // 客户端里 B站/红果 也走 iframe（原方案：它们是网页内嵌，助手始终在最上面）
  const FILM_WEB_IFRAME = { bili: 'https://www.bilibili.com/', hongguo: 'https://hongguoduanju.com/?tab=feed' };
  const FILM_NAME = { anime: '动漫', bili: 'B站', douyin: '抖音', hongguo: '红果' };
  const FILM_NOTICE = { douyin: '抖音官网禁止被嵌入，请用客户端' };
  const FILM_FRAMES = {};
  const isFilmIframe = (k) => !!FILM_IFRAME[k] || !!FILM_WEB_IFRAME[k];
  const isFilmDock = (k) => !!FILM_DOCK[k];
  const filmUrl = (k) => FILM_IFRAME[k] || FILM_WEB_IFRAME[k] || '';
  // 每个库页面一个随机身份：动漫那个原生窗口只服最后一个点「动漫」的页面
  function panelCid() {
    try {
      let c = sessionStorage.getItem('anime.cid');
      if (!c) { c = Math.random().toString(36).slice(2, 10); sessionStorage.setItem('anime.cid', c); }
      return c;
    } catch (e) { return ''; }
  }
  function renderFilmTabs() {
    const box = g('filmSubTabs');
    if (box) {
      const chips = box.querySelectorAll('.chip');
      for (let i = 0; i < chips.length; i++) {
        chips[i].classList.toggle('on', chips[i].dataset.film === BILI.site);
      }
    }
    window.__FILM_SITE_NAME = FILM_NAME[BILI.site] || '';
    window.__FILM_HINT = renderFilmTabs;
    updateSearchHint();     // 换站点时顶栏提示语跟着变（「在「抖音」里搜」）
  }
  // 各站点的搜索地址：顶栏回车就直接把这些地址丢给宿主窗口
  const FILM_SEARCH = {
    bili: (q) => 'https://search.bilibili.com/all?keyword=' + encodeURIComponent(q),
    douyin: (q) => 'https://www.douyin.com/search/' + encodeURIComponent(q) + '?type=general',
    hongguo: (q) => 'https://hongguoduanju.com/search?keyword=' + encodeURIComponent(q),
  };
  /* 顶栏搜索：动漫交给板块内那个同源 iframe 自己的搜索框；
     B站/抖音/红果 客户端里让宿主窗口跳站内搜索页，网页版里直接给 iframe 换搜索页 */
  function filmSearch(kw) {
    const k = BILI.site;
    if (!k || !kw) return;
    if (k === 'anime') {
      try { filmFrameFor(k).contentWindow.postMessage({ zc: 'anime-search', q: kw }, '*'); } catch (e) {}
      return;
    }
    const mk = FILM_SEARCH[k];
    if (!mk) { try { say((FILM_NAME[k] || '') + ' 暂时不支持顶栏搜索', 2600); } catch (e) {} return; }
    const url = mk(kw);
    if (!window.__ZC_NATIVE__) {       // 网页版：没有宿主窗口，能嵌的直接换搜索页
      if (isFilmIframe(k)) {
        filmFrameFor(k).src = url;
        try { say('正在 ' + (FILM_NAME[k] || '') + ' 里搜「' + kw + '」', 2600); } catch (e) {}
        return;
      }
      try { say(FILM_NOTICE[k] || ((FILM_NAME[k] || '') + ' 要在客户端里用'), 3000); } catch (e) {}
      return;
    }
    if (isFilmDock(k)) {               // 客户端：宿主窗口跳站内搜索页
      if (DOCK.site !== k) filmSwitchSite(k);
      try {
        jfetch('/api/panel/bili/nav?site=' + encodeURIComponent(k) + '&url=' + encodeURIComponent(url),
               { method: 'POST' });
        say('正在 ' + (FILM_NAME[k] || '') + ' 里搜「' + kw + '」', 2600);
      } catch (e) {}
      return;
    }
    if (isFilmIframe(k)) {
      filmFrameFor(k).src = url;
      try { say('正在 ' + (FILM_NAME[k] || '') + ' 里搜「' + kw + '」', 2600); } catch (e) {}
      return;
    }
    try { say((FILM_NAME[k] || '') + ' 现在打不开，换到客户端里用', 3000); } catch (e) {}
  }
  window.__FILM_SEARCH = filmSearch;      // 顶栏回车那条监听在最外层，通过它调进来
  function filmFrameHideAll() {
    const first = g('filmFrame');
    if (first) first.hidden = true;
    Object.keys(FILM_FRAMES).forEach(k => { FILM_FRAMES[k].hidden = true; });
  }
  function filmFrameFor(k) {
    let fr = FILM_FRAMES[k] || (k === 'anime' ? g('filmFrame') : null);
    if (!fr) {
      fr = document.createElement('iframe');
      fr.id = 'filmFrame-' + k;
      fr.className = 'panelFrame';
      fr.title = '影视-' + k;
      fr.referrerPolicy = 'no-referrer';
      fr.hidden = true;
      fr.dataset.filmFrame = k;
      // 只放 autoplay，不放 fullscreen：B站播放器点「全屏」会把整个客户端界面顶掉
      // （用户反馈「点播放就占据整个界面」）。要大屏用板块自己的「满屏」按钮。
      // clipboard-write 是给「分享→复制链接」用的，跨域 iframe 没这条就写不进剪贴板。
      fr.setAttribute('allow', 'autoplay; clipboard-write; clipboard-read');
      const st = g('biliStage');
      st.parentNode.insertBefore(fr, st);
    }
    FILM_FRAMES[k] = fr;
    const url = filmUrl(k);
    if (fr.getAttribute('src') !== url) fr.src = url;
    return fr;
  }
  // 每个影视站点永久持有自己的 iframe；切换只调整显隐，绝不替换地址或卸载页面。
  function filmFrameSync() {
    const st = g('biliStage');
    filmFrameHideAll();
    if (isFilmIframe(BILI.site)) {
      filmDockHideAll();
      filmFrameFor(BILI.site).hidden = false;
      const tip0 = st && st.querySelector('.stageTip');
      if (tip0) tip0.textContent = '';
      if (st) st.hidden = true;
      return;
    }
    const tip = st && st.querySelector('.stageTip');
    if (isFilmDock(BILI.site)) {
      if (st) st.hidden = false;
      if (!window.__ZC_NATIVE__) {
        // 网页版没有宿主窗口：原生浮窗只能估坐标、还会整块压在页面之上，这里不再拉
        if (tip) tip.textContent = FILM_NOTICE[BILI.site] ||
          ((FILM_NAME[BILI.site] || '') + ' 请在客户端里观看');
        return;
      }
      if (tip) tip.textContent = (FILM_NAME[BILI.site] || '') + ' · 正在载入…';
      filmDockShow(BILI.site);
      return;
    }
    filmDockHideAll();
    // 剩下没接入的站点：给出提示层
    if (tip) tip.textContent = FILM_NOTICE[BILI.site] || '暂未接入';
    if (st) st.hidden = false;
  }

  // ===== 通用「宿主窗口贴进板块」 =====
  // 抖音（官网 JS 反嵌）和 DeepSeek（扫码要真窗口，iframe 里会被外壳拦一跳）都走这里：
  // 宿主进程由后端拉起，各自独立 profile 存登录态；前端只算矩形、贴位、报心跳，
  // 切走就 HIDE，不留窗口盖在别的板块上。同一时刻只允许一个站点贴着。
  const DOCK = { site: '', cid: '', beat: 0, geo: '', busy: false, el: null, tip: null, alive: null, track: 0, last: '', pushAt: 0, pushBusy: false };
  // 各宿主站点最近一次「在不在看」的结果：切标签时直接用，不用再等一轮请求（弹窗要快）
  const WATCHPLAY = {};
  function dockTip(t) {
    if (!DOCK.tip) return;
    try { DOCK.tip(t || ''); } catch (e) {}
  }
  function dockBeatOff() {
    if (DOCK.beat) { clearInterval(DOCK.beat); DOCK.beat = 0; }
  }
  function dockBeatOn() {
    if (DOCK.beat) return;
    DOCK.beat = setInterval(() => {
      if (!DOCK.site) return;
      let ok = true;
      try { ok = DOCK.alive ? DOCK.alive() : true; } catch (e) { ok = true; }
      // 板块藏了 / 切走了：宿主窗口跟着收，别让它盖在别的界面上
      if (!ok) { dockHide(); return; }
      // 窗口最小化时不再「收掉」：宿主现在是主窗口的真子窗口，最小化时系统自己就把它一起收了，
      // 这里只停发心跳，恢复时原样还在，不会出现「还原后画面没了」。
      if (panelWinMinimized()) return;
      try {
        jfetch('/api/panel/bili/beat?site=' + encodeURIComponent(DOCK.site), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        });
      } catch (e) {}
      dockPlace();     // 主窗口动过就重新对准
    }, 1500);
  }
  async function dockPlace(force) {
    const k = DOCK.site;
    const el = DOCK.el;
    if (!k || !el || DOCK.busy) return;
    const r = el.getBoundingClientRect();
    if (r.width < 120 || r.height < 90) return;
    let rect;
    try { rect = await stageRect(el, r); } catch (e) { return; }
    const geo = [rect.x, rect.y, rect.w, rect.h].join(',');
    if (!force && geo === DOCK.geo) return;
    DOCK.busy = true;
    try {
      // 宿主没响应时 /show 会一直挂着，不给超时的话这里永远等下去，
      // 页面上就停在「正在载入…」。6 秒没回话按失败处理，走下面的自愈。
      const d = await Promise.race([
        jfetch('/api/panel/bili/show?site=' + encodeURIComponent(k), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            x: rect.x, y: rect.y, w: rect.w, h: rect.h,
            owner: Number(window.__ZC_OWNER__) || 0, cid: DOCK.cid, claim: true,
          }),
        }),
        new Promise((_, rej) => setTimeout(() => rej(new Error('内嵌窗口没响应（超时）')), 6000)),
      ]);
      if (d && d.ok) { DOCK.geo = geo; dockTip(''); dockTrackOn(); }
    } catch (e) {
      dockTip('载入失败：' + (e && e.message ? e.message : e));
      // 最常见的原因是「客户端重启后残留的孤儿宿主进程」：它的父窗口已经没了，
      // 新实例怎么贴都没反应。这里让后端把该站点的宿主关掉，等它自己重建后再贴一次。
      if (!DOCK.healed) {
        DOCK.healed = true;
        try {
          jfetch('/api/panel/bili/close?site=' + encodeURIComponent(k), { method: 'POST' })
            .catch(() => {});
        } catch (e2) {}
        setTimeout(() => {
          DOCK.healed = false;
          if (DOCK.site === k) dockPlace(true);
        }, 1200);
      }
    } finally { DOCK.busy = false; }
  }
  /* 贴片跟随：页面每帧量一次舞台矩形，位置变了就推一条 /rect。
     以前是 300ms 轮询窗口几何、1.5s 心跳才重贴一次 —— 页面滚动、窗口缩放、面板展开收起
     都要等一秒半才动一下，看着就是「贴片跟不上」。宿主那边本来就是真子窗口（拖主窗口由系统带着走），
     这里修的是「页面自己在动」的情况。 */
  function dockTrackOn() {
    if (DOCK.track) return;
    DOCK.last = '';
    const step = () => {
      DOCK.track = requestAnimationFrame(step);
      const k = DOCK.site, el = DOCK.el;
      if (!k || !el || DOCK.pushBusy) return;
      if (document.hidden || panelWinMinimized()) return;
      const r = el.getBoundingClientRect();
      if (r.width < 120 || r.height < 90) return;
      const g = [Math.round(r.left), Math.round(r.top),
                 Math.round(r.width), Math.round(r.height)].join(',');
      if (g === DOCK.last) return;
      const now = performance.now();
      if (now - DOCK.pushAt < 55) return;         // 一帧一推太密，压到 ~18 次/秒
      DOCK.pushAt = now;
      DOCK.pushBusy = true;
      stageRect(el, r).then(rect => {
        const geo = [rect.x, rect.y, rect.w, rect.h].join(',');
        return jfetch('/api/panel/bili/rect?site=' + encodeURIComponent(k), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            x: rect.x, y: rect.y, w: rect.w, h: rect.h,
            owner: Number(window.__ZC_OWNER__) || 0, cid: DOCK.cid,
          }),
        }).then(d => {
          if (d && d.ok) { DOCK.last = g; DOCK.geo = geo; }
        });
      }).catch(() => {}).finally(() => { DOCK.pushBusy = false; });
    };
    DOCK.track = requestAnimationFrame(step);
  }
  function dockTrackOff() {
    if (DOCK.track) { cancelAnimationFrame(DOCK.track); DOCK.track = 0; }
    DOCK.last = ''; DOCK.pushBusy = false;
  }
  function dockShow(site, el, tipFn, aliveFn) {
    // 网页版（浏览器 / 豆包工作里打开的这个页面）没有宿主窗口：
    // 后端拉起的浮窗是屏幕级顶层窗口，会盖住助手面板与整个页面，这里直接不贴
    if (!window.__ZC_NATIVE__) {
      if (tipFn) { try { tipFn(FILM_NOTICE[site] || ((FILM_NAME[site] || '') + ' 请在客户端里观看')); } catch (e) {} }
      return;
    }
    // 助手面板开着时先不贴：原生子窗口永远压在网页层上，会盖住面板。
    // 收起面板后 __ZC_DOCK_SUSPEND(false) 会自动贴回来。
    const ap = document.querySelector('.zca-panel');
    if (ap && !ap.hidden) {
      if (tipFn) { try { tipFn('助手面板打开中，收起它再看' + (FILM_NAME[site] || '')); } catch (e) {} }
      return;
    }
    if (DOCK.site === site) { dockPlace(); dockBeatOn(); return; }
    dockHide(true);
    DOCK.site = site; DOCK.cid = panelCid(); DOCK.geo = '';
    DOCK.el = el; DOCK.tip = tipFn || null; DOCK.alive = aliveFn || null;
    dockPlace();
    dockBeatOn();
  }
  function dockHide(keepTip) {
    const k = DOCK.site;
    dockBeatOff();
    dockTrackOff();
    DOCK.site = ''; DOCK.geo = ''; DOCK.el = null; DOCK.alive = null;
    if (k) {
      try {
        jfetch('/api/panel/bili/hide?site=' + encodeURIComponent(k), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cid: DOCK.cid }),
        });
      } catch (e) {}
      try { if (DOCK.tip && !keepTip) DOCK.tip(''); } catch (e) {}
    }
    if (!keepTip) DOCK.tip = null;
  }
  const filmDockShow = (k) => {
    const st = g('biliStage');
    BILI.floated = '';                 // 贴回板块了，就不再有「小窗里那个站点」
    dockShow(k, st, filmDockTip, () => state.kind === 'film' && BILI.site === k && biliPaneOn());
  };
  const filmDockHideAll = (keep) => { if (DOCK.site) dockHide(keep); };
  function filmDockTip(t) {
    const st = g('biliStage');
    const tip = st && st.querySelector('.stageTip');
    if (tip) tip.textContent = t || '';
  }

  /* 打开一个网址 = 回到「链接」板块，把这一条记录本身打开（就是详情那一屏）。
     不新开网页板块、不弹系统浏览器 —— 用户要的是「打开到这个界面」而不是再开一个窗。 */
  function linkOpenUrl(url) {
    if (!url) return false;
    const want = String(url).replace(/^https?:\/\//i, '').replace(/\/+$/, '').toLowerCase();
    goKind('link');
    let tries = 0;
    const timer = setInterval(() => {
      tries++;
      const hit = (state.items || []).filter(x => (x.kind || '') === 'link').find(x => {
        const u = String(x.path || x.url || '').replace(/^https?:\/\//i, '').replace(/\/+$/, '').toLowerCase();
        return u === want || (!!want && u.indexOf(want) >= 0);
      });
      if (hit) { clearInterval(timer); openDrawer(hit.id); return; }
      if (tries > 20) clearInterval(timer);
    }, 150);
    return true;
  }
  window.__LINK_OPEN = function (url) { try { return linkOpenUrl(url); } catch (e) { return false; } };
  window.__WEB_OPEN = function (url) { try { return linkOpenUrl(url); } catch (e) { return false; } };
  window.__WEB_STATE = function () { return { url: WEB.url, on: webPaneOn() }; };
  (function bindWebBar() {
    const r = g('webReload');
    if (r) r.addEventListener('click', () => { if (WEB.url) webOpen(WEB.url); else goKind('link'); });
    const b = g('webBackLib');
    if (b) b.addEventListener('click', () => goKind('link'));
  })();
  // 同一时刻只许一个站点出声：离开的那个先按停。
  // 宿主站点一条 PAUSE（能在页面里真的按暂停）；动漫是同源 iframe，走 postMessage。
  function filmPauseSite(k) {
    if (!k) return;
    if (isFilmDock(k)) {
      try {
        jfetch('/api/panel/bili/pause?site=' + encodeURIComponent(k), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        });
      } catch (e) {}
    } else if (isFilmIframe(k)) {
      try { filmFrameFor(k).contentWindow.postMessage('anime-pause', '*'); } catch (e) {}
    }
  }
  // 页面里任何一家开始出声（音乐、抽屉视频、视频页签里的播放器），B站/抖音/红果 一律按停。
  // 这三个站点是独立宿主窗口，跨域摸不到里面的 video，只能让宿主窗口自己暂停。
  const FILM_HOST_SITES = ['bili', 'douyin', 'hongguo'];
  function filmPauseHosts() {
    FILM_HOST_SITES.forEach(k => {
      try {
        const p = jfetch('/api/panel/bili/pause?site=' + encodeURIComponent(k), {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        });
        if (p && p.catch) p.catch(() => {});
      } catch (e) {}
    });
  }
  window.__FILM_PAUSE_HOSTS = filmPauseHosts;
  // 页面上任何 <video>/<audio> 起播都算：抓 play 事件，别一个个播放器去挂
  document.addEventListener('play', (e) => {
    const t = e.target;
    if (!t || (t.tagName !== 'VIDEO' && t.tagName !== 'AUDIO')) return;
    filmPauseHosts();
  }, true);
  // 反向：宿主窗口里开始播 → 页面的音乐/视频让位。
  // 只认「刚开播」那一刻，否则抖音这种自动播的列表会一直压着音乐不放。
  (function watchHostMutex() {
    const was = {};
    let busy = false;
    setInterval(async () => {
      if (busy) return;
      const ks = [];
      if (state.kind === 'film' && isFilmDock(BILI.site)) ks.push(BILI.site);
      if (BILI.floated && ks.indexOf(BILI.floated) < 0) ks.push(BILI.floated);
      if (!ks.length) return;
      busy = true;
      try {
        for (let i = 0; i < ks.length; i++) {
          const k = ks[i];
          let d = null;
          try { d = await jfetch('/api/panel/bili/playing?site=' + encodeURIComponent(k)); } catch (e) { continue; }
          const on = !!(d && d.playing);
          WATCHPLAY[k] = { d: d || null, at: Date.now() };   // 顺手留给切标签时判断用
          if (on && !was[k]) {
            pausePageMedia(null);
            if (typeof updatePlayerUI === 'function') { try { updatePlayerUI(); } catch (e) {} }
          }
          was[k] = on;
        }
      } finally { busy = false; }
    }, 1500);
  })();
  /* 宿主站点「是不是真的在看」：由宿主自己报结论（user 字段）。
     宿主那边的判据是「正式播放页 / 用户点过播放画面 / 有声且放了 2 秒以上」，
     抖音、红果首页的静音自动预览不算 —— 那种时候切标签不该弹窗。
     旧版本宿主不报 user 时退回进度判断。 */
  async function filmIsWatching(k) {
    if (!k || !isFilmDock(k)) return false;
    let d = null;
    // 1.5 秒内刚问过宿主就直接用（切标签时要快，别再加一轮往返）；再旧就重新问一次
    const c = WATCHPLAY[k];
    if (c && Date.now() - c.at < 1500) d = c.d;
    else {
      try { d = await jfetch('/api/panel/bili/playing?site=' + encodeURIComponent(k)); } catch (e) { return false; }
      WATCHPLAY[k] = { d: d || null, at: Date.now() };
    }
    if (!d || !d.playing) return false;
    if (d.user === false) return false;              // 首页浏览 / 信息流自动预览
    if (d.user === true) return true;
    const pos = Number(d.pos);
    if (!isFinite(pos) || pos < 0) return true;     // 宿主没报进度：按在播算
    if (pos < 1.0) return false;                    // 还停在 0 秒：多半是首页预览
    if (d.muted === true && pos < 3.0) return false; // 静音且刚开始：信息流预览
    return true;
  }
  // 切到别的标签：正在看的宿主站点不收起，改成可以拖动/缩放的独立弹窗接着播。
  // 动漫走的是另一条（交给内核窗，见 __PANELUI.enter）。
  // 舞台在这一步可能已经被藏掉了（切标签时先藏板块再进这里），
  // 所以拿不到矩形就用上一次贴位的坐标兜底，不能因为量不到就把它收起来。
  async function filmFloat(pre) {
    const k = DOCK.site;
    const el = DOCK.el;
    if (!k || !isFilmDock(k)) return false;
    let rect = null;
    // 优先用贴片一直在维护的那个屏幕矩形：弹出来的位置就是它此刻所在的位置，
    // 一帧都不会跳，也不用再等一次换算（换算在网页版会走截图校准，慢得明显）。
    if (DOCK.geo) {
      const a = DOCK.geo.split(',').map(Number);
      if (a.length === 4 && a[2] >= 200 && a[3] >= 150) rect = { x: a[0], y: a[1], w: a[2], h: a[3] };
    }
    // pre：切标签那一刻量到的 CSS 矩形（判「在不在看」要等一次请求，面板这时可能已经藏了）
    if (!rect) {
      const r = (pre && pre.width >= 200 && pre.height >= 150) ? pre
              : (el ? el.getBoundingClientRect() : null);
      if (r && r.width >= 200 && r.height >= 150) {
        try { rect = await stageRect(el, r); } catch (e) { rect = null; }
      }
    }
    if (!rect) return false;
    // 弹窗就地弹：位置和大小沿用板块里原来那块（用户要求「原位、原尺寸」），
    // 弹成独立窗口之后由用户自己拖动、自己拉大小，不再固定塞到右下角。
    const box = { x: rect.x, y: rect.y, w: rect.w, h: rect.h };
    dockBeatOff();
    dockTrackOff();
    BILI.floated = k;
    DOCK.site = ''; DOCK.geo = ''; DOCK.el = null; DOCK.alive = null; DOCK.tip = null;
    try {
      await jfetch('/api/panel/bili/float?site=' + encodeURIComponent(k), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(box),
      });
      try { say((FILM_NAME[k] || '') + ' 已按原位弹窗接着播，可自己拖动/拉大小', 3200); } catch (e) {}
      return true;
    } catch (e) { return false; }
  }
  function filmSwitchSite(k) {
    if (!k || k === BILI.site) {
      if (biliPaneOn()) filmFrameSync();
      return;
    }
    // 换站之前先把原来那个按停，两个站同时出声是用户明确不要的
    filmPauseSite(BILI.site);
    if (DOCK.site && DOCK.site !== k) dockHide();
    BILI.site = k;
    renderFilmTabs();
    filmFrameSync();
  }
  const biliPaneOn = () => state.kind === 'film' && !!g('filmPane') && !g('filmPane').hidden;
  function biliPost(path, body, claim) {
    const b = withNativeOwner(body);
    // 带上本页面身份：同一台机器上两个页面不会互相把窗口拉来拉去
    b.cid = panelCid();
    if (claim) b.claim = true;
    return jfetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(b),
    });
  }
  // 不闪的校准：先把页面原样截一张，把这块刷成和页面同色的色块再截一张，
  // 后端两张做差分就知道它在屏幕上的物理位置 —— 肉眼看不到任何变色
  async function biliCalibrate(el, r) {
    if (window.__ZC_NATIVE__) {
      const rect = await nativeStageRect(r);
      if (!biliRectOk(rect, r)) throw new Error('原生窗口返回的位置不对，请调整窗口后再试');
      return rect;
    }
    let d = null;
    for (let i = 0; i < 3; i++) {
      try {
        if (!panelCanDock()) throw new Error('窗口已最小化或不在前台');
        el.classList.remove('cal');
        await new Promise(res => requestAnimationFrame(() => requestAnimationFrame(res)));
        if (!panelCanDock()) throw new Error('窗口已最小化或不在前台');
        await biliPost('/api/panel/bili/mark', {});
        el.classList.add('cal');
        await new Promise(res => requestAnimationFrame(() => requestAnimationFrame(res)));
        d = await biliPost('/api/panel/bili/calibrate',
                           { x: r.left, y: r.top, w: r.width, h: r.height });
        if (!d || !biliRectOk(d.rect, r)) throw new Error('窗口位置还没稳定，请稍后再试');
        break;
      } catch (e) {
        if (i === 2) throw e;
        await new Promise(res => setTimeout(res, 320));
      } finally {
        el.classList.remove('cal');
      }
    }
    return d.rect;
  }
  // 换算表可能被算坏（比如校准截到了整屏、或者缩放变了），用之前先按屏幕范围校验
  // 多屏/负坐标：范围以「窗口所在那块屏」为准，不能假设屏幕从 0,0 开始
  function biliRectOk(rb, r) {
    const dpr = window.devicePixelRatio || 1;
    const sc = window.screen || {};
    const left = Number(sc.availLeft || 0);
    const top = Number(sc.availTop || 0);
    const SW = Math.round(Number(sc.availWidth || sc.width || 0) * dpr);
    const SH = Math.round(Number(sc.availHeight || sc.height || 0) * dpr);
    if (!rb || !(rb.w >= 200 && rb.h >= 120) || !(r.width > 0 && r.height > 0)) return false;
    if (rb.x < left - 80 || rb.y < top - 80 ||
        rb.x + rb.w > left + SW + 80 || rb.y + rb.h > top + SH + 200) return false;
    // 最小化/恢复时整屏内容都会变化，差分可能把整块屏幕当成舞台。
    // 正常 CSS→物理像素比例必须接近 devicePixelRatio，且宽高比例一致。
    const kx = rb.w / r.width, ky = rb.h / r.height;
    if (kx < dpr * 0.65 || kx > dpr * 1.35 || ky < dpr * 0.65 || ky > dpr * 1.35) return false;
    if (Math.abs(kx - ky) > Math.max(kx, ky) * 0.15) return false;
    const ar = (rb.w / rb.h) / (r.width / r.height);
    return ar > 0.85 && ar < 1.18;
  }
  // 音乐 / 抽屉媒体起播时把动漫 iframe 里的播放按停
  function biliPauseIframe() {
    const fr = activeFilmFrame();
    if (!fr || !fr.contentWindow) return;
    try { fr.contentWindow.postMessage({ zc: 'anime-pause' }, '*'); } catch (e) {}
  }

  /* 旧「影视小窗」（页面内浮动 iframe + 假标题栏）已整体废弃：
     现在切走标签是把播放交给 libmpv 独立窗接着放，页面里不再浮任何小窗。
     动漫这个弹窗也按「原位、原尺寸」：先把板块里那块画面的屏幕矩形报给后端，
     内核窗就照这个矩形立起来，之后用户自己拖动、自己拉大小。 */
  window.__ANIME_DETACH = async function () {
    const fr = g('filmFrame');
    if (fr) {
      const r = fr.getBoundingClientRect();
      if (r.width >= 240 && r.height >= 160) {
        let rect = null;
        try { rect = await stageRect(fr, r); } catch (e) { rect = null; }
        if (!rect) {
          // 原生桥还没就绪时别退化成「屏幕正中」：按窗口几何自己算一份
          const dpr = window.devicePixelRatio || 1;
          const fw = Math.max(0, window.outerWidth - window.innerWidth);
          const fh = Math.max(0, window.outerHeight - window.innerHeight);
          rect = {
            x: Math.round((window.screenX + fw / 2 + r.left) * dpr),
            y: Math.round((window.screenY + fh + r.top) * dpr),
            w: Math.round(r.width * dpr),
            h: Math.round(r.height * dpr),
          };
        }
        try {
          await jfetch('/api/anime/mpv/rect', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(rect),
          });
        } catch (e) {}
      }
    }
    animePost('anime-detach');
  };
  /* 离开影视板块：B站/抖音/红果 这类宿主站点不收起来，变成画中画小窗接着放。
     切到「图片」「视频」这些普通页签时走的是 loadItems，不经过 __PANELUI.enter，
     所以这条单独挂出来，由页签点击那边调用。 */
  window.__FILM_LEAVE_DOCK = function () {
    dockBeatOff();                                  // 先停心跳，否则它会把刚浮起来的小窗又收掉
    if (!isFilmDock(DOCK.site)) return;
    // 只有「真的在看」才浮成小窗；在首页/信息流里只是切标签，直接把窗口收起来。
    // （B站/抖音首页的自动预览、红果信息流都算浏览，不算在看。）
    // 矩形先量：判「在不在看」要等一次请求，等回来时面板可能已经被藏了，那时量到的是 0。
    const pre = (DOCK.el && (() => { try { return DOCK.el.getBoundingClientRect(); } catch (e) { return null; } })()) || null;
    filmIsWatching(DOCK.site).then(on => {
      if (!on) { filmDockHideAll(); return; }
      filmFloat(pre).then(ok => { if (!ok) filmDockHideAll(); });
    }).catch(() => { filmDockHideAll(); });
  };
  // 客户端外壳把站点里的 window.open / 顶层跳转交回这里：不换主窗口，留在影视板块里。
  // B站 现在在独立宿主窗口里，地址直接丢给它自己跳。
  window.__FILM_OPEN = function (url) {
    if (!url) return false;
    try {
      if (isFilmDock('bili')) {
        try {
          jfetch('/api/panel/bili/nav?site=bili&url=' + encodeURIComponent(url), { method: 'POST' });
        } catch (e) {}
        if (BILI.site !== 'bili') filmSwitchSite('bili');
        return true;
      }
      const fr = filmFrameFor('bili');
      // 同一条地址 1.5 秒内重复抛只接一次：站点一次点击会连着抛好几条一模一样的，
      // 全接就是连着重载，看起来正是「一直在乱闪」。
      const now = Date.now();
      if (fr.dataset.zcLast === url && now - Number(fr.dataset.zcTick || 0) < 1500) return false;
      fr.dataset.zcLast = url;
      fr.dataset.zcTick = String(now);
      fr.src = url;
      if (BILI.site !== 'bili') filmSwitchSite('bili');
      filmFrameSync();
      return true;
    } catch (e) { return false; }
  };

  window.__PANELUI = {
    enter(k) {
      if (k !== 'ai' && DOCK.site === 'deepseek') dockHide();   // 切出 AI：DeepSeek 宿主窗口跟着收
      if (k !== 'film') {
        window.__FILM_LEAVE = false;
        if (BILI.site === 'anime') {
          if (window.__ANIME_DETACH) window.__ANIME_DETACH();
          else animePost('anime-detach');     // 动漫：交给独立内核窗口接着放
        } else if (window.__FILM_LEAVE_DOCK) {
          window.__FILM_LEAVE_DOCK();         // 宿主站点：搬成画中画小窗继续播
        }
      } else {
        animePost('anime-reattach');          // 切回影视：内核窗口的进度搬回页面里播
      }
      if (k === 'ai') { aiSwitch(aiCur || 'doubao'); if (typeof fitPane === 'function') fitPane(); }
      if (k === 'clean') {
        if (typeof fitPane === 'function') fitPane();
        if (window.CLEANUI) window.CLEANUI.enter();
        if (window.DKUI) window.DKUI.enter();
      }
      if (k === 'film') {
        if (typeof fitPane === 'function') fitPane();
        renderFilmTabs();
        filmFrameSync();                     // 回到板块：小窗里那个站点重新贴回来
      }
    },
    fit() { if (typeof fitPane === 'function') fitPane(); },
  };
  // 音乐一开播就把动漫 iframe 里的播放按停（反方向由 iframe 自己发消息停音乐）
  /* ===== 给 Agent 的板块/子站入口 =====
     Agent 以前只认得「影视」这一级，往下切子站、站内搜、按记录续播都只能靠瞎 NAV，
     于是出现了「我要继续看吞噬星空」结果把 B站窗口跳到搜索结果页那种事。
     这里把它需要的东西都做成确定入口：AI 四个子站、影视四个子站、站内搜、动漫续播。 */
  window.__ZC_AI_SITE = function (site) {
    if (['doubao', 'coze', 'deepseek', 'jiaotu'].indexOf(site) < 0) return false;
    goKind('ai');
    setTimeout(() => {
      try { aiSwitch(site); } catch (e) {}
      if (typeof fitPane === 'function') fitPane();
    }, 60);
    return site;
  };
  /* 助手面板展开时，把影视/AI 的原生子窗口（B站、抖音、红果、DeepSeek）收起来：
     它们是 WebView2 子窗口，永远压在网页层上，面板一展开就被它们盖住（动漫是网页内嵌，不受影响）。
     面板收起后，如果还停在影视某个宿主站点，再贴回去。 */
  // 影视停在任何宿主站点时，助手改用「独立置顶原生窗」打开，才能压在抖音/B站/红果上面
  window.__ZC_DOCK_ACTIVE = function () { return !!(DOCK.site || BILI.floated); };

  window.__ZC_DOCK_SUSPEND = function (on) {
    if (on) {
      // 两条路都要收：贴着板块的宿主窗口（DOCK.site）和已经浮出去的小窗（BILI.floated）。
      // 以前只收前者，所以「播放中切到别的标签 → 小窗浮起来 → 打开助手」时，
      // 小窗会压在面板上；再点助手又把窗口 HIDE 掉，板块里只剩一块黑。
      const site = DOCK.site || BILI.floated;
      if (!site) return true;
      window.__ZC_SUSPENDED_SITE = site;
      // 统一规则：助手展开时，原生子窗口一律收起来，助手压在网页层最上面。
      // B站 / 抖音 / 红果 走同一条路，不做任何站点特例。
      if (DOCK.site) filmDockHideAll();
      if (BILI.floated) {
        const f = BILI.floated;
        BILI.floated = '';
        try {
          jfetch('/api/panel/bili/hide?site=' + encodeURIComponent(f), {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
          });
        } catch (e) {}
      }
      if (state.kind === 'film' && isFilmDock(BILI.site)) {
        try {
          jfetch('/api/panel/bili/pause?site=' + encodeURIComponent(site), {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
          });
        } catch (e) {}
        filmDockTip((FILM_NAME[BILI.site] || '') + ' 已暂仃，收起助手面板后继续');
      }
      return true;
    }
    const ap = document.querySelector('.zca-panel');
    if (ap && !ap.hidden) return true;          // 面板还开着就不贴回，免得更盖住它
    const back = () => {
      if (state.kind !== 'film' || !isFilmDock(BILI.site) || !biliPaneOn()) return;
      filmDockTip('');
      filmDockShow(BILI.site);
    };
    // 面板刚收起时板块高度可能还没恢复：立刻试一次，再补两次重试
    back();
    setTimeout(back, 250);
    setTimeout(back, 800);
    window.__ZC_SUSPENDED_SITE = '';
    return true;
  };

  window.__ZC_FILM_SITE = function (site) {
    if (['anime', 'bili', 'douyin', 'hongguo'].indexOf(site) < 0) return false;
    goKind('film');
    setTimeout(() => { try { filmSwitchSite(site); } catch (e) {} }, 60);
    return site;
  };
  window.__ZC_FILM_SEARCH = function (site, q) {
    if (['anime', 'bili', 'douyin', 'hongguo'].indexOf(site) < 0) return false;
    goKind('film');
    setTimeout(() => {
      try {
        filmSwitchSite(site);
        setTimeout(() => { try { filmSearch(String(q || '')); } catch (e) {} }, 450);
      } catch (e) {}
    }, 80);
    return site;
  };
  /* 「继续看 XX」：观看记录只存在动漫页自己的 localStorage 里，后端看不到，
     所以这里只负责把板块切对、把话带过去，由动漫页自己翻记录、续播到上次那一秒。 */
  window.__ZC_FILM_CONTINUE = function (q) {
    goKind('film');
    setTimeout(() => {
      try {
        if (BILI.site !== 'anime') filmSwitchSite('anime');
        const fire = () => {
          try { filmFrameFor('anime').contentWindow.postMessage({ zc: 'anime-continue', q: String(q || '') }, '*'); } catch (e) {}
        };
        setTimeout(fire, 550);
      } catch (e) {}
    }, 80);
    return true;
  };

  window.__BILI_PAUSE_NATIVE = function () {
    try { biliPauseIframe(); } catch (e) {}
  };

  // 主窗口移动/缩放/最大化：贴着的宿主窗口要跟着重新对准板块
  window.addEventListener('resize', () => { if (DOCK.site) dockPlace(); });
  // 最小化时窗口被收起（心跳里 dockHide），恢复后要自己贴回来
  window.addEventListener('zcgeometry', () => {
    if (DOCK.site) { dockPlace(true); return; }
    if (window.__ZC_MINIMIZED__) return;
    if (state.kind === 'film' && isFilmDock(BILI.site) && biliPaneOn()) filmDockShow(BILI.site);
    else if (state.kind === 'ai' && aiCur === 'deepseek' && window.__ZC_NATIVE__) aiSwitch('deepseek');
  });

  document.addEventListener('click', e => {
    if (e.target.closest('#aiSubTabs .chip')) {
      const chip = e.target.closest('#aiSubTabs .chip');
      if (!chip.dataset.ai) return;
      aiSwitch(chip.dataset.ai); if (typeof fitPane === 'function') fitPane(); return;
    }
    // 影视板块的副标签（以后还可以继续加站点）：点当前的 = 重新对齐，点别的 = 换站点
    if (e.target.closest('#filmSubTabs .chip')) {
      const c = e.target.closest('#filmSubTabs .chip');
      if (!c.dataset.film) return;
      filmSwitchSite(c.dataset.film);
      return;
    }
  });

  // 外壳把登录流程走完、把主界面切回帧藏时会带 ?ai=deepseek：
  // 直接打开对应板块和站点，用户不用再自己点一遍。
  (function applyAutoAi() {
    // 告诉外壳「主界面已经画好了」——遮罩由前端来撤，撤得比「导航完成」晚，
    // 中间那几次白屏/跳转就都被遮住，不会再闪。
    const hostReady = () => {
      try {
        const h = window.chrome && chrome.webview && chrome.webview.hostObjects && chrome.webview.hostObjects.zcHost;
        if (h && h.AppReady) { const p = h.AppReady(); if (p && p.catch) p.catch(() => {}); }
      } catch (e) {}
    };
    const m = (location.search.match(/[?&]ai=([a-z]+)/) || [])[1];
    if (!m) { setTimeout(hostReady, 600); return; }
    // 登录回来这一段站点往往连跳两跳（回调 → 主页）：加载层多压一会儿，
    // 别在第一跳就把白页露出来。
    window.__ZC_HOLD_MS__ = 900;
    try { history.replaceState(null, '', location.pathname + '?t=1'); } catch (e) {}
    // 这里不能只切一次：首屏 boot() 还在异步拉素材，它回来之后会把界面重新按
    // state.kind 画一遍（默认「图片」），一把我们切好的 AI 板块冲掉 ——
    // 用户看到的就是「登录完回到素材库空页」，还得自己再点一次 AI。所以盯几拍。
    let tries = 0;
    const t0 = Date.now();
    const applySwitch = () => {
      tries++;
      try {
        const on = document.querySelector('#kindTabs .kindtab.on');
        const pane = g('aiPane');
        const wrong = !on || on.dataset.kind !== 'ai' || !pane || pane.hidden;
        if (wrong) {
          const tab = document.querySelector('#kindTabs .kindtab[data-kind="ai"]');
          if (tab) tab.click();
          aiSwitch(m);
        }
      } catch (e) {}
      if (Date.now() - t0 < 7000) setTimeout(applySwitch, 250);
    };
    applySwitch();
    try {
      const hit = ASSIST.find(x => x.t === m);
      if (hit) { try { say('已登录，正在载入 ' + hit.name, 2600); } catch (e) {} }
    } catch (e) {}
    let done = false;
    const ready = () => { if (done) return; done = true; setTimeout(hostReady, 1100); };
    const a = ASSIST.find(x => x.t === m);
    const fr = a ? aiFrameFor(a) : null;
    if (fr) {
      if (fr.dataset.aiLoaded === '1') ready();
      else { fr.addEventListener('load', ready, { once: true }); setTimeout(ready, 6000); }
    } else {
      setTimeout(ready, 400);
    }
  })();

  // 启动后后台预热另外三个 AI 站点：等首屏彻底安静下来（10 秒）再开始，
  // 免得四个 iframe 一起抢网络反而拖慢启动
  setTimeout(() => { try { aiPreload(); } catch (e) {} }, 2500);
  // B站/抖音/红果 的宿主窗口由后端开机 6 秒后自己预热（app.py: _bili_warm_loop），
  // 前端只把默认的「动漫」iframe 提前拉起来，点开影视板块就不用等它现加载。
  setTimeout(() => { try { filmFrameFor('anime'); } catch (e) {} }, 6000);

  // 前端改了后端一重启就生效，页面得跟着换新才看得到。这里自己盯版本号，
  // 服务器那边一抬版本，半分钟内自动刷一次，不用每次都手动 Ctrl+R。
  (function watchVersion() {
    const src = (document.querySelector('script[src*="app.js"]') || {}).src || '';
    const cur = (src.match(/app\.js\?v=(\d+)/) || [])[1];
    if (!cur) return;
    setInterval(async () => {
      try {
        const r = await fetch('/?t=' + Date.now(), { cache: 'no-store' });
        const t = await r.text();
        const m = t.match(/app\.js\?v=(\d+)/);
        if (m && m[1] !== cur) location.reload();
      } catch (e) {}
    }, 30000);
  })();
})();
