(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const NAVS = ['首页', '收藏', '国产动漫', '日本动漫', '欧美动漫', '剧场动漫', '动态漫剧'];
  const HIS_KEY = 'anime.his.v1';
  const FAV_KEY = 'anime.fav.v1';

  const state = {
    channel: 0,
    channelName: '全部',
    nav: 'home',
    page: 1,
    sort: 'hits',
    key: '',
    channels: [],
    detail: null,
    line: 0,
    hls: null,
    viewing: 'home',
    epKey: '',
    curPart: '',
    order: 1,
    seeking: false,
    autoNext: true,
    fit: 'cover',
    skipOn: false,
    skipSec: 90,
    skipped: false,
    heroes: [],
    tracks: [],
    qWant: '',
    curTrackName: '',
    mpvOK: false,
    mpvOn: false,
    mpvDur: 0,
    mpvTimer: 0,
    remux: false,          // 正在用「服务端换壳 + 原生 video」这条路放 H.265
    remuxTrack: null,
    remuxBase: 0,          // 这一段是从整集的第几秒截出来的
    durOverride: 0,
    playBlocked: false,
    playSeq: 0,            // 每次点集数 +1：晚到的旧响应一律丢掉，别再抢着播上一集
    playAC: null,          // 正在取播放地址的请求，换集时直接 abort
    autoRetry: null,       // 被限流时的自动重试计数
    autoRetryTimer: 0,
    switchTip: ''          // 播控层上的「正在切到第 X 集」，切完就清
  };
  let toastTimer = 0;
  function toast(msg, ms) {
    const el = $('netHint');
    el.textContent = msg || '';
    clearTimeout(toastTimer);
    if (msg) toastTimer = setTimeout(() => { el.textContent = ''; }, ms || 4000);
  }

  async function api(path, opt) {
    const r = await fetch(path, { credentials: 'same-origin', signal: opt && opt.signal });
    if (!r.ok) {
      let txt = '';
      try { txt = await r.text(); } catch (e) {}
      let m = txt;
      try { m = JSON.parse(txt).detail || txt; } catch (e) {}
      throw new Error(m || ('HTTP ' + r.status));
    }
    return r.json();
  }

  function img(url) {
    return url ? url.replace(/^http:/, location.protocol === 'https:' ? 'https:' : 'http:') : '';
  }

  window.__imgErr = function (el) {
    const raw = el.dataset.raw || el.src;
    if (!raw) return;
    if (el.dataset.fb) { el.style.opacity = '.25'; return; }
    el.dataset.fb = '1';
    el.src = '/api/anime/img?u=' + encodeURIComponent(raw);
  };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }

  /* ---------------- 卡片 ---------------- */
  function cardHtml(it, fav) {
    const sub = [it.year, it.area, it.continu].filter(Boolean).join(' · ');
    return `<div class="card" data-id="${it.id}" data-name="${esc(it.name)}">
      <div class="thumb">
        <img src="${esc(img(it.pic))}" data-raw="${esc(img(it.pic))}" alt="${esc(it.name)}" loading="eager"
             referrerpolicy="no-referrer" onerror="__imgErr(this)">
        ${it.continu ? `<div class="badge">${esc(it.continu)}</div>` : ''}
        ${it.score ? `<div class="score">★ ${esc(it.score)}</div>` : ''}
        ${fav ? `<button class="favStar" data-unfav="${esc(it.id)}" title="取消收藏">★</button>` : ''}
      </div>
      <div class="cardName">${esc(it.name)}</div>
      <div class="cardSub">${esc(sub)}</div>
    </div>`;
  }

  function renderGrid(el, items, fav) {
    el.innerHTML = (items || []).map(x => cardHtml(x, fav)).join('') ||
      '<div class="cardSub" style="grid-column:1/-1;padding:20px 0">这里暂时没有内容</div>';
  }

  /* ---------------- 侧边栏 ---------------- */
  function renderSide(chs) {
    if (chs) state.channels = chs;
    const map = {};
    (state.channels || []).forEach(c => { map[String(c.name).trim()] = c; });
    $('sideNav').innerHTML = NAVS.map(n => {
      if (n === '首页') return `<div class="sideItem" data-nav="home">首页</div>`;
      if (n === '收藏') return `<div class="sideItem" data-nav="fav">收藏</div>`;
      const c = map[n];
      return c
        ? `<div class="sideItem" data-nav="${esc(c.name)}" data-cid="${c.id}">${esc(c.name)}</div>`
        : `<div class="sideItem off" data-nav="${esc(n)}">${esc(n)}</div>`;
    }).join('');
    markNav();
  }

  function markNav() {
    document.querySelectorAll('#sideNav .sideItem').forEach(el => {
      el.classList.toggle('on', el.dataset.nav === state.nav);
    });
  }

  /* ---------------- 继续看 ---------------- */
  function hisGet() {
    try {
      const a = JSON.parse(localStorage.getItem(HIS_KEY) || '[]');
      return Array.isArray(a) ? a : [];
    } catch (e) { return []; }
  }

  function hisSave(a) {
    try { localStorage.setItem(HIS_KEY, JSON.stringify(a.slice(0, 24))); } catch (e) {}
  }

  function hisAdd(it) {
    if (!it || !it.id) return;
    const arr = hisGet();
    const idx = arr.findIndex(x => String(x.id) === String(it.id));
    const prev = idx >= 0 ? arr.splice(idx, 1)[0] : {};
    const part = it.part || prev.part || '';
    let t = Number(it.t) > 0 ? Number(it.t) : 0;
    if (!t && part && part === (prev.part || '')) t = Number(prev.t) || 0;
    arr.unshift({
      id: String(it.id),
      name: it.name || prev.name || '',
      pic: it.pic || prev.pic || '',
      part: part,
      play: it.play || prev.play || '',
      t: t,
      at: Date.now()
    });
    hisSave(arr);
    if (state.viewing === 'home') renderHistory();
  }

  /* 记进度：这一集看到第几秒。别动顺序，只更新这一条，
     下次点「继续看」就从这儿接着放，不用从头再来。 */
  function hisPos(sec) {
    const d = state.detail;
    if (!d || !d.id || !state.curPart) return;
    const t = Math.max(0, Number(sec) || 0);
    const arr = hisGet();
    const i = arr.findIndex(x => String(x.id) === String(d.id));
    if (i < 0) return;
    arr[i].part = state.curPart;
    arr[i].t = t > 3 ? Math.round(t) : 0;
    hisSave(arr);
  }

  function hisTime(x) {
    const t = Number(x.t) || 0;
    return t > 3 ? fmtTime(t) : '';
  }

  function ago(ts) {
    if (!ts) return '';
    const d = Date.now() - ts;
    if (d < 60e3) return '刚刚';
    if (d < 3600e3) return Math.floor(d / 60e3) + ' 分钟前';
    if (d < 86400e3) return Math.floor(d / 3600e3) + ' 小时前';
    if (d < 7 * 86400e3) return Math.floor(d / 86400e3) + ' 天前';
    const t = new Date(ts);
    return (t.getMonth() + 1) + '月' + t.getDate() + '日';
  }

  function renderHistory() {
    const arr = hisGet();
    $('hisBlock').hidden = arr.length === 0;
    if (!arr.length) { $('hisRow').innerHTML = ''; return; }
    $('hisRow').innerHTML = arr.map(x => {
      // 卡片副行只留「看到 第N集 · 时间」，不再拼「刚刚/几分钟前」
      const meta = [x.part ? ('看到 ' + x.part + (hisTime(x) ? ' · ' + hisTime(x) : '')) : ''].filter(Boolean).join(' ');
      return `<div class="hisCard" data-id="${esc(x.id)}" data-part="${esc(x.part)}" data-play="${esc(x.play)}">
        <div class="hisThumb">${x.pic
          ? `<img src="${esc(img(x.pic))}" data-raw="${esc(img(x.pic))}" referrerpolicy="no-referrer" onerror="__imgErr(this)">`
          : ''}</div>
        <div class="hisTxt">
          <div class="hisName">${esc(x.name)}</div>
          <div class="hisMeta">${esc(meta)}</div>
        </div>
        <button class="hisDel" data-del="${esc(x.id)}" title="删除这条记录">×</button>
      </div>`;
    }).join('');
  }

  /* 独立窗里看的进度服务端也有一份：切走标签后关掉窗口，本地记录可能没落全，
     回到首页时跟服务端补一下，卡片上的「看到 xx:xx」才不会落后 */
  async function syncHisFromServer() {
    const arr = hisGet();
    if (!arr.length) return;
    const first = arr[0];
    if (!first.part) return;
    try {
      const l = await api('/api/anime/mpv/last?aid=' + encodeURIComponent(first.id)
        + '&part=' + encodeURIComponent(first.part));
      const lt = Number((l && l.t) || 0);
      if (lt > (Number(first.t) || 0) + 5) {
        first.t = Math.round(lt);
        hisSave(arr);
        if (state.viewing === 'home') renderHistory();
      }
    } catch (e) {}
  }

  /* ---------------- 收藏 ---------------- */
  function favGet() {
    try {
      const a = JSON.parse(localStorage.getItem(FAV_KEY) || '[]');
      return Array.isArray(a) ? a : [];
    } catch (e) { return []; }
  }

  function favSave(a) {
    try { localStorage.setItem(FAV_KEY, JSON.stringify(a.slice(0, 200))); } catch (e) {}
  }

  function isFav(id) {
    return favGet().some(x => String(x.id) === String(id));
  }

  function favToggle(d) {
    const arr = favGet();
    const i = arr.findIndex(x => String(x.id) === String(d.id));
    if (i >= 0) arr.splice(i, 1);
    else arr.unshift({
      id: String(d.id), name: d.name, pic: d.pic,
      year: d.year || '', area: d.area || '', continu: d.continu || '',
      at: Date.now()
    });
    favSave(arr);
    syncFavBtn();
    if (state.viewing === 'fav') loadFav();
  }

  function syncFavBtn() {
    const d = state.detail;
    const on = !!(d && isFav(d.id));
    const btn = $('piFav');
    btn.classList.toggle('on', on);
    btn.textContent = on ? '★ 已收藏' : '☆ 收藏';
  }

  function loadFav() {
    state.viewing = 'fav';
    state.nav = 'fav';
    $('viewHome').hidden = true;
    $('viewList').hidden = false;
    markNav();
    $('listTitle').textContent = '收藏';
    $('filters').innerHTML = '';
    $('btnMore').hidden = true;
    const arr = favGet();
    $('gridList').innerHTML = arr.length
      ? arr.map(x => cardHtml(x, true)).join('')
      : '<div class="cardSub" style="grid-column:1/-1;padding:26px 0;line-height:1.8">还没有收藏。<br>播放页标题右边点「☆ 收藏」，收藏的片子会出现在这里。</div>';
  }

  /* ---------------- 首页 ---------------- */
  async function loadHome() {
    state.viewing = 'home';
    state.nav = 'home';
    state.key = '';
    $('viewHome').hidden = false;
    $('viewList').hidden = true;
    markNav();
    renderHistory();
    syncHisFromServer();
    const d = await api('/api/anime/home');
    renderSide(d.channels || []);
    renderGrid($('gridHot'), d.hot || []);
    renderGrid($('gridFresh'), d.fresh || []);
  }

  /* ---------------- 列表 ---------------- */
  async function loadList(reset) {
    state.viewing = 'list';
    $('viewHome').hidden = true;
    $('viewList').hidden = false;
    state.nav = state.key ? '' : state.channelName;
    markNav();
    if (reset) {
      state.page = 1;
      $('gridList').innerHTML = '';
    }
    $('listTitle').textContent = state.key ? `搜索：${state.key}` : state.channelName;
    $('btnMore').hidden = false;
    $('filters').innerHTML = [['hits', '最热'], ['new', '最新'], ['up', '评分']]
      .map(([k, n]) => `<div class="chip${k === state.sort ? ' on' : ''}" data-sort="${k}">${n}</div>`)
      .join('');
    const q = new URLSearchParams({
      channel: state.channel, page: state.page, limit: 30, sort: state.sort, key: state.key
    });
    const d = await api('/api/anime/list?' + q.toString());
    const html = (d.items || []).map(x => cardHtml(x, false)).join('');
    if (reset) $('gridList').innerHTML = html;
    else $('gridList').innerHTML += html;
    $('btnMore').hidden = (d.items || []).length < 20;
  }

  /* ---------------- 播放层 ---------------- */
  function epLabel(part) {
    const s = String(part || '');
    const m = s.match(/(\d+)/);
    return m ? String(Number(m[1])).padStart(2, '0') : s;
  }

  function fmtHits(n) {
    n = Number(n) || 0;
    if (n >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, '') + '亿播放';
    if (n >= 1e4) return Math.round(n / 1e4) + '万播放';
    return n ? (n + ' 播放') : '';
  }

  function renderPlayerInfo(d) {
    $('piName').textContent = d.name || '';

    // 接口不返回评分，这里改用播放量做那枚小徽标
    const hitsTxt = fmtHits(d.hits);
    const scoreEl = $('piScore');
    if (hitsTxt) {
      scoreEl.hidden = false;
      scoreEl.className = 'piScore';
      scoreEl.textContent = hitsTxt;
    } else {
      scoreEl.hidden = true;
    }

    const upd = [d.total ? String(d.total) : '', d.continu || ''].filter(Boolean).join('|');
    $('piUpdate').textContent = upd;

    const types = (d.type || '').split(',').filter(Boolean);
    $('piSub').textContent = [d.year, d.area, types.join(',')].filter(Boolean).join(' · ');
    $('piDesc').textContent = d.desc || '暂无简介';
    $('piDesc').hidden = true;
    $('piDescBtn').textContent = '简介 ›';
    syncFavBtn();
  }

  function renderEpGrid(parts, cur) {
    const list = state.order < 0 ? parts.slice().reverse() : parts;
    $('epGrid').innerHTML = list.length
      ? list.map(p => `<div class="ep${p === cur ? ' on' : ''}" data-part="${esc(p)}">${esc(epLabel(p))}</div>`).join('')
      : '<div class="cardSub">暂无剧集</div>';
  }

  function markEp(part) {
    document.querySelectorAll('#epGrid .ep').forEach(el => {
      el.classList.toggle('on', el.dataset.part === part);
    });
  }

  async function playEpisode(part) {
    const d = state.detail;
    if (!d) return false;
    const p = (d.plays || [])[state.line];
    if (!p) return false;

    // 换集的第一件事：把上一次的请求掐掉、把还在放的上一集停掉。
    // 不然等地址的这一两秒里旧片照播，看着就像「点了没反应」。
    const seq = ++state.playSeq;
    state.qWant = '';              // 每集都重新按「4K 优先，没 4K 才 1080P」起播，不继承上一集手动切的档
    try { if (state.playAC) state.playAC.abort(); } catch (e) {}
    const ac = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    state.playAC = ac;
    try { stopPlayback(); } catch (e) {}
    $('playerLayer').hidden = false;

    state.curPart = part;
    state.skipped = false;
    $('playerTitle').textContent = `${d.name} · ${part}`;
    setSwitchTip('正在切到 ' + part + '…');

    const parts = p.parts || [];
    const key = `${d.id}:${state.line}`;
    if (state.epKey !== key) {
      state.epKey = key;
      renderEpGrid(parts, part);
    } else {
      markEp(part);
    }

    const q = new URLSearchParams({ id: d.id, part: part, play: p.play });
    try {
      const r = await api('/api/anime/play?' + q.toString(), { signal: ac ? ac.signal : null });
      if (seq !== state.playSeq) return false;      // 已经被下一次点击顶掉，别抢播
      const tracks = r.tracks || [];
      if (!tracks.length) throw new Error('没有可用线路');
      // 4K 档保留（hevc=true）：能不能播由 playTracks 按播放器能力决定，不再在入口砍掉
      state.tracks = tracks;
      // 用户选过档位就照他的来；没选过就以最高画质（4K 优先，没 4K 用 1080P）起播
      const list = state.tracks;
      let start = 0;
      if (state.qWant) {
        const i = list.findIndex((t) => t.name === state.qWant);
        if (i >= 0) start = i;
      }
      if (!state.qWant) start = bestTrackIndex(list);
      // 以前记下来的旧档位偏好已经无效，清掉别再影响默认档
      if (state.qWant && start === 0 && !list.some((t) => t.name === state.qWant)) {
        state.qWant = '';
        try { localStorage.removeItem(Q_KEY); } catch (e) {}
      }
      // 这一集上次看到哪就接哪：退出后再点「继续看」不用从头再来
      const his = hisGet().find(x => String(x.id) === String(d.id));
      let resumeAt = (his && his.part === part && Number(his.t) > 3) ? Number(his.t) : 0;
      state.skipped = resumeAt > 0;
      playTracks(list.slice(start).concat(list.slice(0, start)), 0, resumeAt);
      clearSwitchTip();
      state.autoRetry = null;
      clearTimeout(state.autoRetryTimer);
      hisAdd({ id: d.id, name: d.name, pic: d.pic, part: part, play: p.play, t: resumeAt });
      if (resumeAt > 0) {
        toast('接着上次看到的位置：' + fmtTime(resumeAt), 2600);
      }
      prefetchNext(parts, part);
      return true;
    } catch (e) {
      if (seq !== state.playSeq) return false;
      const msg = e.message || '';
      state.playBlocked = /302|403|风控|限流/.test(msg);
      const mLeft = /(\d+)\s*秒/.exec(msg);
      const left = mLeft ? Number(mLeft[1]) : 0;
      clearSwitchTip();
      $('videoTip').textContent = state.playBlocked
        ? ('片源站拒绝访问（上游 302，多为官方域名失效，本机没问题）' + (left > 0 ? '，' + left + ' 秒后自动重试' : '，稍后自动重试'))
        : (/音频|没有视频源|no_source/.test(msg)
            ? '这一集没有视频源，正在往后找…'
            : '播放失败：' + msg);
      $('videoWrap').classList.add('switching');
      // 被限流时别让用户干等：到点了自动把这一集再要一次（最多两轮）
      if (state.playBlocked) {
        const wait = Math.min(60, Math.max(6, left || 15));
        if (!state.autoRetry || state.autoRetry.part !== part) state.autoRetry = { part: part, n: 0 };
        if (state.autoRetry.n < 2) {
          state.autoRetry.n++;
          clearTimeout(state.autoRetryTimer);
          state.autoRetryTimer = setTimeout(() => {
            if (state.curPart === part && document.visibilityState === 'visible') playEpisode(part);
          }, wait * 1000);
        }
      }
      return false;
    }
  }

  /* 片源接口慢/被限流时，至少让画面先给个明确反馈，别让人以为点空了 */
  function setSwitchTip(txt) {
    state.switchTip = txt || '';
    const el = $('videoTip');
    if (el) el.textContent = state.switchTip;
    const w = $('videoWrap');
    if (w) w.classList.toggle('switching', !!state.switchTip);
  }

  function clearSwitchTip() {
    state.switchTip = '';
    const w = $('videoWrap');
    if (w) w.classList.remove('switching');
    const el = $('videoTip');
    if (el && /正在切到/.test(el.textContent || '')) el.textContent = '';
  }

  /* 顺着看的时候，下一集提前把播放地址（含 md5 指纹）备好：点「下一集」几乎立等可取 */
  let prefetchTimer = 0;
  function prefetchNext(parts, cur) {
    clearTimeout(prefetchTimer);
    const d = state.detail || {};
    const line = (d.plays || [])[state.line] || {};
    const list = parts || [];
    const i = list.indexOf(cur);
    if (i < 0 || i + 1 >= list.length || !d.id) return;
    const next = list[i + 1];
    prefetchTimer = setTimeout(() => {
      const qs = new URLSearchParams({ id: d.id, part: next, play: line.play || '' });
      api('/api/anime/play?' + qs.toString()).catch(() => {});
    }, 3000);
  }

  /* 点卡片直接开播；这一集没片源就顺延往下试几集 */
  async function playDirect(vid) {
    try {
      const d = await api('/api/anime/detail?id=' + encodeURIComponent(vid));
      state.detail = d;
      state.epKey = '';
      const his = hisGet().find(x => String(x.id) === String(vid));

      let line = 0;
      if (his && his.play) {
        const i = (d.plays || []).findIndex(x => String(x.play) === String(his.play));
        if (i >= 0) line = i;
      }
      state.line = line;

      const p = (d.plays || [])[line];
      const parts = (p && p.parts) || [];
      if (!parts.length) {
        toast('这部暂时没有可播放的线路', 5000);
        return;
      }
      renderPlayerInfo(d);
      hisAdd({ id: d.id, name: d.name, pic: d.pic });
      $('playerLayer').hidden = false;

      let from = 0;
      if (his && his.part) {
        const i = parts.indexOf(his.part);
        if (i >= 0) from = i;
      }
      await playFallback(parts, from);
    } catch (e) {
      toast('打开失败：' + e.message, 5000);
    }
  }

  async function playFallback(parts, from) {
    const start = Math.max(0, Math.min(from || 0, parts.length - 1));
    const stop = Math.min(parts.length, start + 6);
    state.playBlocked = false;
    for (let i = start; i < stop; i++) {
      if (await playEpisode(parts[i]) === true) {
        $('videoTip').textContent = '';
        if (i > start) toast(`${parts[start]} 没有视频源，已自动切到 ${parts[i]}`, 3800);
        return;
      }
      // 被上游限流时继续往后试只会把整段都撞成 302，立刻收手
      if (state.playBlocked) return;
    }
    $('videoTip').textContent = '往后试了几集都没视频源，右边换个集数再试';
  }

  function startVideo(url, type, onFail) {
    const v = $('video');
    if (state.hls) { state.hls.destroy(); state.hls = null; }
    state.remux = false;
    state.remuxTrack = null;
    state.durOverride = 0;
    mpvStop();
    $('videoWrap').classList.remove('mpvMode');
    v.pause();
    v.removeAttribute('src');
    $('videoTip').textContent = '';

    if (type === 'hls' && window.Hls && window.Hls.isSupported()) {
      const hls = new Hls({ enableWorker: true, lowLatencyMode: false });
      state.hls = hls;
      hls.on(Hls.Events.ERROR, (ev, data) => {
        if (!data || !data.fatal) return;
        // 这条线路解不了就换下一条清晰度，别直接躺平
        if (onFail) {
          hls.destroy();
          if (state.hls === hls) state.hls = null;
          onFail(data.details || data.type);
          return;
        }
        $('videoTip').textContent = '播放中断：' + (data.details || data.type);
      });
      hls.loadSource(url);
      hls.attachMedia(v);
      hls.on(Hls.Events.MANIFEST_PARSED, () => { v.play().catch(() => {}); });
    } else if (type !== 'hls' || v.canPlayType('application/vnd.apple.mpegurl')) {
      // 片源多是直链 mp4（后台标成 multi），交给原生播放器最稳，进度也能拖
      if (onFail) {
        const once = () => { v.removeEventListener('error', once); onFail('decode'); };
        v.addEventListener('error', once, { once: true });
      }
      v.src = url;
      v.load();
      v.play().catch(() => {});
    } else {
      if (onFail) { onFail('unsupported'); return; }
      $('videoTip').textContent = '当前环境不支持 HLS 播放';
      return;
    }
    watchdogNoPicture(v, onFail);
  }

  /* 有的片源并不报错，只是一直没有画面（时间在走、videoWidth 是 0）。
     等它确实播起来了还没有尺寸，就判定这条放不了，让调用方降级。 */
  function watchdogNoPicture(v, onFail) {
    if (!onFail) return;
    clearInterval(state.watchId);
    let n = 0;
    state.watchId = setInterval(() => {
      n++;
      // 交给 mpv 时 video 本来就是空的，别把它当成"解不了"
      if (state.mpvOn) { clearInterval(state.watchId); return; }
      if (v.videoWidth > 0) { clearInterval(state.watchId); return; }
      if (v.readyState >= 3 && v.currentTime > 0.8) {
        clearInterval(state.watchId);
        onFail('no-picture');
        return;
      }
      if (n > 40) clearInterval(state.watchId);
    }, 500);
  }

  /* ---------------- 客户端播放内核 ----------------
     切走标签时把正在播的这集交给本地 libmpv 接着放（声音不断、回来再搬回页面）；
     网页版没有这个组件时 cap 返回 false，后面照旧走浏览器播放。 */
  async function mpvCap() {
    try {
      const r = await api('/api/anime/mpv/cap');
      state.mpvOK = !!(r && r.ok);
    } catch (e) {
      state.mpvOK = false;
    }
  }

  async function mpvCtl(action, value) {
    try {
      await fetch('/api/anime/mpv/ctl', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: action, value: value })
      });
    } catch (e) {}
  }

  async function mpvStart(track, title, startAt) {
    warmStop();
    const d = state.detail || {};
    const line = (d.plays || [])[state.line] || {};
    const r = await fetch('/api/anime/mpv/play', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url: track.raw || track.url,
        title: title || '',
        start: startAt > 0.5 ? Number(startAt.toFixed(2)) : 0,
        // 独立窗口那条控制栏靠这几个字段自己换清晰度
        aid: d.id || 0,
        part: state.curPart || '',
        play: line.play || '',
        track_name: track.name || '',
        // 两条控制栏共用偏好：把页面这边的音量/倍速/画面一起带过去
        vol: Math.round(volState() * 100),
        rate: Number(($('video').playbackRate) || 1),
        fit: state.fit || 'cover'
      })
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    state.mpvOn = true;
    $('video').pause();
    $('videoWrap').classList.add('mpvMode');
    $('videoTip').textContent = qShort(track.name) +
      ' 已在「帧藏」独立窗口里播放（硬件解码），进度和音量就用下面这条控制栏';
    mpvWatch(true);
    notifyParent('anime-video-play');
    // 高清内核是独立系统窗口：通知外层把网页浮窗收掉，避免同一部片子同时开两个窗口
    notifyParent('anime-mpv-open');
  }

  async function mpvStop() {
    if (!state.mpvOn) return;
    state.mpvOn = false;
    mpvWatch(false);
    $('videoWrap').classList.remove('mpvMode');
    await mpvCtl('stop');
    notifyParent('anime-video-pause');
    notifyParent('anime-mpv-close');
  }

  /* mpv 模式下 video 元素是停着的，进度只能靠轮询内核状态来同步 */
  function mpvWatch(on) {
    clearInterval(state.mpvTimer);
    state.mpvTimer = 0;
    if (!on) return;
    state.mpvTimer = setInterval(async () => {
      let s = null;
      try { s = await api('/api/anime/mpv/state'); } catch (e) { return; }
      if (!s || !s.active) {
        if (s && !s.active && state.mpvOn && !$('playerLayer').hidden) {
          // 进度还没走到结尾就没了 active，说明是用户把独立播放窗口关掉了
          const early = s.ended && isFinite(s.dur) && s.dur > 0 && s.time < s.dur - 5;
          if (early) hisPos(state.mpvTime || 0);
          $('videoTip').textContent = s.err
            ? ('内核报错：' + s.err)
            : (early ? '播放窗口已关掉，想看就再点一次这一集' : '这一集播完了');
        }
        return;
      }
      // 独立窗是给「切走标签」接着放用的；人回到页面这边，就把播放收回页面
      if (state.mpvOn && !state.tabDetached && !state.mpvRearr) {
        state.mpvRearr = true;
        reattachFromMpv().catch(() => {}).then(() => { setTimeout(() => { state.mpvRearr = false; }, 1500); });
        return;
      }
      if (isFinite(s.dur) && s.dur > 0) {
        state.mpvDur = s.dur;
        state.mpvTime = s.time;
        $('timeAll').textContent = fmtTime(s.dur);
        if (!state.seeking) {
          const r = s.time / s.dur;
          setBar($('progress'), r);
          $('progress').value = String(Math.round(r * 1000));
          $('timeNow').textContent = fmtTime(s.time);
        }
      }
      $('btnPlay').textContent = s.paused ? '▶' : '⏸';
      // 弹窗那条条上改了音量/倍速，这里要跟着显示同一个值
      if (isFinite(Number(s.vol))) {
        const n = Math.max(0, Math.min(100, Number(s.vol))) / 100;
        if (Math.abs(n - volState()) > 0.02) {
          const v2 = $('video');
          v2.muted = n === 0;
          v2.volume = n;
          syncVolIcon();
        }
      }
      if (isFinite(Number(s.rate)) && Number(s.rate) > 0) {
        const r = Number(s.rate);
        if (Math.abs(r - ($('video').playbackRate || 1)) > 0.01) {
          try { $('video').playbackRate = r; } catch (e) {}
          $('btnRate').textContent = r === 1 ? '倍速' : rateText(r);
        }
      }
    }, 1000);
  }

  /* 切到别的标签时页面已经看不见了，把正在播的这集交给独立内核窗口接着放：
     声音不断、回来再搬回页面，也不会同时出两个声音。 */
  async function detachToMpv() {
    if (state.mpvOn || !state.mpvOK) return;
    const v = $('video');
    const t = currentTrack();
    if (!v || !t || v.paused || !v.currentSrc) return;
    const at = absTime(v);
    hisPos(at);
    try {
      await mpvStart(t, $('playerTitle').textContent || '', at);
    } catch (e) {
      // 内核起不来就保持页面里继续播，别把声音打断
    }
  }

  /* 切回影视标签：把进度从内核窗口搬回页面里的播放器 */
  async function reattachFromMpv() {
    if (!state.mpvOn) return;
    let at = 0;
    try {
      const s = await api('/api/anime/mpv/state');
      at = s && isFinite(s.time) ? s.time : 0;
    } catch (e) {}
    // 不管内核还在不在，回到页面就把播放收回页面：页面这头 1080P 的片子都解得动
    state.mpvOn = false;
    mpvWatch(false);
    $('videoWrap').classList.remove('mpvMode');
    $('videoTip').textContent = '';
    // 内核没了，/state 里的进度也就是 0 了：用页面最后记住的那个位置接着放
    if (!(at > 0.5) && isFinite(state.mpvTime) && state.mpvTime > 0) at = state.mpvTime;
    let stopped = true;
    try { await mpvCtl('stop'); } catch (e) { stopped = false; }
    notifyParent('anime-mpv-close');
    if (!stopped) {
      // 独立窗没停住：这时候再让页面开播就是两个声音叠在一起，宁可先不播
      $('videoTip').textContent = '独立播放窗口还没关掉，先把那个窗口关掉再回页面播放';
      return;
    }
    // 把独立窗里改过的清晰度/音量/倍速搬回页面
    try {
      const d = await api('/api/anime/mpv/settings');
      if (d && d.track && state.tracks && state.tracks.length) {
        state.curTrackName = d.track;
        syncQBtn();
      }
      applyPrefs(d);
    } catch (e) {}
    const list = (state.tracks && state.tracks.length) ? state.tracks : [];
    if (!list.length) return;
    const cur = currentTrack();
    const idx = cur ? Math.max(0, list.findIndex((x) => x.name === cur.name)) : 0;
    playTracks(list, idx < 0 ? 0 : idx, at);
    warmMpv(list[idx < 0 ? 0 : idx], ($('playerTitle').textContent || '').trim(), at);
  }

  function startVideoAt(url, type, at, onFail) {
    startVideo(url, type, onFail);
    const v = $('video');
    const jump = () => { try { if (at > 0.5) v.currentTime = at; } catch (e) {} };
    if (v.readyState >= 1) jump();
    else v.addEventListener('loadedmetadata', jump, { once: true });
  }

  /* 声音自检：页面在走画面，但音频一个字节都没解出来（设备被占、音轨被压静音…），
     别让用户盯着一部无声片 —— 直接把这集交给独立窗口，那条路一定有声音。 */
  function watchAudio(t, at) {
    clearTimeout(state.sndId);
    state.sndId = setTimeout(async () => {
      if (state.mpvOn) return;
      const el = $('video');
      if (!el || el.paused || el.readyState < 3) return;
      if (el.muted || el.volume === 0) return;
      if (typeof el.webkitAudioDecodedByteCount !== 'number') return;
      const a0 = el.webkitAudioDecodedByteCount;
      await new Promise(r => setTimeout(r, 2500));
      const v2 = $('video');
      if (state.mpvOn || !v2 || v2.paused || v2 !== el) return;
      if (v2.webkitAudioDecodedByteCount > a0) return;
      toast('页面拿不到声音，已切到独立窗口播放', 3800);
      mpvStart(t, ($('playerTitle').textContent || '').trim(), Math.max(0, Number(at) || absTime(v2)));
    }, 4500);
  }

  function playTracks(list, idx, startAt) {
    idx = idx || 0;
    startAt = isFinite(startAt) ? Number(startAt) : 0;
    const t = list[idx];
    if (!t) {
      $('videoTip').textContent = '这些片源都播不了，换一集试试';
      return false;
    }
    if (idx > 0 && list[idx - 1]) {
      const prev = list[idx - 1];
      toast(`${qShort(prev.name)} 这条播不了，已切到 ${t.name || '下一条'}`, 4000);
    }
    state.curTrackName = t.name || '';
    syncQBtn();
    const next = () => playTracks(list, idx + 1, 0);

    // 直链 MP4（大多数片源都是这种）就该让原生 video 直接吃：秒开、能拖、
    // 换档只换 src 再跳回原进度，几乎无感。H.265 的 MP4 也走这条路（系统硬解），
    // 只有真的解不开才退回服务端转封装，而不是一上来就转封装。
    if (t.type !== 'hls') {
      const fallback = (why) => {
        if (trackIsHevc(t)) playRemux(t, startAt, next);
        else next(why);
      };
      if (startAt > 0.5) startVideoAt(t.url, t.type, startAt, fallback);
      else startVideo(t.url, t.type, fallback);
      watchAudio(t, startAt);
      if (state.mpvOK) warmMpv(t, $('playerTitle').textContent || '', startAt);
      return true;
    }

    // H.265 的 HLS（TS 封装）：hls.js 的 TS 解复用器拆不开 H.265（fragParsingError，黑屏），
    // 交给服务端只换壳（ffmpeg -c copy）灌成分片 MP4，页面原生 video 硬解。
    if (trackIsHevc(t)) {
      playRemux(t, startAt, next);
      watchAudio(t, startAt);
      if (state.mpvOK) warmMpv(t, $('playerTitle').textContent || '', startAt);
      return true;
    }

    // 1080P 及以下的档一律在页面里直接播
    if (startAt > 0.5) startVideoAt(t.url, t.type, startAt, next);
    else startVideo(t.url, t.type, next);
    watchAudio(t, startAt);
    if (state.mpvOK) warmMpv(t, $('playerTitle').textContent || '', startAt);
    return true;
  }

  /* 这一档是不是 4K / H.265：是就走转封装 */
  function trackIsHevc(t) {
    if (!t) return false;
    if (t.hevc) return true;
    return /4k|2160|h265|hevc/i.test(String(t.name || ''));
  }

  /* 画质打分：4K/2160 > 1080P > 720P …… 名字里没写就看 height */
  function qualityScore(t) {
    if (!t) return 0;
    const h = Number(t.height) || 0;
    if (h > 0) return h;
    const n = String(t.name || '');
    if (/4k|2160/i.test(n)) return 2160;
    const m = /(\d{3,4})\s*[pP]/.exec(n);
    if (m) return Number(m[1]);
    if (/超清|蓝光|原画/i.test(n)) return 1500;
    if (/高清/i.test(n)) return 1080;
    return 720;
  }

  /* 默认档：4K 优先，没 4K 就 1080P */
  function bestTrackIndex(list) {
    let best = 0, bestS = -1;
    (list || []).forEach((t, i) => {
      const s = qualityScore(t);
      if (s > bestS) { bestS = s; best = i; }
    });
    return best;
  }

  /* H.265 走「服务端换壳 + 原生 video」：起播快、硬解、不弹独立窗口 */
  async function playRemux(t, at, onFail) {
    if (state.hls) { state.hls.destroy(); state.hls = null; }
    mpvStop();
    $('videoWrap').classList.remove('mpvMode');
    state.remux = true;
    state.remuxTrack = t;
    state.durOverride = 0;
    state.remuxAt = Math.max(0, Number(at) || 0);
    if (!state.remuxAt && state.skipOn && !state.skipped && state.skipSec > 0) {
      state.remuxAt = state.skipSec;
      state.skipped = true;
      toast('已跳过片头 ' + state.skipSec + ' 秒', 2600);
    }
    const d = state.detail || {};
    const line = (d.plays || [])[state.line] || {};
    // 时长只是进度条上的数字，没必要为它挡着起播：先起画面，时长晚点回来再补
    api('/api/anime/dur?id=' + encodeURIComponent(d.id || '') +
      '&part=' + encodeURIComponent(state.curPart || '') +
      '&play=' + encodeURIComponent(line.play || '') +
      '&q=' + encodeURIComponent(t.name || ''))
      .then((r) => {
        if (!state.remux || state.remuxTrack !== t) return;
        state.durOverride = Number(r && r.dur) > 0 ? Number(r.dur) : 0;
      })
      .catch(() => {});
    startRemuxSrc(state.remuxAt, onFail);
  }

  function remuxUrl(at) {
    const d = state.detail || {};
    const line = (d.plays || [])[state.line] || {};
    const t = state.remuxTrack || {};
    return '/api/anime/mp4?id=' + encodeURIComponent(d.id || '') +
      '&part=' + encodeURIComponent(state.curPart || '') +
      '&play=' + encodeURIComponent(line.play || '') +
      '&q=' + encodeURIComponent(t.name || '') +
      '&t=' + (Math.max(0, Number(at) || 0)).toFixed(2);
  }

  /* 分片流没法在播放器里拖，拖动就按目标位置重新起一段 */
  function startRemuxSrc(at, onFail) {
    const v = $('video');
    state.remuxAt = Math.max(0, Number(at) || 0);
    state.remuxBase = state.remuxAt;
    v.pause();
    v.removeAttribute('src');
    v.load();
    if (onFail) {
      const once = () => {
        v.removeEventListener('error', once);
        if (state.remux) onFail('decode');
      };
      v.addEventListener('error', once, { once: true });
    }
    v.src = remuxUrl(state.remuxAt);
    v.load();
    v.play().catch(() => {});
    // 起播这段最容易被误判成「点了没反应」：画面出来之前一直挂着提示，出来了立刻撤
    $('videoTip').textContent = '正在起播 ' + ((state.remuxTrack && state.remuxTrack.name) || '片源') + '…';
    $('videoWrap').classList.add('switching');
    v.addEventListener('playing', () => {
      if (!state.remux) return;
      $('videoWrap').classList.remove('switching');
      if (/正在起播|正在切到/.test($('videoTip').textContent || '')) $('videoTip').textContent = '';
    }, { once: true });
    // 管道流刚接上时 play() 常被判 AbortError，等有数据了再补一次
    v.addEventListener('canplay', () => {
      if (state.remux && v.paused) v.play().catch(() => {});
    }, { once: true });
    $('timeAll').textContent = state.durOverride ? fmtTime(state.durOverride) : '--:--';
    clearInterval(state.watchId);
    if (!onFail) return;
    let n = 0;
    state.watchId = setInterval(() => {
      n++;
      if (!state.remux) { clearInterval(state.watchId); return; }
      if (v.videoWidth > 0 || v.currentTime > 0.5) { clearInterval(state.watchId); return; }
      if (n > 16) { clearInterval(state.watchId); onFail('no-picture'); }
    }, 500);
  }

  /* 原生 video 拿不到分片流的总时长（读到多少就报多少），用服务端算出来的顶上 */
  function durOf(v) {
    if (state.remux && state.durOverride > 0) return state.durOverride;
    if (v && isFinite(v.duration) && v.duration > 0) return v.duration;
    return state.durOverride || 0;
  }

  /* 分片流是从 ?t= 截出来的，元素里的 currentTime 从 0 起算，
     对外一律换成「整集里的绝对位置」，进度条、续看、换清晰度才对得上 */
  function absTime(v) {
    if (!v) return 0;
    const cur = isFinite(v.currentTime) ? v.currentTime : 0;
    return state.remux ? state.remuxBase + cur : cur;
  }

  /* 页面里先播着，顺手把同一集装进内核（不弹窗、静音暂停）。
     切标签交接时直接露窗接着放，不用再等 loadfile+seek。
     注意：这个预热曾经是「页面播放没声音」的元凶 —— 内核一被叫起来就会占住
     音频输出，页面那一路直接被压成静音（画面照播）。所以现在默认关掉，
     只在切标签交接时按需 loadfile；多等一两秒换「页面音画都正常」是值的。 */
  let warmTimer = 0;
  let warmKey = '';
  const WARM_ON = false;
  function warmMpv(track, title, at) {
    clearInterval(warmTimer);
    warmKey = (track && (track.raw || track.url)) || '';
    if (!WARM_ON || !warmKey) return;
    const poke = () => {
      const v = $('video');
      if (state.mpvOn || !v || v.paused) return;
      const now = absTime(v);
      if (now < 3) return;
      fetch('/api/anime/mpv/warm', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: warmKey, title: title || '', start: Math.round(now)
        })
      }).catch(() => {});
    };
    setTimeout(poke, 2500);
    warmTimer = setInterval(poke, 15000);
  }
  function warmStop() { clearInterval(warmTimer); warmTimer = 0; }

  function stopPlayback() {
    warmStop();
    if (state.hls) { state.hls.destroy(); state.hls = null; }
    if (state.remux) {
      // 转封装的流是服务端 ffmpeg 一路推过来的，断掉 src 它才会收工
      const v = $('video');
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
      state.remux = false;
      state.remuxTrack = null;
    }
    $('video').pause();
    mpvStop();
  }

  function closePlayer() {
    // 退出播放前先把进度落到「继续看」，下次点同一集就从这儿接着放
    try {
      if (state.mpvOn && isFinite(state.mpvTime) && state.mpvTime > 0) hisPos(state.mpvTime);
      else {
        const v0 = $('video');
        if (v0) hisPos(absTime(v0));
      }
    } catch (e) {}
    stopPlayback();
    $('playerLayer').hidden = true;
    $('videoTip').textContent = '';
    closeMenus();
    $('ctrl').classList.remove('hide');
    try { if (state.viewing === 'home') renderHistory(); } catch (e) {}
  }

  /* ---------------- 自绘播控条 ---------------- */
  const RATES = [0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4, 5];
  const SKIP_KEY = 'anime.skip.v1';
  let ctrlTimer = 0;

  function fmtTime(s) {
    s = Number(s);
    if (!isFinite(s) || s < 0) s = 0;
    s = Math.floor(s);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const p2 = n => String(n).padStart(2, '0');
    return h ? `${h}:${p2(m)}:${p2(sec)}` : `${p2(m)}:${p2(sec)}`;
  }

  function setBar(el, ratio) {
    if (!el) return;
    const p = (Math.max(0, Math.min(1, Number(ratio) || 0)) * 100).toFixed(2) + '%';
    el.style.setProperty('--p', p);
  }

  function syncPlayIcon() {
    $('btnPlay').textContent = $('video').paused ? '▶' : '⏸';
  }

  function volState() {
    const v = $('video');
    return v.muted ? 0 : Math.max(0, Math.min(1, v.volume));
  }

  function syncVolIcon() {
    const v = $('video');
    const n = volState();
    const icon = (v.muted || n === 0) ? '🔇' : n < 0.5 ? '🔉' : '🔊';
    $('btnMute').textContent = icon;
    $('volNum').textContent = String(Math.round(n * 100));
    $('volFill').style.height = (n * 100).toFixed(1) + '%';
    $('volDot').style.bottom = (n * 100).toFixed(1) + '%';
    $('volIco').textContent = icon === '🔇' ? '🔇' : '🔊';
  }

  const MENUS = ['qMenu', 'rateMenu', 'setMenu', 'volPanel'];
  function closeMenus(keep) {
    MENUS.forEach(id => { if (id !== keep) $(id).hidden = true; });
  }

  function anyMenuOpen() {
    return MENUS.some(id => !$(id).hidden);
  }

  /* 页面内不做悬停折叠：页面里播着的时候播控条常驻，
     自动收起只发生在全屏（画面里没别的东西可点）。独立播放弹窗（mpv）的控制条另行设置。 */
  function showCtrl() {
    $('ctrl').classList.remove('hide');
    clearTimeout(ctrlTimer);
    ctrlTimer = setTimeout(() => {
      if (document.fullscreenElement && !$('video').paused && !anyMenuOpen()) {
        $('ctrl').classList.add('hide');
      }
    }, 2600);
  }

  function togglePlay() {
    const v = $('video');
    if (state.mpvOn) { mpvCtl('toggle'); showCtrl(); return; }
    if (v.paused) v.play().catch(() => {});
    else v.pause();
    syncPlayIcon();
    showCtrl();
  }

  function nextEpisode() {
    const d = state.detail;
    if (!d) return;
    const parts = (((d.plays || [])[state.line]) || {}).parts || [];
    const i = parts.indexOf(state.curPart);
    if (i < 0 || i + 1 >= parts.length) { toast('已经是最后一集了', 3000); return; }
    playFallback(parts, i + 1);
  }

  function rateText(r) {
    return r === 1 ? '1.0x' : r.toFixed(2) + 'x';
  }

  function buildRateMenu() {
    const cur = $('video').playbackRate || 1;
    $('rateMenu').innerHTML = RATES.map(r =>
      `<div class="pItem${Math.abs(r - cur) < 0.01 ? ' on' : ''}" data-rate="${r}">${rateText(r)}</div>`
    ).join('');
  }

  /* ---------------- 清晰度 ----------------
     档位全部保留（含 4K/H.265）：页面能解就在页面播，解不了就交客户端内核，
     都不行就明确告诉用户为什么，并退回下一档。 */
  const Q_KEY = 'anime.q.v1';

  function currentTrack() {
    const list = state.tracks || [];
    return list.find(x => x.name === state.curTrackName) || null;
  }

  function loadQ() {
    // 档位不再跨集/跨次记忆：规矩是「4K 优先，没 4K 才 1080P」，
    // 以前把手动切的 1080P 存进本地，结果每集都从 1080P 起播，4K 永远轮不到。
    try { localStorage.removeItem(Q_KEY); } catch (e) {}
    state.qWant = '';
    syncQBtn();
  }

  function qShort(name) {
    if (!name) return '清晰度';
    const m = /(\d{3,4})/.exec(name);
    return m ? m[1] + 'P' : name;
  }

  function syncQBtn() {
    const b = $('btnQ');
    if (!b) return;
    // 条上固定写「画质」，具体档位在展开的菜单里看
    b.textContent = '画质';
    b.classList.toggle('warn', !!(state.curTrackName && state.qWant && state.qWant !== state.curTrackName));
  }

  function buildQMenu() {
    const list = state.tracks || [];
    const m = $('qMenu');
    if (!list.length) {
      m.innerHTML = '<div class="pItem dim">这一集只有一条线路</div>';
      return;
    }
    const cur = state.curTrackName || state.qWant || '';
    let html = list.map(t => {
      const tag = trackIsHevc(t) ? '<span style="opacity:.5;font-size:11px"> · H.265</span>' : '';
      return `<div class="pItem${t.name === cur ? ' on' : ''}" data-q="${t.name}">${t.name}${tag}</div>`;
    }).join('');
    // 只有一档时说清原因，别让人以为按钮坏了
    if (list.length === 1) {
      html += `<div class="pItem dim">这一集的片源只有 ${list[0].name}</div>`;
    }
    // H.265 现在由服务端换壳、页面内硬解，换档不再弹窗也不再从头放
    if (list.some(trackIsHevc)) {
      html += '<div class="pItem dim">H.265 档在页面内硬解，换档接着当前进度</div>';
    }
    m.innerHTML = html;
  }

  function applyQuality(name) {
    const list = state.tracks || [];
    const idx = list.findIndex(t => t.name === name);
    if (idx < 0) return;
    // 换清晰度要接着看：把当前进度带上，别从头再来一遍
    const v = $('video');
    const at = state.mpvOn
      ? (isFinite(state.mpvTime) ? state.mpvTime : 0)
      : absTime(v);
    state.qWant = name;      // 只对当前这一集有效，换集自动回到 4K 优先
    const ordered = list.slice(idx).concat(list.slice(0, idx));
    playTracks(ordered, 0, at);
  }

  /* 跳过片头：每集只跳一次 */
  function loadSkip() {
    try {
      const o = JSON.parse(localStorage.getItem(SKIP_KEY) || '{}');
      state.skipOn = !!o.on;
      state.skipSec = Number(o.sec) > 0 ? Number(o.sec) : 90;
    } catch (e) {
      state.skipOn = false;
      state.skipSec = 90;
    }
    syncSkipUI();
  }

  function saveSkip() {
    try {
      localStorage.setItem(SKIP_KEY, JSON.stringify({ on: state.skipOn, sec: state.skipSec }));
    } catch (e) {}
    savePrefs({ skip: state.skipSec, autoskip: state.skipOn });
  }

  function syncSkipUI() {
    $('swSkip').dataset.on = state.skipOn ? '1' : '0';
    $('skipSec').textContent = String(state.skipSec);
    document.querySelectorAll('#setMenu .chip2[data-sec]').forEach(el => {
      el.classList.toggle('on', Number(el.dataset.sec) === state.skipSec);
    });
  }

  function skipIntroNow() {
    const v = $('video');
    const total = durOf(v);
    if (!(total > 0)) return;
    const t = Math.min(state.skipSec, Math.max(0, total - 10));
    if (state.remux) startRemuxSrc(t);
    else v.currentTime = t;
    $('timeNow').textContent = fmtTime(t);
    setBar($('progress'), t / total);
    state.skipped = true;
    showCtrl();
  }

  /* ---------------- 两条控制栏共用一份播放偏好 ----------------
     页面里这条 .ctrl 和独立弹窗那条 Tk 条读写同一个 /api/anime/mpv/settings：
     在哪边调音量、倍速、画面、片头跳过、自动连播，另一边切回来都得是同一个值。 */
  let prefsQ = [];
  function savePrefs(patch) {
    if (!patch) return;
    state.prefs = Object.assign(state.prefs || {}, patch);
    prefsQ.push(patch);
    if (prefsQ.length > 1) return;      // 连滚时只发最后一笔
    const send = () => {
      const body = {};
      prefsQ.forEach(x => Object.assign(body, x));
      prefsQ = [];
      fetch('/api/anime/mpv/settings', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      }).catch(() => {});
    };
    setTimeout(send, 140);
  }

  function applyPrefs(d) {
    if (!d) return;
    const v = $('video');
    if (isFinite(Number(d.vol))) {
      const n = Math.max(0, Math.min(100, Number(d.vol))) / 100;
      state.prefs = Object.assign(state.prefs || {}, { vol: Math.round(n * 100) });
      if (v) { v.muted = n === 0; v.volume = n; }
      syncVolIcon();
    }
    if (isFinite(Number(d.rate)) && Number(d.rate) > 0) {
      const r = Number(d.rate);
      state.prefs = Object.assign(state.prefs || {}, { rate: r });
      if (v) { try { v.playbackRate = r; } catch (e) {} }
      $('btnRate').textContent = r === 1 ? '倍速' : rateText(r);
    }
    if (d.fit === 'contain' || d.fit === 'cover') setFit(d.fit, true);
    if (typeof d.skip === 'number' && d.skip > 0) state.skipSec = Number(d.skip);
    if ('autoskip' in d) state.skipOn = !!d.autoskip;
    if ('autonext' in d) {
      state.autoNext = !!d.autonext;
      $('optAuto').classList.toggle('on', state.autoNext);
    }
    syncSkipUI();
  }

  async function loadPrefs() {
    let d = null;
    try { d = await api('/api/anime/mpv/settings'); } catch (e) { return null; }
    applyPrefs(d);
    return d;
  }

  /* 画面：适应 / 铺满（页面视频 + 独立窗口共用同一个口径） */
  function setFit(mode, quiet) {
    state.fit = mode;
    const v = $('video');
    if (v) v.style.objectFit = mode;
    $('fitContain').classList.toggle('on', mode === 'contain');
    $('fitCover').classList.toggle('on', mode === 'cover');
    if (quiet) return;
    if (state.mpvOn) mpvCtl('fit', mode);
    savePrefs({ fit: mode });
  }

  function initControls() {
    const v = $('video');
    const prog = $('progress');
    const wrap = $('videoWrap');

    v.addEventListener('loadedmetadata', () => {
      $('timeAll').textContent = fmtTime(durOf(v));
      syncPlayIcon();
      setBar(prog, 0);
      prog.value = '0';
      $('timeNow').textContent = '00:00';
      // 换源会把倍速打回 1.0，这里按共用偏好再上一次，别让「1.25x」只是按钮上写着
      const pr = Number((state.prefs && state.prefs.rate) || 0);
      if (pr > 0) {
        try { v.playbackRate = pr; } catch (e) {}
        $('btnRate').textContent = pr === 1 ? '倍速' : rateText(pr);
      }
      if (state.prefs && isFinite(Number(state.prefs.vol))) {
        const pn = Math.max(0, Math.min(100, Number(state.prefs.vol))) / 100;
        v.muted = pn === 0;
        v.volume = pn;
        syncVolIcon();
      }
      // 自动跳过片头：每集起播时只跳一次
      const total0 = durOf(v);
      if (state.skipOn && !state.skipped && state.skipSec > 0 &&
          total0 > state.skipSec + 10) {
        if (state.remux) startRemuxSrc(state.skipSec);
        else v.currentTime = state.skipSec;
        state.skipped = true;
        toast('已跳过片头 ' + state.skipSec + ' 秒', 2600);
      }
    });
    v.addEventListener('timeupdate', () => {
      const now = absTime(v);
      $('timeNow').textContent = fmtTime(now);
      if (state.seeking) return;
      const total = durOf(v);
      if (total > 0) {
        const r = Math.min(1, now / total);
        setBar(prog, r);
        prog.value = String(Math.round(r * 1000));
      }
    });
    v.addEventListener('play', () => { syncPlayIcon(); showCtrl(); notifyParent('anime-video-play'); });
    v.addEventListener('pause', () => { syncPlayIcon(); showCtrl(); notifyParent('anime-video-pause'); hisPos(absTime(v)); });
    v.addEventListener('click', togglePlay);
    v.addEventListener('volumechange', syncVolIcon);

    prog.addEventListener('input', () => {
      const total = durOf(v);
      if (!(total > 0)) return;
      state.seeking = true;
      const r = Number(prog.value) / 1000;
      $('timeNow').textContent = fmtTime(r * total);
      setBar(prog, r);
    });
    prog.addEventListener('change', () => {
      state.seeking = false;
      if (state.mpvOn) {
        const dur = state.mpvDur || 0;
        if (dur > 0) mpvCtl('seek', Number(prog.value) / 1000 * dur);
        return;
      }
      const total = durOf(v);
      if (total > 0) {
        const at = Number(prog.value) / 1000 * total;
        if (state.remux) startRemuxSrc(at);
        else v.currentTime = at;
      }
    });

    $('btnPlay').addEventListener('click', togglePlay);
    $('btnNext').addEventListener('click', nextEpisode);

    /* 清晰度：进度条之后、倍速之前 */
    $('btnQ').addEventListener('click', (e) => {
      e.stopPropagation();
      const m = $('qMenu');
      const open = m.hidden;
      closeMenus(open ? 'qMenu' : '');
      if (open) buildQMenu();
      m.hidden = !open;
      showCtrl();
    });
    $('qMenu').addEventListener('click', (e) => {
      e.stopPropagation();
      const it = e.target.closest('.pItem');
      if (!it || !it.dataset.q) return;
      $('qMenu').hidden = true;
      applyQuality(it.dataset.q);
      showCtrl();
    });
    $('btnRate').addEventListener('click', (e) => {
      e.stopPropagation();
      const m = $('rateMenu');
      const open = m.hidden;
      closeMenus(open ? 'rateMenu' : '');
      if (open) buildRateMenu();
      m.hidden = !open;
      showCtrl();
    });
    $('rateMenu').addEventListener('click', (e) => {
      e.stopPropagation();
      const it = e.target.closest('.pItem');
      if (!it) return;
      const r = Number(it.dataset.rate);
      v.playbackRate = r;
      if (state.mpvOn) mpvCtl('rate', r);
      savePrefs({ rate: r });
      $('btnRate').textContent = r === 1 ? '倍速' : rateText(r);
      $('rateMenu').hidden = true;
      showCtrl();
    });

    /* 音量：点图标弹出竖排滑条 */
    $('btnMute').addEventListener('click', (e) => {
      e.stopPropagation();
      const p = $('volPanel');
      const open = p.hidden;
      closeMenus(open ? 'volPanel' : '');
      p.hidden = !open;
      showCtrl();
    });
    let volDrag = false;
    let volSentAt = 0;
    function volAt(ev) {
      const box = $('volTrack').getBoundingClientRect();
      const r = 1 - (ev.clientY - box.top) / box.height;
      const n = Math.max(0, Math.min(1, r));
      v.muted = n === 0;
      v.volume = n;
      syncVolIcon();
      savePrefs({ vol: Math.round(n * 100) });
      // 拖动时别把命令灌爆队列，90ms 内只认一次
      if (state.mpvOn && Date.now() - volSentAt > 90) {
        volSentAt = Date.now();
        mpvCtl('volume', Math.round(n * 100));
      }
    }
    $('volTrack').addEventListener('mousedown', (e) => {
      e.stopPropagation();
      volDrag = true;
      volAt(e);
      e.preventDefault();
    });
    document.addEventListener('mousemove', (e) => { if (volDrag) volAt(e); });
    document.addEventListener('mouseup', () => { volDrag = false; });
    $('volPanel').addEventListener('click', (e) => e.stopPropagation());

    /* 滚轮调音量：音量面板里滚、画面里滚都生效 */
    function volDelta(dy) {
      const n = Math.max(0, Math.min(1, volState() + (dy > 0 ? -0.05 : 0.05)));
      v.muted = n === 0;
      v.volume = n;
      syncVolIcon();
      showCtrl();
      savePrefs({ vol: Math.round(n * 100) });
      if (state.mpvOn && Date.now() - volSentAt > 90) {
        volSentAt = Date.now();
        mpvCtl('volume', Math.round(n * 100));
      }
    }
    $('volPanel').addEventListener('wheel', (e) => {
      e.preventDefault();
      e.stopPropagation();
      volDelta(e.deltaY);
    }, { passive: false });
    wrap.addEventListener('wheel', (e) => {
      e.preventDefault();
      volDelta(e.deltaY);
    }, { passive: false });

    /* 全屏 */
    $('btnFull').addEventListener('click', () => {
      if (document.fullscreenElement) { document.exitFullscreen().catch(() => {}); return; }
      if (wrap.requestFullscreen) wrap.requestFullscreen().catch(() => {});
    });
    document.addEventListener('fullscreenchange', showCtrl);

    /* 视频增强 */
    /* 画面：适应 / 铺满 */
    $('fitContain').addEventListener('click', (e) => { e.stopPropagation(); setFit('contain'); });
    $('fitCover').addEventListener('click', (e) => { e.stopPropagation(); setFit('cover'); });

    /* 设置面板：跳过片头 + 播放设置 */
    $('btnGear').addEventListener('click', (e) => {
      e.stopPropagation();
      const m = $('setMenu');
      const open = m.hidden;
      closeMenus(open ? 'setMenu' : '');
      if (open) loadPrefs().catch(() => {});   // 弹窗那边刚改过，打开就走一遍服务端
      m.hidden = !open;
      showCtrl();
    });
    $('setMenu').addEventListener('click', (e) => e.stopPropagation());

    $('swSkip').addEventListener('click', (e) => {
      e.stopPropagation();
      state.skipOn = !state.skipOn;
      saveSkip();
      syncSkipUI();
      showCtrl();
    });
    $('skipMinus').addEventListener('click', (e) => {
      e.stopPropagation();
      state.skipSec = Math.max(5, state.skipSec - 5);
      saveSkip();
      syncSkipUI();
    });
    $('skipPlus').addEventListener('click', (e) => {
      e.stopPropagation();
      state.skipSec = Math.min(300, state.skipSec + 5);
      saveSkip();
      syncSkipUI();
    });
    $('skipNow').addEventListener('click', (e) => {
      e.stopPropagation();
      skipIntroNow();
    });
    document.querySelectorAll('#setMenu .chip2[data-sec]').forEach(el => {
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        state.skipSec = Number(el.dataset.sec);
        saveSkip();
        syncSkipUI();
      });
    });

    $('optAuto').addEventListener('click', (e) => {
      e.stopPropagation();
      state.autoNext = !state.autoNext;
      $('optAuto').classList.toggle('on', state.autoNext);
      savePrefs({ autonext: state.autoNext });
      showCtrl();
    });

    v.addEventListener('ended', () => {
      hisPos(0);
      if (state.autoNext) nextEpisode();
    });

    /* 鼠标移开自动收回下拉面板 */
    function autoRetract(menuId, btnId) {
      const menu = $(menuId);
      const btn = $(btnId);
      let t = 0;
      const cancel = () => { clearTimeout(t); t = 0; };
      const arm = () => {
        cancel();
        t = setTimeout(() => { if (!volDrag) menu.hidden = true; }, 420);
      };
      [btn, menu].forEach(el => {
        el.addEventListener('mouseenter', cancel);
        el.addEventListener('mouseleave', arm);
      });
    }
    autoRetract('qMenu', 'btnQ');
    autoRetract('rateMenu', 'btnRate');
    autoRetract('setMenu', 'btnGear');
    autoRetract('volPanel', 'btnMute');

    wrap.addEventListener('mousemove', showCtrl);
    wrap.addEventListener('mouseleave', () => {
      if (document.fullscreenElement && !v.paused && !anyMenuOpen()) {
        $('ctrl').classList.add('hide');
      }
    });
    wrap.addEventListener('click', (e) => {
      if (e.target.closest('.ctrl')) return;
      closeMenus();
    }, true);
    wrap.addEventListener('dblclick', (e) => {
      if (e.target.closest('.ctrl')) return;
      $('btnFull').click();
    });

    try {
      localStorage.removeItem('anime.q.v1');
    } catch (err) {}
    loadSkip();
    syncVolIcon();
    setFit(state.fit);
    $('optAuto').classList.toggle('on', state.autoNext);
    $('btnRate').textContent = '倍速';
  }

  /* ---------------- 事件 ---------------- */
  document.addEventListener('click', (e) => {
    const si = e.target.closest('#sideNav .sideItem');
    if (si) {
      if (si.classList.contains('off')) return;
      const nav = si.dataset.nav;
      if (nav === 'home') {
        $('q').value = '';
        loadHome().catch(err => toast(err.message));
        return;
      }
      if (nav === 'fav') {
        $('q').value = '';
        loadFav();
        return;
      }
      state.channel = Number(si.dataset.cid);
      state.channelName = nav;
      state.key = '';
      $('q').value = '';
      loadList(true).catch(err => toast(err.message));
      return;
    }

    const star = e.target.closest('.favStar');
    if (star) {
      const arr = favGet().filter(x => String(x.id) !== String(star.dataset.unfav));
      favSave(arr);
      if (state.viewing === 'fav') loadFav();
      return;
    }

    const del = e.target.closest('.hisDel');
    if (del) {
      hisSave(hisGet().filter(x => String(x.id) !== String(del.dataset.del)));
      renderHistory();
      return;
    }
    const his = e.target.closest('.hisCard');
    if (his) {
      playDirect(his.dataset.id);
      return;
    }
    const card = e.target.closest('.card');
    if (card) {
      playDirect(card.dataset.id);
      return;
    }
    const chip = e.target.closest('.chip');
    if (chip && chip.dataset.sort) {
      state.sort = chip.dataset.sort;
      loadList(true).catch(err => toast(err.message));
      return;
    }
    const ep = e.target.closest('.ep');
    if (ep) {
      const parts = ((state.detail && (state.detail.plays || [])[state.line]) || {}).parts || [];
      const idx = parts.indexOf(ep.dataset.part);
      playFallback(parts, idx >= 0 ? idx : 0);
      return;
    }
  });

  $('btnHome').addEventListener('click', () => {
    $('q').value = '';
    loadHome().catch(err => toast(err.message));
  });

  $('btnClearHis').addEventListener('click', () => {
    localStorage.removeItem(HIS_KEY);
    renderHistory();
  });

  $('btnSearch').addEventListener('click', doSearch);
  $('q').addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });
  function doSearch() {
    const k = $('q').value.trim();
    if (!k) { loadHome().catch(() => {}); return; }
    state.key = k;
    state.channel = 0;
    state.channelName = '全部';
    loadList(true).catch(err => toast('搜索失败：' + err.message));
  }

  $('btnMore').addEventListener('click', () => {
    state.page += 1;
    loadList(false).catch(err => toast(err.message));
  });

  $('piDescBtn').addEventListener('click', () => {
    const box = $('piDesc');
    box.hidden = !box.hidden;
    $('piDescBtn').textContent = box.hidden ? '简介 ›' : '收起 ⌃';
  });

  $('piFav').addEventListener('click', () => {
    if (state.detail) favToggle(state.detail);
  });

  $('epOrder').addEventListener('click', () => {
    state.order *= -1;
    $('epOrder').textContent = state.order < 0 ? '⇅ 正序' : '⇅ 倒序';
    const parts = ((state.detail && (state.detail.plays || [])[state.line]) || {}).parts || [];
    renderEpGrid(parts, state.curPart);
  });

  $('playerBack').addEventListener('click', closePlayer);

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!$('playerLayer').hidden) closePlayer();
  });

  // 外层切到别的板块时暂停，别在后台继续出声音
  window.addEventListener('message', (e) => {
    if (e.data === 'anime-pause') {
      const v = $('video');
      if (v && !v.paused) v.pause();
    }
  });

  /* ---------------- 启动 ---------------- */
  /* ---------------- 和主页面互斥：听音乐时视频停，看片时音乐停 ---------------- */
  function notifyParent(type) {
    try {
      if (window.parent && window.parent !== window) window.parent.postMessage({ zc: type }, '*');
    } catch (e) {}
  }

  function pauseVideoOnly() {
    if (state.mpvOn) { mpvCtl('pause'); $('btnPlay').textContent = '▶'; return; }
    const v = $('video');
    if (!v.paused && v.currentTime > 0) v.pause();
  }

  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (d === 'anime-detach') { state.tabDetached = true; detachToMpv(); return; }     // 切走标签：交给独立窗口接着放
    if (d === 'anime-reattach') { state.tabDetached = false; reattachFromMpv(); return; } // 切回来：搬回页面里播
    if (d === 'anime-pause') { pauseVideoOnly(); return; }   // 音乐起播等：就地按停
    if (d && d.zc === 'anime-search') {           // 顶栏搜索：填进本页搜索框并开搜
      const qi = $('q');
      if (qi) { qi.value = String(d.q || ''); }
      try { doSearch(); } catch (e) {}
      return;
    }
    if (d && d.zc === 'anime-continue') {
      // 助手说「继续看 XX」：先按名字翻「继续看」记录，有就直接续播到上次那一集那一秒；
      // 没记录才退回搜索，让用户自己挑。
      const q = String(d.q || '').trim();
      const arr = hisGet();
      const hit = q ? arr.find(x => (x.name || '').indexOf(q) >= 0) : arr[0];
      if (hit && hit.id) {
        try { playDirect(hit.id); } catch (e) {}
        return;
      }
      const qi = $('q');
      if (qi) qi.value = q;
      try { doSearch(); } catch (e) {}
      return;
    }
    if (!d || d.zc !== 'music-play') return;
    pauseVideoOnly();
  });

  initControls();
  loadQ();
  loadPrefs().catch(() => {});
  /* 每 8 秒把进度写进「继续看」：页面里播和弹窗里播都记着，
     下次点同一集从这儿接着放 */
  setInterval(() => {
    try {
      if ($('playerLayer').hidden) return;
      if (state.mpvOn) {
        if (isFinite(state.mpvTime) && state.mpvTime > 0) hisPos(state.mpvTime);
        return;
      }
      const v = $('video');
      if (v && !v.paused && absTime(v) > 0) hisPos(absTime(v));
    } catch (e) {}
  }, 8000);
  mpvCap();
  renderHistory();
  loadHome().catch(err => {
    toast('加载失败：' + err.message, 8000);
  });
})();
