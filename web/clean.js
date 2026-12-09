/* 清理板块前端：DupFinder 形态
   左：扫描位置 / 扫描范围 / 相似图片检测 / 本次扫描
   中：全部·完全相同·相似图片 + 搜索 + 组列表
   右：整组保留规则 + 组内文件网格（逐张 保留/删除）+ 拖框批量标记
   底：全局已标记 → 移动到 / 永久删除 / 移入回收站 */
(function () {
  const ST = {
    info: null,
    drives: [],
    scope: 'disk',
    folders: [],
    tab: 'all',
    q: '',
    groups: [],
    sel: -1,
    running: false,
    timer: 0,
    counts: { all: 0, exact: 0, similar: 0 },
    finfo: {},             // 文件夹 -> {files, images}
    page: {},              // 组 id -> 右栏当前页
    mark: {},              // gid -> [path] 手动/默认标记
    bound: false,
  };
  const $ = (id) => document.getElementById(id);
  const SET_KEY = 'zc_clean_prefs';

  function fmtSize(n) {
    n = +n || 0;
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return Math.round(n / 1024) + ' KB';
    return n + ' B';
  }
  function fmtNum(n) { return (n || 0).toLocaleString('en-US'); }
  function base(p) { return String(p || '').replace(/\\/g, '/').split('/').pop(); }
  function stamp(ts) {
    const d = new Date((ts || 0) * 1000);
    const z = (n) => (n < 10 ? '0' + n : '' + n);
    return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`;
  }
  function dir(p) { return String(p || '').replace(/\\/g, '/').replace(/\/[^/]*$/, ''); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function toast(msg, ms) {
    if (typeof window.toast === 'function') return window.toast(msg, ms || 3000);
    console.log(msg);
  }
  function jf(url, opt) {
    if (typeof window.jfetch === 'function') return window.jfetch(url, opt);
    return fetch(url, Object.assign({ credentials: 'same-origin' }, opt || {}))
      .then((r) => { if (!r.ok) throw new Error(r.statusText); return r.json(); });
  }

  /* ------------------------------------------------ 本地设置 */
  function loadPrefs() {
    try {
      const d = JSON.parse(localStorage.getItem(SET_KEY) || '{}');
      if (d.scope === 'disk' || d.scope === 'folder') ST.scope = d.scope;
      if (Array.isArray(d.folders)) ST.folders = d.folders;
      if (d.rule) $('clRule').value = d.rule;
      if (typeof d.minSize === 'number') $('clMinSize').value = d.minSize;
      if (typeof d.threshold === 'number') {
        $('clThr').value = d.threshold;
        $('clThrVal').textContent = d.threshold + ' / 64';
      }
      if (typeof d.dhash === 'boolean') $('clDhash').checked = d.dhash;
      if (typeof d.skipSys === 'boolean') $('clSkipSys').checked = d.skipSys;
      if (Array.isArray(d.types)) {
        $('clTypes').querySelectorAll('input[data-type]')
          .forEach((i) => { i.checked = d.types.indexOf(i.dataset.type) >= 0; });
      }
      if (Array.isArray(d.drives)) ST.prefDrives = d.drives;
    } catch (e) {}
  }
  function savePrefs() {
    try {
      const types = [...$('clTypes').querySelectorAll('input[data-type]')]
        .filter((i) => i.checked).map((i) => i.dataset.type);
      localStorage.setItem(SET_KEY, JSON.stringify({
        scope: ST.scope, folders: ST.folders, rule: $('clRule').value,
        minSize: +$('clMinSize').value || 0, threshold: +$('clThr').value,
        dhash: $('clDhash').checked, skipSys: $('clSkipSys').checked,
        types, drives: checkedDrives(),
      }));
    } catch (e) {}
  }

  /* ------------------------------------------------ 左栏 */
  function renderDrives() {
    const box = $('clDrives');
    const prefs = ST.prefDrives;
    box.innerHTML = ST.drives.map((d) => {
      const on = prefs ? prefs.indexOf(d.drive) >= 0 : true;
      return `<label class="clDrive">
        <input type="checkbox" data-drive="${esc(d.drive)}"${on ? ' checked' : ''}>
        <span class="clDriveName">${esc(d.drive)} <i>${esc(d.label)}</i></span>
        <span class="clDriveSize">${fmtNum(d.total_gb)} GB</span>
      </label>`;
    }).join('') || '<div class="clHint">没找到磁盘</div>';
    ST.prefDrives = null;
  }
  function checkedDrives() {
    return [...$('clDrives').querySelectorAll('input[data-drive]')]
      .filter((i) => i.checked).map((i) => i.dataset.drive);
  }
  function renderFolders() {
    const box = $('clFolders');
    box.innerHTML = ST.folders.map((f, i) => {
      const n = ST.finfo[f];
      const badge = n ? `<i class="clFCount">${fmtNum(n.images)} 图 / ${fmtNum(n.files)} 文件</i>` : '';
      return `<div class="clFolderRow" title="${esc(f)}">
         <span>${esc(f)}</span>${badge}<button data-rm="${i}" type="button">✕</button>
       </div>`;
    }).join('') || '<div class="clHint">还没加文件夹 · 点「选」挑一个，或直接粘完整路径</div>';
  }
  function applyScope() {
    const disk = ST.scope === 'disk';
    $('clDrives').hidden = !disk;
    $('clFolders').hidden = disk;
    $('clAddRow').hidden = disk;
    $('clDriveBtns').hidden = !disk;
    $('clDriveHint').hidden = !disk;
    [...$('clScopeSeg').querySelectorAll('[data-scope]')]
      .forEach((b) => b.classList.toggle('on', b.dataset.scope === ST.scope));
  }
  function syncThreshold() {
    const v = +$('clThr').value;
    $('clThrVal').textContent = v + ' / 64';
    $('clThrHint').textContent = v <= 8
      ? '越大越宽松：8 抓改尺寸 / 重压缩，12 连裁剪也能命中'
      : (v <= 12 ? '比较宽松：能抓轻微裁剪，但同人多视角的图也可能被并进来'
        : '很宽松：不同角度/构图的同人物图会被并进来，删之前一定逐张看');
  }

  /* ------------------------------------------------ 加文件夹 */
  function normPath(v) {
    let s = String(v == null ? '' : v).trim()
      .replace(/：/g, ':').replace(/／/g, '/').replace(/＼/g, '\\')
      .replace(/＂/g, '"').replace(/\u200b/g, '').replace(/\u3000/g, ' ');
    s = s.replace(/^["'\s]+|["'\s]+$/g, '');
    s = s.replace(/\//g, '\\').replace(/\\\\+/g, '\\');
    if (/^[a-zA-Z]:$/.test(s)) s += '\\';
    if (/^[a-zA-Z]:\\/.test(s)) s = s[0].toUpperCase() + s.slice(1);
    while (s.length > 3 && s.endsWith('\\')) s = s.slice(0, -1);
    return s;
  }

  async function addFolder(raw) {
    const p = normPath(raw);
    if (!p) return toast('先填文件夹路径，或点「选」挑一个');
    if (!/^[A-Za-z]:\\./.test(p)) return toast('要填完整路径，例如 D:\\素材\\临时', 4000);
    if (ST.folders.indexOf(p) >= 0) return toast('已经加过这个文件夹：' + p);
    let d = null;
    try {
      d = await jf('/api/clean/probe', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: p }),
      });
    } catch (e) { d = null; }
    if (d && d.exists === false) {
      const up = (d.parent_exists && d.dirname) ? '（上一层 ' + d.dirname + ' 是存在的）' : '';
      return toast('这个路径不存在：' + p + up, 5000);
    }
    ST.folders.push(p);
    if (d && d.exists) ST.finfo[p] = { files: d.files || 0, images: d.images || 0, partial: !!d.partial };
    $('clFolderInput').value = '';
    renderFolders();
    savePrefs();
    if (d && d.exists) toast(p + '：' + fmtNum(d.images) + ' 张图 / ' + fmtNum(d.files) +
      ' 个文件' + (d.partial ? '（只数了前 3 秒）' : ''), 3500);
    else if (!d) toast('已加入（暂时没法核实里面有多少文件）', 3000);
  }

  /* 选文件夹弹窗：点进去逐层挑，省得手打路径 */
  let pickState = null;
  function closePicker() { const b = $('clPick'); if (b) b.hidden = true; }
  async function loadPick(p) {
    try {
      const d = await jf('/api/clean/ls?p=' + encodeURIComponent(p || ''));
      pickState = d;
      $('clPickPath').textContent = d.path || '我的电脑';
      $('clPickUp').disabled = !d.parent;
      const rows = [];
      if (!d.path) {
        rows.push(...(d.drives || []).map((x) =>
          `<div class="clPickRow" data-p="${esc(x.path)}"><b>${esc(x.name)}</b></div>`));
      }
      rows.push(...(d.dirs || []).map((x) =>
        `<div class="clPickRow" data-p="${esc(x.path)}">${esc(x.name)}</div>`));
      if (!(d.dirs || []).length && d.path) rows.push('<div class="clHint">这里没有子文件夹</div>');
      $('clPickList').innerHTML = rows.join('');
    } catch (e) {
      if (p) {
        const up = p.replace(/\\[^\\]+$/, '');
        if (up && up !== p) { loadPick(up.length <= 2 ? up + '\\' : up); return; }
      }
      toast('读不了这个目录：' + (e && e.message ? e.message : e), 4000);
    }
  }
  function openPicker(start) {
    let box = $('clPick');
    if (!box) {
      box = document.createElement('div');
      box.id = 'clPick';
      box.className = 'clPickMask';
      box.innerHTML = `<div class="clPickWin">
          <div class="clPickHead"><span id="clPickPath"></span><button id="clPickClose" type="button">✕</button></div>
          <div class="clPickBody" id="clPickList"></div>
          <div class="clPickFoot">
            <button id="clPickUp" type="button">上一层</button>
            <button id="clPickOk" type="button" class="primary">就选这个文件夹</button>
          </div>
        </div>`;
      document.body.appendChild(box);
      box.addEventListener('click', (e) => { if (e.target === box) closePicker(); });
      $('clPickClose').addEventListener('click', closePicker);
      $('clPickUp').addEventListener('click', () => {
        if (pickState && pickState.parent) loadPick(pickState.parent);
      });
      $('clPickOk').addEventListener('click', () => {
        const p = pickState && pickState.path;
        closePicker();
        if (p) addFolder(p);
      });
      $('clPickList').addEventListener('click', (e) => {
        const row = e.target.closest('[data-p]');
        if (row) loadPick(row.dataset.p);
      });
    }
    box.hidden = false;
    loadPick(start || '');
  }

  /* ------------------------------------------------ 扫描 */
  function params() {
    const types = [...$('clTypes').querySelectorAll('input[data-type]')]
      .filter((i) => i.checked).map((i) => i.dataset.type);
    return {
      scope: ST.scope,
      drives: ST.scope === 'disk' ? checkedDrives() : [],
      folders: ST.scope === 'folder' ? ST.folders.slice() : [],
      min_size: (+$('clMinSize').value || 0) * 1024,
      types,
      skip_system: $('clSkipSys').checked,
      dhash: $('clDhash').checked,
      threshold: +$('clThr').value,
      rule: $('clRule').value,
    };
  }

  async function startScan() {
    if (ST.running) { cancelScan(); return; }
    const p = params();
    if (p.scope === 'disk' && !p.drives.length) return toast('先勾一个磁盘');
    if (p.scope === 'folder' && !p.folders.length) return toast('先加一个文件夹');
    savePrefs();
    setRunning(true);
    ST.groups = [];
    ST.mark = {};
    ST.sel = -1;
    $('clGroups').innerHTML = '';
    renderGroups();
    renderRight();
    $('clMidFoot').textContent = '正在遍历目录…';
    try {
      await jf('/api/clean/scan', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(p),
      });
      toast('开扫：' + (p.scope === 'disk' ? p.drives.join(' / ') : p.folders.length + ' 个文件夹'), 2500);
      tick();
    } catch (e) {
      setRunning(false);
      toast('扫描没启动：' + e.message, 4000);
    }
  }
  async function cancelScan() {
    try { await jf('/api/clean/cancel', { method: 'POST' }); } catch (e) {}
    $('clMidFoot').textContent = '正在停止…';
  }
  function setRunning(on) {
    ST.running = on;
    const b = $('clScan');
    b.textContent = on ? '停止扫描' : '开始扫描';
    b.classList.toggle('stop', on);
  }
  function tick() { clearTimeout(ST.timer); ST.timer = setTimeout(poll, 600); }

  async function poll() {
    let d;
    try { d = await jf('/api/clean/status?limit=0'); }
    catch (e) { setRunning(false); return; }
    ST.counts = d.counts || ST.counts;
    if (d.state === 'error') {
      setRunning(false);
      $('clMidFoot').textContent = '扫描出错：' + (d.err || '未知');
      $('clBar').style.width = '0%';
      return;
    }
    $('clBar').style.width = (d.progress || 0) + '%';
    const walking = d.state === 'running' && d.phase === 'walking';
    $('clBar').classList.toggle('indet', walking);
    renderStats(d);
    if (d.state === 'running') {
      const phase = { walking: '正在遍历目录', exact: '正在比对内容', similar: '正在比对图片' }[d.phase] || '扫描中';
      $('clMidFoot').textContent = `${phase}… ${fmtNum(d.total)} 个文件 · ${d.elapsed}s`;
      tick();
      return;
    }
    setRunning(false);
    ST.groups = d.groups || [];
    ST.counts = d.counts || { all: 0, exact: 0, similar: 0 };
    ST.mark = {};
    ST.sel = -1;
    $('clBar').style.width = '100%';
    renderStats(d);
    renderTabs();
    renderGroups();
    renderRight();
    $('clMidFoot').textContent = d.at
      ? `本次扫描结果 · ${fmtNum(d.total)} 个文件 · ${fmtNum(d.counts.all || 0)} 组 · ${d.at}`
      : ((d.counts && d.counts.all) ? '本次扫描结果（上次没扫完）' : '已停止：没扫完，也没有结果');
    setTimeout(() => { $('clBar').style.width = '0%'; }, 800);
  }

  function renderStats(d) {
    $('stScanned').textContent = fmtNum(d.total || 0);
    $('stGroups').textContent = fmtNum((d.counts && d.counts.all) || 0);
    $('stReclaim').textContent = fmtSize(d.reclaim || 0);
    $('clCntAll').textContent = fmtNum((d.counts && d.counts.all) || 0);
    $('clCntExact').textContent = fmtNum((d.counts && d.counts.exact) || 0);
    $('clCntSimilar').textContent = fmtNum((d.counts && d.counts.similar) || 0);
  }

  /* ------------------------------------------------ 中栏 */
  function renderTabs() {
    [...$('clTabs').querySelectorAll('[data-tab]')]
      .forEach((b) => b.classList.toggle('on', b.dataset.tab === ST.tab));
  }

  function visibleGroups() {
    return ST.groups.filter((g) => {
      if (ST.tab !== 'all' && g.kind !== ST.tab) return false;
      if (!ST.q) return true;
      const q = ST.q.toLowerCase();
      return g.files.some((f) => f.p.toLowerCase().indexOf(q) >= 0);
    });
  }

  const PAGE = 60;                  // 右栏每页 60 张：一组上万份也不会卡死

  function marksOf(g) {
    if (!g) return [];
    if (ST.mark[g.id]) return ST.mark[g.id];
    if (!g._dm) g._dm = g.files.filter((f) => f.p !== g.keep).map((f) => f.p);
    return g._dm;
  }
  function setMarks(g, paths) {
    if (!g) return;
    ST.mark[g.id] = paths.slice();
    renderGroups();
    renderRight();
  }

  function renderGroups() {
    const box = $('clGroups');
    const list = visibleGroups();
    if (!list.length) {
      box.innerHTML = '<div class="clEmpty2">' + (ST.groups.length
        ? '这个筛选下没有重复组' : '还没有结果，左边选好扫描位置后点「开始扫描」') + '</div>';
      return;
    }
    const html = list.map((g) => {
      const idx = ST.groups.indexOf(g);
      const marked = marksOf(g).length;
      const typeLabel = g.typeLabel || typeName(g.type);
      return `<div class="clGroup${idx === ST.sel ? ' on' : ''}" data-g="${idx}">
        <div class="clGIcon${g.kind === 'similar' ? ' sim' : ''}">${g.kind === 'similar' ? '≈' : '同'}</div>
        <div class="clGMid">
          <div class="clGTop"><span class="num">${g.files.length} 个文件</span>
            ${marked ? `<span class="badge">${marked} 待删</span>` : '<span class="badge" style="background:#1d3324;color:#8fcf9d;border-color:#3f6b48">全保留</span>'}</div>
          <div class="clGType">${esc(typeLabel)} · ${g.kind === 'similar' ? '画面相似' : '字节完全相同'}</div>
        </div>
        <div class="clGRight"><div class="clGSize">${fmtSize(g.size)}</div>
          <div class="clGFree">可释放</div></div>
      </div>`;
    }).join('');
    box.innerHTML = html;
  }

  function typeName(k) {
    return ({ image: '图片', video: '视频', doc: '文档', audio: '音频',
      archive: '压缩包', other: '其他' })[k] || '其他';
  }

  /* ------------------------------------------------ 右栏 */
  function renderRight() {
    const g = ST.groups[ST.sel];
    if (!g) {
      $('clHeadTitle').textContent = '重复组';
      $('clHeadSub').textContent = '';
      $('clHeadMeta').textContent = '选左边一组开始';
      $('clGrpInfo').textContent = '本组 —';
      $('clDelGroup').disabled = true;
      $('clDelGroup').textContent = '删除本组 0 个';
      $('clFiles').innerHTML = '<div class="clEmpty2">点左边任意一组，这里列出它的每一份。</div>';
      renderMarkBar();
      return;
    }
    const marked = marksOf(g);
    const markedSet = new Set(marked);
    let markSize = 0;
    g.files.forEach((f) => { if (markedSet.has(f.p)) markSize += (f.size || 0); });
    const idxInList = visibleGroups().indexOf(g);
    $('clHeadTitle').textContent = `重复组 #${idxInList >= 0 ? idxInList + 1 : ST.sel + 1}`;
    $('clHeadSub').textContent = `· ${g.files.length} 个文件`;
    $('clHeadMeta').textContent =
      `${typeName(g.type)} · ${g.kind === 'similar' ? '画面相似' : '字节完全相同'} · 可释放 ${fmtSize(g.reclaim)} · 已标记 ${marked.length} 个`;
    $('clGrpInfo').innerHTML = `本组 ${g.files.length} 个 · 已标 <b>${marked.length}</b> 个待删（${fmtSize(markSize)}）`;
    const btn = $('clDelGroup');
    btn.disabled = !marked.length;
    btn.textContent = `删除本组 ${marked.length} 个`;

    const total = g.files.length;
    const pages = Math.max(1, Math.ceil(total / PAGE));
    let pg = ST.page[g.id] || 0;
    if (pg > pages - 1) pg = pages - 1;
    if (pg < 0) pg = 0;
    ST.page[g.id] = pg;
    const slice = g.files.slice(pg * PAGE, pg * PAGE + PAGE);

    const files = slice.map((f) => {
      const isKeep = f.p === g.keep;
      const isMark = markedSet.has(f.p);
      const canThumb = f.type === 'image' || f.type === 'video';
      const thumb = canThumb
        ? `<img data-src="/api/clean/thumb?p=${encodeURIComponent(f.p)}" alt="" draggable="false"
             onerror="this.parentNode.classList.add('nothumb');this.remove()">`
        : `<span class="glyph">${esc((base(f.p).split('.').pop() || '?').toUpperCase().slice(0, 4))}</span>`;
      const vidTag = f.type === 'video' ? '<span class="kindTag">视频</span>' : '';
      const badge = isMark ? '<span class="clBadge">待删</span>'
        : (isKeep ? '<span class="clBadge keep">保留</span>' : '');
      const where = f.in_lib ? '<span class="lib">储存路径</span>'
        : (f.in_db ? '<span class="db">库里素材</span>' : '');
      return `<div class="clFile${isKeep ? ' keep' : ''}${isMark ? ' mark' : ''}" data-f="${esc(f.p)}" data-t="${esc(f.type || '')}" data-s="${f.size || 0}">
        <div class="clThumbWrap" title="点开看大图${f.type === 'video' ? '/播放视频' : ''}">${thumb}${vidTag}${badge}</div>
        <div class="clFileBtns">
          <button type="button" class="${isKeep ? 'on' : ''}" data-act="keep">✓ 保留</button>
          <button type="button" class="del${isMark ? ' on' : ''}" data-act="mark">✕ 删除</button>
        </div>
        <div class="clFileBody">
          <div class="clFName" title="${esc(base(f.p))}">${esc(base(f.p))}</div>
          <div class="clFPath" title="${esc(dir(f.p))}">${esc(dir(f.p))}</div>
          <div class="clFMeta"><span>${fmtSize(f.size)}</span><span>·</span>
            <span>${stamp(f.mtime)}</span>${where}</div>
        </div>
      </div>`;
    }).join('');

    const pager = pages > 1
      ? `<div class="clPager">
           <button type="button" data-pg="prev"${pg <= 0 ? ' disabled' : ''}>上一页</button>
           <span>第 <b>${pg + 1}</b> / ${pages} 页 · 共 ${fmtNum(total)} 份 · 本页 ${slice.length} 份</span>
           <button type="button" data-pg="next"${pg >= pages - 1 ? ' disabled' : ''}>下一页</button>
         </div>` : '';
    $('clFiles').innerHTML = files + pager;
    $('clFiles').scrollTop = 0;
    $('clFiles').querySelectorAll('img[data-src]').forEach((im) => { im.src = im.dataset.src; });
    renderMarkBar();
  }

  function allMarked() {
    // 全局标记：每组「当前标记」（没动过的组 = 除保留项外全部）
    const out = [];
    ST.groups.forEach((g) => {
      marksOf(g).forEach((p) => out.push({ gid: g.id, p }));
    });
    return out;
  }

  function markStats() {
    let count = 0, size = 0;
    ST.groups.forEach((g) => {
      const m = marksOf(g);
      if (!m.length) return;
      const set = new Set(m);
      count += m.length;
      for (let i = 0; i < g.files.length; i += 1) {
        const f = g.files[i];
        if (set.has(f.p)) size += (f.size || 0);
      }
    });
    return { count, size };
  }

  function renderMarkBar() {
    const s = markStats();
    $('clMarkText').innerHTML = `全局已标记 <b>${fmtNum(s.count)}</b> 个文件 · 可释放 ${fmtSize(s.size)}`;
    $('clRecycle').textContent = `移入回收站 (${fmtNum(s.count)})`;
    $('clRecycle').disabled = !s.count;
    $('clPurge').disabled = !s.count;
    $('clMove').disabled = !s.count;
    $('clUnmarkAll').disabled = !s.count;
  }

  /* ------------------------------------------------ 操作 */
  async function applyRule(all) {
    const rule = $('clRule').value;
    savePrefs();
    if (ST.running) return toast('扫完再换规则');
    try {
      const body = { rule };
      if (!all) {
        const g = ST.groups[ST.sel];
        if (!g) return toast('先选一组');
        body.gid = g.id;
      }
      await jf('/api/clean/rule', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const d = await jf('/api/clean/status?limit=0');
      ST.groups = d.groups || [];
      ST.mark = {};
      renderGroups();
      renderRight();
      toast(all ? '已按新规则重算全部组' : '已按新规则重算这一组', 2500);
    } catch (e) { toast('换规则失败：' + e.message, 3500); }
  }

  async function setKeep(g, path) {
    try {
      await jf('/api/clean/keep', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ gid: g.id, path }),
      });
      g.keep = path;
      g._dm = null;                    // 保留项换了，默认标记要重算
      const m = marksOf(g).filter((p) => p !== path);
      setMarks(g, m);
    } catch (e) { toast(e.message, 3000); }
  }

  function toggleMark(g, path) {
    const m = marksOf(g).slice();
    const i = m.indexOf(path);
    if (i >= 0) m.splice(i, 1);
    else {
      if (path === g.keep) { toast('这是保留的那一份，先点「✓ 保留」把保留换成别份再删它'); return; }
      m.push(path);
    }
    setMarks(g, m);
  }

  async function remove(paths, mode) {
    if (!paths.length) return;
    let dest = '';
    if (mode === 'move') {
      dest = prompt('移到哪个文件夹？（要已存在的绝对路径，例如 E:\\待整理）', '') || '';
      if (!dest) return;
    }
    const inLib = paths.filter((p) => pIsLib(p)).length;
    let msg = mode === 'recycle' ? `把这 ${paths.length} 个文件移进回收站？`
      : mode === 'purge' ? `永久删除这 ${paths.length} 个文件？不可恢复！`
        : `把这 ${paths.length} 个文件移动到 ${dest}？`;
    if (inLib) msg += `\n\n其中 ${inLib} 个在储存路径里，会一起动。`;
    if (!confirm(msg)) return;
    try {
      const d = await jf('/api/clean/delete', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ paths, mode, dest, confirm_lib: true }),
      });
      const okN = (d.moved || []).length, badN = (d.failed || []).length + (d.refused || []).length;
      toast(`处理了 ${okN} 个` + (badN ? `，${badN} 个没成` : ''), 3500);
      await reload(true);
    } catch (e) { toast('操作失败：' + e.message, 4000); }
  }

  function pIsLib(p) {
    const g = ST.groups[ST.sel];
    const f = g && g.files.filter((x) => x.p === p)[0];
    if (f) return !!f.in_lib;
    const lib = (ST.info && ST.info.lib_root) || '';
    return lib && p.toLowerCase().indexOf(lib.toLowerCase()) === 0;
  }

  async function reload(keepSel) {
    const d = await jf('/api/clean/status?limit=0');
    ST.groups = d.groups || [];
    ST.counts = d.counts || ST.counts;
    ST.mark = {};
    if (!keepSel) ST.sel = -1;
    else if (ST.sel >= ST.groups.length) ST.sel = -1;
    renderStats(d);
    renderTabs();
    renderGroups();
    renderRight();
  }

  /* ------------------------------------------------ 拖框批量标记 */
  let drag = null, rubber = null;

  function startRubber(x, y) {
    const box = $('clFiles');
    rubber = document.createElement('div');
    rubber.className = 'clRubber';
    rubber.style.display = 'none';
    rubber.style.left = (x - box.getBoundingClientRect().left + box.scrollLeft) + 'px';
    rubber.style.top = (y - box.getBoundingClientRect().top + box.scrollTop) + 'px';
    rubber.style.width = '0px';
    rubber.style.height = '0px';
    box.appendChild(rubber);
    drag.rect = box.getBoundingClientRect();
  }
  function moveRubber(e) {
    if (!rubber || !drag) return;
    const r = drag.rect;
    const box = $('clFiles');
    const x1 = Math.min(e.clientX, drag.sx), y1 = Math.min(e.clientY, drag.sy);
    const x2 = Math.max(e.clientX, drag.sx), y2 = Math.max(e.clientY, drag.sy);
    rubber.style.left = (x1 - r.left + box.scrollLeft) + 'px';
    rubber.style.top = (y1 - r.top + box.scrollTop) + 'px';
    rubber.style.width = (x2 - x1) + 'px';
    rubber.style.height = (y2 - y1) + 'px';
    drag.area = { x1, y1, x2, y2 };
  }
  function endRubber() {
    const g = ST.groups[ST.sel];
    let hitN = 0;
    if (rubber && drag && drag.area && g) {
      const { x1, y1, x2, y2 } = drag.area;
      const hit = [];
      $('clFiles').querySelectorAll('.clFile').forEach((el) => {
        const b = el.getBoundingClientRect();
        if (b.right > x1 && b.left < x2 && b.bottom > y1 && b.top < y2) hit.push(el.dataset.f);
      });
      hitN = hit.length;
      if (hit.length) {
        let m = marksOf(g).slice();
        if (drag.shift) {
          m = m.filter((p) => hit.indexOf(p) < 0);
        } else {
          hit.forEach((p) => { if (m.indexOf(p) < 0 && p !== g.keep) m.push(p); });
        }
        setMarks(g, m);
      }
    }
    if (drag && drag.area) ST.rubberAt = Date.now();   // 框选结束后吞掉紧随的那次 click
    if (hitN) toast(`框选 ${hitN} 个${drag && drag.shift ? '，已取消标记' : '，已标记待删'}`, 1600);
    if (rubber) rubber.remove();
    rubber = null;
    drag = null;
  }

  /* ------------------------------------------------ 绑定 */
  function bind() {
    if (ST.bound) return;
    ST.bound = true;

    $('clScopeSeg').addEventListener('click', (e) => {
      const b = e.target.closest('[data-scope]');
      if (!b || ST.running) return;
      ST.scope = b.dataset.scope;
      applyScope();
      savePrefs();
    });
    $('clRefresh').addEventListener('click', async () => {
      try {
        const d = await jf('/api/clean/drives');
        ST.drives = d.drives || [];
        renderDrives();
      } catch (e) { toast(e.message, 3000); }
    });
    $('clAll').addEventListener('click', () => {
      $('clDrives').querySelectorAll('input[data-drive]').forEach((i) => { i.checked = true; });
      savePrefs();
    });
    $('clNone').addEventListener('click', () => {
      $('clDrives').querySelectorAll('input[data-drive]').forEach((i) => { i.checked = false; });
      savePrefs();
    });
    $('clDrives').addEventListener('change', savePrefs);

    $('clAddFolder').addEventListener('click', () => addFolder($('clFolderInput').value));
    $('clFolderInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); addFolder($('clFolderInput').value); }
    });
    if ($('clPickBtn')) {
      $('clPickBtn').addEventListener('click', () => {
        const first = ST.folders.filter((f) => ST.finfo[f])[0] || '';
        openPicker(first);
      });
    }
    $('clFolders').addEventListener('click', (e) => {
      const b = e.target.closest('[data-rm]');
      if (!b) return;
      ST.folders.splice(+b.dataset.rm, 1);
      renderFolders();
      savePrefs();
    });

    $('clMinSize').addEventListener('change', savePrefs);
    $('clTypes').addEventListener('change', savePrefs);
    $('clSkipSys').addEventListener('change', savePrefs);
    $('clDhash').addEventListener('change', savePrefs);
    $('clThr').addEventListener('input', syncThreshold);
    $('clThr').addEventListener('change', savePrefs);

    $('clScan').addEventListener('click', startScan);
    $('clExport').addEventListener('click', () => {
      if (!ST.groups.length) return toast('还没有结果可以导出');
      location.href = '/api/clean/export';
    });

    $('clTabs').addEventListener('click', (e) => {
      const b = e.target.closest('[data-tab]');
      if (!b) return;
      ST.tab = b.dataset.tab;
      ST.sel = -1;
      renderTabs();
      renderGroups();
      renderRight();
    });
    $('clSearch').addEventListener('input', (e) => {
      ST.q = (e.target.value || '').trim();
      ST.sel = -1;
      renderGroups();
      renderRight();
    });

    $('clGroups').addEventListener('click', (e) => {
      const row = e.target.closest('[data-g]');
      if (!row) return;
      ST.sel = +row.dataset.g;
      renderGroups();
      renderRight();
    });

    $('clRule').addEventListener('change', () => { savePrefs(); });
    $('clApplyAll').addEventListener('click', () => applyRule(true));

    $('clKeepAll').addEventListener('click', () => {
      const g = ST.groups[ST.sel];
      if (!g) return;
      setMarks(g, []);
    });

    $('clDelGroup').addEventListener('click', () => {
      const g = ST.groups[ST.sel];
      if (!g) return;
      remove(marksOf(g), 'recycle');
    });

    /* 面板内预览：图片看大图（点一下切原尺寸/适应），视频直接放（Range 由 FileResponse 处理） */
    let prevMask = null;
    function prevKey(e) { if (e.key === 'Escape') closePreview(); }
    function closePreview() {
      if (prevMask) { prevMask.remove(); prevMask = null; }
      document.removeEventListener('keydown', prevKey);
    }
    function openPreview(path, type, size) {
      closePreview();
      if (!path) return;
      const url = '/api/clean/file?p=' + encodeURIComponent(path);
      const isVid = type === 'video';
      const mask = document.createElement('div');
      mask.className = 'clPrevMask';
      mask.innerHTML = `<div class="clPrevBox">
        <div class="clPrevHead"><b>${esc(base(path))}</b>
          <span>${isVid ? '视频' : '图片'} · ${fmtSize(size || 0)}</span>
          <button type="button" class="clPrevClose">关闭</button></div>
        <div class="clPrevBody">${isVid
          ? `<video src="${url}" controls autoplay playsinline preload="metadata"></video>`
          : `<img src="${url}" alt="">`}</div>
        <div class="clPrevFoot">${esc(path)}</div>
      </div>`;
      mask.addEventListener('click', (e) => {
        if (e.target === mask || e.target.closest('.clPrevClose')) closePreview();
      });
      const im = mask.querySelector('img');
      if (im) im.addEventListener('click', () => im.classList.toggle('zoom'));
      document.body.appendChild(mask);
      prevMask = mask;
      document.addEventListener('keydown', prevKey);
    }
    window.zcClosePreview = closePreview;

    $('clFiles').addEventListener('click', (e) => {
      const pgBtn = e.target.closest('[data-pg]');
      if (pgBtn) {
        const g = ST.groups[ST.sel];
        if (!g) return;
        const pages = Math.max(1, Math.ceil(g.files.length / PAGE));
        let pg = ST.page[g.id] || 0;
        pg += (pgBtn.dataset.pg === 'next' ? 1 : -1);
        ST.page[g.id] = Math.min(pages - 1, Math.max(0, pg));
        renderRight();
        return;
      }
      const card = e.target.closest('.clFile');
      if (!card) return;
      // 刚做完框选，浏览器还会补一次 click，这里吞掉，别顺手弹出预览
      if (Date.now() - (ST.rubberAt || 0) < 260) return;
      const btn = e.target.closest('[data-act]');
      const g = ST.groups[ST.sel];
      if (!g) return;
      if (!btn) {
        // 之前是 window.open 新开窗口：内嵌 WebView2 里会弹个空窗口，等于「打不开」。
        // 改成面板内预览：图片出大图，视频直接播放（服务端支持 Range）。
        openPreview(card.dataset.f, card.dataset.t, Number(card.dataset.s || 0));
        return;
      }
      if (btn.dataset.act === 'keep') setKeep(g, card.dataset.f);
      else toggleMark(g, card.dataset.f);
    });

    $('clFiles').addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      if (e.target.closest('button')) return;
      if (e.target.closest('.clPager')) return;     // 翻页条上拖框没意义，别抢
      // 关键：不 preventDefault 的话，缩略图会被 Chromium 当成原生拖拽，
      // mousemove 直接断掉，框选永远画不出来；文字也会被拖成一片蓝色选区。
      e.preventDefault();
      drag = { sx: e.clientX, sy: e.clientY, shift: e.shiftKey, moved: false };
      startRubber(e.clientX, e.clientY);
    });
    window.addEventListener('mousemove', (e) => {
      if (!drag) return;
      if (rubber && Math.abs(e.clientX - drag.sx) + Math.abs(e.clientY - drag.sy) > 5) {
        drag.moved = true;
        rubber.style.display = 'block';
        moveRubber(e);
      }
    });
    window.addEventListener('mouseup', (e) => {
      if (!drag) return;
      endRubber();
    });

    $('clUnmarkAll').addEventListener('click', () => {
      ST.groups.forEach((g) => { ST.mark[g.id] = []; });
      renderGroups();
      renderRight();
    });
    $('clRecycle').addEventListener('click', () => {
      remove(allMarked().map((x) => x.p), 'recycle');
    });
    $('clPurge').addEventListener('click', () => {
      remove(allMarked().map((x) => x.p), 'purge');
    });
    $('clMove').addEventListener('click', () => {
      remove(allMarked().map((x) => x.p), 'move');
    });
  }

  /* ------------------------------------------------ 入口 */
  async function loadInfo() {
    try {
      const d = await jf('/api/clean/info');
      ST.info = d;
      ST.drives = d.drives || [];
      ST.groups = d.groups || ST.groups;
      if (d.counts) ST.counts = d.counts;
      if (d.rule && $('clRule')) $('clRule').value = d.rule;
      renderDrives();
      renderFolders();
      applyScope();
      syncThreshold();
      renderStats({ total: d.total, counts: d.counts, reclaim: d.reclaim });
      renderTabs();
      if (ST.groups.length) {
        renderGroups();
        renderRight();
        $('clMidFoot').textContent = d.at
          ? `已载入上次扫描结果（${d.at}）`
          : '已载入上次扫描结果';
      } else {
        $('clMidFoot').textContent = '还没扫描过';
      }
    } catch (e) {
      $('clMidFoot').textContent = '读取清理配置失败：' + e.message;
    }
  }

  window.CLEANUI = {
    enter() {
      bind();
      loadPrefs();
      loadInfo();
      if (ST.running) { setRunning(true); tick(); }
    },
    leave() { clearTimeout(ST.timer); },
  };
})();
