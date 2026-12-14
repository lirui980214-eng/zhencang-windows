/* 腾空间板块 · 两页（概览 / 审查）
   概览：多盘卡 + 守护状态 + AI 引擎
   AI 的权限边界不在界面展示，三条规则写死在后端 disk/boundary.py
   审查：快速扫描 + 三档 + 搜索 + 候选行 + 明细 + 永久删除前必提醒
   AI：接上引擎并打开开关后，点开扫描结果里的哪一项，明细里就给出这一项的看法；
       扫描完不自动调用，只是建议，删不删仍由你勾选确认
   守护：状态块在概览页（开关、立即检查、下次检查倒计时）；统计与活动记录不在界面显示
   没有设置页：检查频率与提醒冷却固定在后端；规则库、保护名单也在后端，界面只报结果。
   守护跟着客户端走：打开帧藏才开始检查，关掉就停，不写任何开机启动项。
   扫描只读；删除只认后端保存的候选 id，勾选 + 二次确认后才动手。 */
(function () {
  const ST = {
    page: 'home', loaded: false, cfg: null, drives: [], drive: '',
    items: [], tab: 'all', q: '', sel: '', pick: new Set(),
    running: false, cleaning: false, timer: 0, ringTimer: 0,
    ruleReport: [], trash: { items: 0, bytes: 0, known: false },
    ai: { at: 0, items: {}, busy: '', fail: '', error: '', engine: '' }, aiActive: false, conn: {},
    engines: [],
    resultAt: 0, enterAt: 0, cleanMsg: '', mask: null, bound: false,
  };
  const $ = (id) => document.getElementById(id);
  const TAG = { primary: '可直接清理', optional: '需你决定', keep: '不清理' };
  const STXT = {
    done: '已永久删除', partial: '清了一部分，其余被占用',
    busy: '程序占用，跳过', changed: '扫描后被改动，跳过', gone: '扫描后已不存在',
    skipped: '保护项，跳过', failed: '没删掉',
  };

  function jf(url, opt) {
    if (typeof window.jfetch === 'function') return window.jfetch(url, opt);
    return fetch(url, Object.assign({ credentials: 'same-origin' }, opt || {}))
      .then((r) => { if (!r.ok) throw new Error(r.statusText); return r.json(); });
  }
  function postJSON(url, obj) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(obj || {}),
    }).then((r) => r.json().then((d) => {
      if (!r.ok) throw new Error(d.detail || r.statusText);
      return d;
    }));
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function fmtSize(n) {
    n = +n || 0;
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return Math.round(n / 1024) + ' KB';
    return n + ' B';
  }
  function fmtGB(n) {
    return (Math.round((+n || 0) / 10737418.24) / 100) + ' GB';
  }
  function clock(ts) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    const p = (x) => String(x).padStart(2, '0');
    return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function hhmm(ts) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    const p = (x) => String(x).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function ago(ts) {
    if (!ts) return '还没查过';
    const s = Date.now() / 1000 - ts;
    if (s < 90) return '刚刚';
    const m = Math.floor(s / 60);
    if (m < 60) return m + ' 分钟前';
    const h = Math.floor(m / 60);
    if (h < 24) return h + ' 小时前';
    return Math.floor(h / 24) + ' 天前';
  }
  function dayLabel(ts) {
    const d = new Date(ts * 1000);
    const n = new Date();
    const same = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
    if (same(d, n)) return '今天';
    n.setDate(n.getDate() - 1);
    if (same(d, n)) return '昨天';
    return (d.getMonth() + 1) + ' 月 ' + d.getDate() + ' 日';
  }
  function sumSize(arr) {
    return arr.reduce((a, b) => a + (+b.sizeBytes || 0), 0);
  }
  function toast(msg, ms) {
    if (typeof window.toast === 'function') return window.toast(msg, ms || 3000);
    console.log(msg);
  }
  function pickable(x) { return x.tier !== 'keep' && !x.protected; }
  function pickedItems() { return ST.items.filter((x) => ST.pick.has(x.id)); }
  function driveOf(x) { return (x.drive || (x.path || '').slice(0, 1) || '').toUpperCase(); }
  function curDrive() { return ST.drive || (ST.drives[0] && ST.drives[0].letter) || ''; }

  /* ------------------------------------------------ 模式切换（查重 / 腾空间） */
  function setMode(m) {
    document.querySelectorAll('#clModeBar button').forEach((b) =>
      b.classList.toggle('on', b.dataset.mode === m));
    const dup = $('clDupWrap'), dk = $('dkWrap');
    if (dup) dup.hidden = m !== 'dup';
    if (dk) dk.hidden = m !== 'disk';
    const hint = $('clModeHint');
    if (hint) hint.textContent = m === 'dup' ? '找出重复文件，每组留一份'
      : '按规则找能清的缓存和多余大文件';
    if (m === 'disk') enterDisk();
    window.dispatchEvent(new Event('resize'));
  }

  /* ------------------------------------------------ 页签 */
  function setPage(p) {
    ST.page = p;
    document.querySelectorAll('#dkNav button').forEach((b) =>
      b.classList.toggle('on', b.dataset.page === p));
    const wrap = $('dkWrap');
    if (wrap) wrap.querySelectorAll('.dkPage').forEach((el) =>
      el.classList.toggle('on', el.dataset.page === p));
    if (p === 'home') { loadConfig(); startRing(); } else { stopRing(); }
    if (p === 'home') { renderDrives(); renderEngines(); }
  }

  /* ------------------------------------------------ 配置与盘 */
  function loadConfig() {
    return jf('/api/disk/config').then((d) => {
      ST.cfg = d;
      ST.drives = d.drives || [];
      if (!ST.drive || !ST.drives.some((x) => x.letter === ST.drive)) {
        ST.drive = curDrive();
      }
      renderDrives();
      renderGuard();
      syncTopMeta();
    }).catch((e) => toast('读取配置失败：' + e.message));
  }

  function postCfg(patch) {
    return postJSON('/api/disk/config', patch).then((d) => {
      ST.cfg = d;
      ST.drives = d.drives || [];
      renderDrives();
      renderGuard();
      syncTopMeta();
      return d;
    }).catch((e) => toast(e.message || '保存没成功'));
  }

  function syncTopMeta() {
    const c = ST.cfg || {};
    const pill = $('dkGuardPill');
    if (pill) {
      if (!c.guardOn) { pill.textContent = '守护已暂停'; pill.className = 'dkPill off'; }
      else if ((c.drives || []).some((d) => d.low)) { pill.textContent = '空间紧张'; pill.className = 'dkPill warn'; }
      else { pill.textContent = '守护中 · 每 ' + (c.intervalMin || 30) + ' 分钟'; pill.className = 'dkPill ok'; }
    }
    const meta = $('dkTopMeta');
    if (meta) {
      const last = (c.drives || []).find((d) => d.letter === curDrive());
      meta.textContent = last ? (last.letter + ' 盘可用 ' + last.freeGB + ' GB / 共 ' + last.totalGB + ' GB') : '—';
    }
  }

  function driveStat(letter) {
    const arr = ST.items.filter((x) => driveOf(x) === letter && pickable(x));
    const clean = arr.filter((x) => x.tier === 'primary');
    const opt = arr.filter((x) => x.tier === 'optional');
    return { clean: sumSize(clean), opt: sumSize(opt), n: arr.length };
  }

  function renderDrives() {
    const box = $('dkDrives');
    if (!box) return;
    if (!ST.drives.length) { box.innerHTML = '<div class="dkEmpty">没读到磁盘</div>'; return; }
    const dMax = Math.max(1, ...ST.drives.map((d) => d.total || 1));
    box.innerHTML = ST.drives.map((d) => {
      const usedPct = d.total ? (d.total - d.free) / d.total * 100 : 0;
      const st = driveStat(d.letter);
      const cw = d.total ? st.clean / d.total * 100 : 0;
      const ow = d.total ? st.opt / d.total * 100 : 0;
      const uw = Math.max(0, usedPct - cw - ow);
      const sel = d.letter === ST.drive ? ' sel' : '';
      return `
      <div class="dkDrv${sel}" data-l="${esc(d.letter)}" title="点一下选这块盘" style="--w:${Math.round(d.total / dMax * 100)}">
        <div class="dkDrvTop">
          <span class="dkDrvLetter">${esc(d.letter)}</span>
          <span class="dkDrvName">共 ${d.totalGB} GB</span>
          <span class="dkDrvTag${d.low ? ' low' : ''}">${d.low ? '低于提醒线' : (d.monitor ? '在守护' : '已关闭')}</span>
        </div>
        <div class="dkDrvFree"><b>${d.freeGB}</b><span>GB 可用</span></div>
        <div class="dkDrvBar">
          <i class="clean" style="width:${Math.min(100, cw).toFixed(2)}%"></i>
          <i class="opt" style="width:${Math.min(100, ow).toFixed(2)}%"></i>
          <i class="used" style="width:${Math.min(100, uw).toFixed(2)}%"></i>
        </div>
        <div class="dkDrvFoot">${st.n
          ? '<span class="c">可清理 ' + fmtSize(st.clean) + '</span><span class="o">需决定 ' + fmtSize(st.opt) + '</span>'
          : '<span>还没扫描过这块盘</span>'}</div>
        <div class="dkDrvThr">
          <span>低于</span>
          <input type="number" min="0.5" max="500" step="0.5" value="${d.thresholdGB}" data-thr="${esc(d.letter)}">
          <span>GB 提醒</span>
          <span class="dkSw${d.monitor ? ' on' : ''}" data-mon="${esc(d.letter)}" title="是否纳入守护"></span>
        </div>
      </div>`;
    }).join('');
  }

  /* ------------------------------------------------ 扫描 / 状态轮询 */
  function enterDisk() {
    ST.loaded = true;
    loadConfig();
    loadEngines();
    loadTrash();
    pull(true).then(() => { if (ST.running || ST.cleaning) tick(); });
  }

  function setScanBtn() {
    const b = $('dkScan');
    if (!b) return;
    b.textContent = ST.running ? '停止扫描' : (ST.items.length ? '重新扫描' : '开始扫描');
    b.disabled = ST.cleaning;
  }

  function startScan() {
    if (ST.running || ST.cleaning) return;
    const drive = curDrive();
    postJSON('/api/disk/scan', { drive: drive }).then(() => {
      ST.running = true;
      setScanBtn();
      if ($('dkProgText')) $('dkProgText').textContent = '正在扫描…';
      tick();
    }).catch((e) => toast(e.message || '扫描没起来'));
  }

  function cancelScan() {
    jf('/api/disk/cancel', { method: 'POST' }).then(() => {
      if ($('dkProgText')) $('dkProgText').textContent = '正在停止…';
    }).catch((e) => toast(e.message));
  }

  function tick() {
    clearTimeout(ST.timer);
    ST.timer = 0;
    pull(false).then(() => {
      if (ST.running || ST.cleaning) ST.timer = setTimeout(tick, 700);
    });
  }

  function pull(silent) {
    return jf('/api/disk/status').then((d) => {
      if (d.running) {
        ST.running = true;
        setScanBtn();
        const pct = d.pct || 0;
        if ($('dkBar')) $('dkBar').style.width = pct + '%';
        if ($('dkProg')) $('dkProg').style.width = pct + '%';
        const msg = d.msg || '';
        if ($('dkProgText')) $('dkProgText').textContent = msg;
        if ($('dkProgText2')) $('dkProgText2').textContent = msg;
        if ($('dkFoot')) $('dkFoot').textContent = msg || '正在扫描…';
        return;
      }
      if (ST.running) { ST.running = false; setScanBtn(); }
      if (d.error && !silent) toast('扫描出错：' + d.error);

      if (d.cleaning) {
        ST.cleaning = true;
        ST.cleanMsg = d.cleanMsg || '正在删除…';
        if ($('dkProg')) $('dkProg').style.width = (d.cleanPct || 0) + '%';
        if ($('dkProgText2')) $('dkProgText2').textContent = ST.cleanMsg;
        if ($('dkFoot')) $('dkFoot').textContent = ST.cleanMsg;
        syncPick();
        return;
      }
      if (ST.cleaning) { ST.cleaning = false; clearTimeout(ST.timer); }
      if (d.cleanError && !silent) toast('删除出错：' + d.cleanError);

      const had = ST.items.length;
      ST.items = d.items || [];
      ST.ruleReport = d.ruleReport || [];
      const alive = new Set(ST.items.map((x) => x.id));
      Array.from(ST.pick).forEach((id) => { if (!alive.has(id)) ST.pick.delete(id); });
      updateStats(d);
      renderList();
      if (!ST.sel) renderDetail();
      renderDrives();
      syncTopMeta();
      // 扫描卡现在在审查页左栏：扫完就把结论写在卡里
      if ($('dkProgText')) $('dkProgText').textContent = ST.items.length
        ? '扫到 ' + ST.items.length + ' 项' : '这一轮没找到能清理的东西';
      if ($('dkBar')) $('dkBar').style.width = (d.items && d.items.length) ? '100%' : '0%';
      if ($('dkProg')) $('dkProg').style.width = '0%';
      // 新一轮扫描结果到了：上一轮 AI 的看法作废，点开哪一项再让它看哪一项
      if (d.finished && d.finished !== ST.ai.at) { ST.ai.at = d.finished; ST.ai.items = {}; }

      const res = d.result;
      const fresh = res && res.at > ST.enterAt && res.at !== ST.resultAt;
      if (fresh) {
        ST.resultAt = res.at;
        renderResult(res);
        loadTrash();
        loadConfig();
      } else if (!fresh) {
        if ($('dkFoot')) {
          $('dkFoot').textContent = ST.items.length
            ? '共 ' + ST.items.length + ' 项，扫描于 ' + clock(d.finished || 0)
            : (d.finished ? '这一轮没找到能清理的东西' : '还没扫描过，先回概览点「开始扫描」');
        }
        if ($('dkProgText2')) $('dkProgText2').textContent = '';
      }
      if (!had && ST.items.length && ST.page !== 'review' && !ST.resultAt) { /* 首轮结果留在概览 */ }
    }).catch((e) => { ST.running = false; setScanBtn(); if (!silent) toast('读取状态失败：' + e.message); });
  }

  function updateStats(d) {
    const c = d.counts || {};
    const set = (id, v) => { const el = $(id); if (el) el.textContent = v; };
    set('dkStPrimary', c.primary || 0);
    set('dkStOptional', c.optional || 0);
    set('dkStKeep', c.keep || 0);
    // 大字只算「可直接清理」那一档的合计；需你决定另有数字，不混进来
    const prim = (d.items || []).filter(function (x) { return x.tier === 'primary'; });
    set('dkStReclaim', fmtSize(sumSize(prim)));
    if ($('dkStOptLine')) $('dkStOptLine').textContent = (c.optional || 0) ? '另有需你决定 ' + fmtSize(sumSize((d.items || []).filter(function (x) { return x.tier === 'optional'; }))) : '';
    set('dkCntAll', (d.items || []).length);
    set('dkCntPrimary', c.primary || 0);
    set('dkCntOptional', c.optional || 0);
    set('dkCntKeep', c.keep || 0);
    const lim = d.limited || [];
    const box = $('dkLimited');
    if (box) {
      box.hidden = !lim.length;
      box.textContent = lim.length ? '没扫完：' + lim.join('、') + '（结果可能不全）' : '';
    }
  }

  /* ------------------------------------------------ 勾选 / 列表 */
  function syncPick() {
    const picked = pickedItems();
    const size = sumSize(picked);
    if ($('dkSelCnt')) $('dkSelCnt').textContent = picked.length;
    if ($('dkSelSize')) $('dkSelSize').textContent = fmtSize(size);
    const btn = $('dkClean');
    if (btn) {
      btn.disabled = !picked.length || ST.cleaning || ST.running;
      btn.textContent = picked.length ? '永久删除 (' + picked.length + ')' : '永久删除';
    }
    const mt = $('dkMarkText');
    if (mt) {
      mt.textContent = ST.cleaning ? (ST.cleanMsg || '正在删除…')
        : picked.length ? '已选 ' + picked.length + ' 项 · ' + fmtSize(size) + '，点「永久删除」开始'
        : '勾选左侧方框，选择要删除的项';
    }
    const all = $('dkSelAll');
    if (all) {
      const prim = ST.items.filter((x) => pickable(x) && x.tier === 'primary');
      all.disabled = !prim.length || ST.cleaning || ST.running;
      all.textContent = prim.length && prim.every((x) => ST.pick.has(x.id)) ? '取消全选' : '全选可直接清理';
    }
    setScanBtn();
  }

  function visible() {
    let arr = ST.items;
    if (ST.tab !== 'all') arr = arr.filter((x) => x.tier === ST.tab);
    const q = ST.q.trim().toLowerCase();
    if (q) arr = arr.filter((x) => ((x.name || '') + ' ' + (x.path || '')).toLowerCase().indexOf(q) >= 0);
    return arr;
  }

  function renderList() {
    const list = $('dkList');
    if (!list) return;
    const arr = visible();
    if (!arr.length) {
      list.innerHTML = '<div class="dkEmpty">' + (ST.items.length ? '这一档没有匹配的项' : '还没扫描过') + '</div>';
      syncPick();
      return;
    }
    const max = Math.max(1, ...arr.map((x) => +x.sizeBytes || 0));
    list.innerHTML = arr.map((x) => {
      const lock = !pickable(x);
      const on = ST.pick.has(x.id);
      return `
      <div class="dkRow${x.id === ST.sel ? ' sel' : ''}${lock ? ' keep' : ''}${on ? ' pick' : ''}" data-id="${esc(x.id)}">
        <span class="dkChk${on ? ' on' : ''}" data-pick="${esc(x.id)}" title="${lock ? '保护名单内，不可清理' : '勾选'}">✓</span>
        <div class="dkRowMain">
          <div class="dkRowName">${esc(x.name)}</div>
          <div class="dkRowPath" title="${esc(x.path)}">${esc(x.path)}</div>
        </div>
        <div class="dkRowBar"><i style="width:${Math.round((+x.sizeBytes || 0) / max * 100)}%"></i></div>
        <div class="dkRowSize">${fmtSize(x.sizeBytes)}</div>
      </div>`;
    }).join('');
    syncPick();
  }

  /* ------------------------------------------------ 明细 */
  function renderRulePanel() {
    const rep = ST.ruleReport || [];
    if (!rep.length) {
      return '<div class="dkEmpty">扫描之后这里会写清楚每条规则的结果：<br>命中多少、有目录但没到门槛多少、本机没装多少。</div>';
    }
    const g = new Map();
    rep.forEach((r) => {
      const it = g.get(r.id) || { id: r.id, name: r.name, hit: false, exists: false, sum: 0, count: 0, minMB: 0 };
      it.count += 1;
      if (r.hit) it.hit = true;
      if (r.exists) it.exists = true;
      it.sum += r.sizeMB || 0;
      it.minMB = Math.max(it.minMB, r.minMB || 0);
      g.set(r.id, it);
    });
    const all = Array.from(g.values());
    const auto = rep.filter((r) => r.id === '__discover');
    const rules = all.filter((x) => x.id !== '__discover');
    const hit = rules.filter((x) => x.hit);
    const small = rules.filter((x) => !x.hit && x.exists);
    const miss = rules.filter((x) => !x.exists);
    const block = (title, list, val) => (list.length
      ? '<div class="dkRuleGroup"><b>' + title + '</b>' + list.map((x) =>
        '<div class="dkRuleItem"><span>' + esc(x.name) + (x.count > 1 ? ' · ' + x.count + ' 处' : '') +
        '</span><span>' + val(x) + (x.hit
          ? ' <button class="dkRuleLoc" type="button" data-loc="' + esc(x.id) + '" title="在资源管理器里定位">定位</button>'
          : '') + '</span></div>').join('') + '</div>'
      : '');
    return '<div class="dkRuleGroup"><b>本次查了 ' + rules.length + ' 条规则</b>' +
      '<div class="dkRuleItem"><span>命中</span><span>' + hit.length + ' 条</span></div>' +
      '<div class="dkRuleItem"><span>有目录但没到门槛</span><span>' + small.length + ' 条</span></div>' +
      '<div class="dkRuleItem"><span>本机没装</span><span>' + miss.length + ' 条</span></div>' +
      (auto.length ? '<div class="dkRuleItem"><span>自动发现（不在规则库里）</span><span>' + auto.length + ' 处</span></div>' : '') +
      '</div>' +
      block('命中 · ' + hit.length, hit, (x) => fmtSize(x.sum * 1048576)) +
      block('有目录但没到门槛 · ' + small.length, small, (x) => '门槛 ' + x.minMB + ' MB') +
      block('本机没装 · ' + miss.length, miss, () => '—') +
      '<div class="dkRuleGroup"><b>说明</b>规则没命中不是漏扫：要么这台机器没装那个软件，要么目录在、体积没到门槛。' +
      '自动发现那组不看规则库，直接按已装软件的数据目录找缓存。</div>';
  }

  function renderDetail() {
    const x = ST.items.find((i) => i.id === ST.sel);
    const box = $('dkDetail');
    const rev = $('dkReveal');
    if (!box) return;
    if (!x) {
      if ($('dkTitle')) $('dkTitle').textContent = '扫描明细';
      if ($('dkSub')) $('dkSub').textContent = '';
      if ($('dkMeta')) $('dkMeta').textContent = '左边点一项看单项详情；不点就是规则报告';
      box.innerHTML = renderRulePanel();
      if (rev) rev.disabled = true;
      return;
    }
    if ($('dkTitle')) $('dkTitle').textContent = x.name;
    if ($('dkSub')) $('dkSub').textContent = fmtSize(x.sizeBytes);
    if ($('dkMeta')) $('dkMeta').textContent = (x.category || '') + ' · ' + (TAG[x.tier] || x.tier) + ' · ' + (x.drive || driveOf(x)) + ' 盘';
    const how = x.kind === 'large-file' || x.kind === 'large-dir'
      ? '永久删除，不进回收站，找不回来'
      : (x.mode === 'contents' ? '只清目录内容，保留目录本身' : '整项删除，下次用到会重建');
    const tags = [];
    if (x.protected) tags.push('<span class="dkBadge warn">保护名单内</span>');
    if ((x.appsRunning || []).length) tags.push('<span class="dkBadge warn">正在运行：' + esc(x.appsRunning.join('、')) + '</span>');
    if (x.rebuild) tags.push('<span class="dkBadge">可重新生成</span>');
    if (x.scanLimited) tags.push('<span class="dkBadge">体积没统计完</span>');
    box.innerHTML =
      '<div class="dkKV"><span>路径</span><b>' + esc(x.path) + '</b></div>' +
      '<div class="dkKV"><span>体积</span><b>' + fmtSize(x.sizeBytes) + '</b></div>' +
      '<div class="dkKV"><span>上次使用</span><b>' + ago(x.lastUsed) + '</b></div>' +
      '<div class="dkKV"><span>删除方式</span><b>' + how + '</b></div>' +
      aiBlock(x) +
      (x.why ? '<div class="dkWhy">' + esc(x.why) + '</div>' : '') +
      (tags.length ? '<div class="dkTags">' + tags.join('') + '</div>' : '');
    if (rev) rev.disabled = false;
    askAiFor(x);
  }

  /* ------------------------------------------------ 回收站 */
  function loadTrash() {
    jf('/api/disk/trash').then((d) => {
      ST.trash = { items: d.items || 0, bytes: d.bytes || 0, known: !!d.known };
      renderTrash();
    }).catch(() => {
      ST.trash.known = false;
      renderTrash();
    });
  }

  function renderTrash() {
    const t = $('dkTrashTxt');
    const b = $('dkTrashBtn');
    if (!t || !b) return;
    if (!ST.trash.known) { t.textContent = '回收站 —'; b.disabled = true; }
    else if (!ST.trash.items) { t.textContent = '回收站是空的'; b.disabled = true; }
    else {
      t.textContent = '回收站 ' + ST.trash.items + ' 项 · ' + fmtSize(ST.trash.bytes);
      b.disabled = ST.cleaning || ST.running;
    }
  }

  function dialog(title, bodyHtml, okText, okAct, danger) {
    closeMask();
    const mask = document.createElement('div');
    mask.className = 'dkMask';
    mask.innerHTML = `
      <div class="dkDialog" role="dialog" aria-modal="true">
        <h3>${esc(title)}</h3>
        <div class="dkDialogBody">${bodyHtml}</div>
        <div class="dkDialogFoot">
          <button class="dkBtn ghost" data-act="no" type="button">取消</button>
          <button class="dkBtn${danger ? ' danger' : ''}" data-act="yes" type="button">${esc(okText)}</button>
        </div>
      </div>`;
    mask.addEventListener('click', (e) => {
      const act = e.target.dataset && e.target.dataset.act;
      if (e.target === mask || act === 'no') return closeMask();
      if (act === 'yes') { closeMask(); okAct(mask); }
    });
    document.body.appendChild(mask);
    ST.mask = mask;
  }

  function closeMask() {
    if (ST.mask) { ST.mask.remove(); ST.mask = null; }
  }

  function askEmptyTrash() {
    if (ST.mask || !ST.trash.items) return;
    dialog('清空回收站？',
      '<div class="dkLine"><b>永久删除 · ' + ST.trash.items + ' 项 · ' + fmtSize(ST.trash.bytes) + '</b></div>' +
      '<div class="dkDialogNote">回收站里还可能有你自己之前删掉的文件，会一起没。Windows 的清空是按整个回收站来的，只清腾空间挪进去的那几项做不到。</div>',
      '确认清空', doEmptyTrash, true);
  }

  function askShellEmpty() {
    dialog('改用 Windows 来清空？',
      '<div class="dkDialogNote">帧藏自己删不动回收站里的文件。可以让 Windows 自己来清空：它会弹出系统的确认框，你在那里点「是」才会清空。同样是永久删除，清掉就找不回来。</div>',
      '交给 Windows 清空', () => doEmptyTrash(true), true);
  }

  function doEmptyTrash(viaShell) {
    viaShell = viaShell === true;
    if ($('dkTrashBtn')) $('dkTrashBtn').disabled = true;
    if ($('dkTrashTxt')) $('dkTrashTxt').textContent = '正在清空回收站…';
    postJSON('/api/disk/empty-trash', { confirm: 'yes', via: viaShell ? 'shell' : '' })
      .then((d) => {
        if (!d.ok) {
          toast(d.msg || '清空没成功');
          if (d.blocked) askShellEmpty();
          loadTrash();
          return;
        }
        toast(d.msg || '回收站已清空');
        if (d.shell) {                                                   // Windows 还等用户点确认，不能先当成已清空
          if ($('dkTrashTxt')) $('dkTrashTxt').textContent = '已交给 Windows 清空，等你在系统确认框里点「是」';
          setTimeout(loadTrash, 6000);
          return;
        }
        // 重新数一遍回收站要等一会儿，先按已清空显示，别让旧数字继续挂着
        ST.trash = { items: 0, bytes: 0, known: true };
        renderTrash();
        loadTrash();
      })
      .catch((e) => { toast(e.message || '清空没成功'); loadTrash(); });
  }

  /* ------------------------------------------------ 确认与清理 */
  function askClean() {
    const picked = pickedItems();
    if (!picked.length || ST.cleaning) return;
    const mine = picked.filter((x) => x.kind === 'large-file' || x.kind === 'large-dir');
    let body = '<div class="dkDialogWarn">永久删除，不进回收站，删了就找不回来。</div>' +
      '<div class="dkLine"><b>共 ' + picked.length + ' 项 · ' + fmtSize(sumSize(picked)) + '</b>' +
      '<span>确认后立即从硬盘上删除</span></div>';
    if (mine.length) {
      body += '<div class="dkDialogNote">其中有 ' + mine.length + ' 项是你自己的文件或文件夹，删除后无法恢复。</div>';
    }
    body += '<div class="dkDialogNote">动手前会再核对一遍：程序还开着、文件刚被改过、路径已经不在了，都会跳过不动。</div>';
    dialog('永久删除这 ' + picked.length + ' 项？', body, '永久删除',
      () => doClean(picked.map((x) => x.id)),
      true);
  }

  function doClean(ids) {
    ST.cleaning = true;
    ST.cleanMsg = '准备删除…';
    if ($('dkProg')) $('dkProg').style.width = '0%';
    if ($('dkProgText2')) $('dkProgText2').textContent = ST.cleanMsg;
    syncPick();
    postJSON('/api/disk/clean', { ids: ids, confirm: 'yes' })
      .then(() => tick())
      .catch((e) => {
        ST.cleaning = false;
        toast(e.message || '删除没起来');
        syncPick();
      });
  }

  function renderResult(res) {
    const c = res.counts || {};
    const ok = (c.done || 0) + (c.partial || 0);
    const bad = (c.busy || 0) + (c.changed || 0) + (c.skipped || 0) + (c.gone || 0) + (c.failed || 0);
    ST.sel = '';
    const freed = res.freed || 0;
    if ($('dkTitle')) $('dkTitle').textContent = '删除完成';
    if ($('dkSub')) $('dkSub').textContent = freed ? '释放 ' + fmtSize(freed) : '没有释放空间';
    if ($('dkMeta')) $('dkMeta').textContent = '处理 ' + ok + ' 项 · 跳过 ' + bad + ' 项';
    const rows = (res.rows || []).map((r) =>
      '<div class="dkResRow"><span class="dkResName">' + esc(r.name) + '</span>' +
      '<span class="dkResMsg">' + esc(STXT[r.status] || r.status) + '</span></div>').join('');
    if ($('dkDetail')) {
      $('dkDetail').innerHTML =
        '<div class="dkResHead"><b>' + fmtSize(freed) + '</b><span>' + (freed ? '已释放' : '本次没有释放') + '</span></div>' +
        '<div class="dkResList">' + (rows || '<div class="dkEmpty">没有可处理的项</div>') + '</div>' +
        '<div class="dkDialogNote">列表已按结果刷新。剩下的项还能继续勾；想从头看一遍就点左边「重新扫描」。</div>';
    }
    if ($('dkReveal')) $('dkReveal').disabled = true;
    if ($('dkFoot')) $('dkFoot').textContent = '删除完成，列表已刷新';
    if ($('dkProg')) $('dkProg').style.width = '0%';
    if ($('dkProgText2')) $('dkProgText2').textContent = '';
    loadTrash();
  }

  /* ------------------------------------------------ 守护 */
  function startRing() {
    stopRing();
    ST.ringTimer = setInterval(renderRing, 1000);
    renderRing();
  }
  function stopRing() { if (ST.ringTimer) { clearInterval(ST.ringTimer); ST.ringTimer = 0; } }

  function renderRing() {
    const el = $('dkRingNum');
    if (!el || !ST.cfg) return;
    if (!ST.cfg.guardOn) { el.textContent = '停'; return; }
    const left = Math.max(0, (ST.cfg.nextCheckAt || 0) - Date.now() / 1000);
    el.textContent = Math.floor(left / 60) + ':' + String(Math.floor(left % 60)).padStart(2, '0');
  }

  function renderGuard() {
    const c = ST.cfg || {};
    const d = ST.drives.find((x) => x.letter === curDrive()) || ST.drives[0] || {};
    const pill = $('dkHeroPill');
    if (pill) {
      pill.textContent = c.guardOn ? '守护中' : '已暂停';
      pill.className = 'dkHeroPill' + (c.guardOn ? '' : ' off');
    }
    if ($('dkHeroTitle')) {
      $('dkHeroTitle').textContent = c.guardOn
        ? '每 ' + (c.intervalMin || 30) + ' 分钟看一眼剩余空间'
        : '守护已暂停，空间不会自动盯着';
    }
    if ($('dkHeroText')) {
      const all = (c.drives || []).filter((x) => x.monitor);
      const thrText = all.map((x) => x.letter + ' ' + x.thresholdGB + ' GB').join(' · ');
      $('dkHeroText').textContent = c.guardOn
        ? '低于提醒线就记一条提醒：' + (thrText || '—') + '。只读剩余空间，不扫描、不删东西。'
        : '点「继续守护」恢复。暂停期间不会检查，也不会提醒。';
    }
    const gt = $('dkGuardToggle');
    if (gt) gt.textContent = c.guardOn ? '暂停守护' : '继续守护';

    renderRing();
  }

  /* ------------------------------------------------ AI 引擎 */
  function loadEngines() {
    jf('/api/pulse/engines').then(takeEngines).catch(() => {});
  }

  function takeEngines(d) {
    ST.engines = (d && d.engines) || ST.engines;
    ST.conn = (d && d.conn) || {};
    ST.aiActive = !!(d && d.active);
    renderEngines();
    // 刚填写完密钥 / 刚测通：把当前选中的那一项立刻补上 AI 看法，不用再点一遍
    if (ST.aiActive && ST.sel) {
      const cur = ST.items.find((i) => i.id === ST.sel);
      if (cur) { ST.ai.fail = ''; askAiFor(cur); }
    }
  }

  function renderEngines() {
    const box = $('dkEngList');
    if (!box) return;
    if (!ST.engines.length) { box.innerHTML = '<div class="dkEmpty">没读到引擎列表</div>'; return; }
    // 每个引擎按它现在的状态给出下一步：没填密钥就去填，填了就测试连接
    const act = (e) => e.code === 'unset' ? ['config', '去填写'] : ['test', '测试连接'];
    box.innerHTML = ST.engines.map((e) => {
      const a = act(e);
      return `
      <div class="dkEngRow">
        <div class="dkEngMain"><b>${esc(e.name)}</b><span>${esc(e.vendor)}</span><i class="dkEngState st-${e.code}">${esc(e.state)}</i>${e.on && e.code === 'unset' ? '<i class="dkEngState st-unset">开关开着，还差 Key</i>' : ''}</div>
        <div class="dkEngActs">${e.code !== 'unset'
          ? '<button class="dkEngCfg" type="button" data-act="config" data-eng="' + esc(e.id) + '" title="修改密钥和模型">修改</button>' : ''}
          <button class="dkBtn ghost sm" type="button" data-act="${a[0]}" data-eng="${esc(e.id)}">${a[1]}</button></div>
        <span class="dkSw${e.on ? ' on' : ''}" data-eng="${esc(e.id)}" title="打开后，点开一项时让它给出看法"></span>
      </div>`;
    }).join('');
    const note = $('dkEngNote');
    if (note) note.textContent = ST.aiActive
      ? '点开扫描结果里的任意一项，已连接的引擎会在明细里给出它的看法。它只给建议，删不删由你勾选。'
      : '接上任意一个引擎并打开右边的开关，点开一项时它就会告诉你这项能不能删。它只给建议，不会自己删东西。';
  }

  function askEngineConfig(id) {
    const c = ST.conn[id] || {};
    const isDoubao = id === 'doubao';
    const title = isDoubao ? '填写豆包 API Key' : '填写 DeepSeek API Key';
    const home = isDoubao ? 'https://ark.cn-beijing.volces.com/api/v3' : 'https://api.deepseek.com';
    const inp = (key) => '<input class="dkInp" id="ai_' + key + '" value="' + esc(c[key] || '') + '">';
    const keyPh = c.hasKey ? '已保存；不填就沿用原来的' : (isDoubao
      ? '在火山方舟控制台的「API Key 管理」里创建' : 'sk-…');
    dialog(title,
      '<div class="dkKV"><span>接口地址</span><b>' + home + '</b></div>' +
      '<div class="dkKV"><span>API Key</span><input class="dkInp" id="ai_key" type="password" placeholder="' + keyPh + '"></div>' +
      '<div class="dkKV"><span>模型</span>' + inp('model') + '</div>' +
      '<div class="dkDialogNote">密钥只保存在这台电脑的帧藏数据目录里，不会上传到别处。保存后会立刻测试一次连接。</div>',
      '保存并测试', (mask) => {
        // 旧写法把 mask.querySelector 摘下来单独调用，this 丢失 → 抛 Illegal invocation，
        // 回调中断在第一步，Key 从来没写盘，界面就一直显示"还没填 API Key"。
        const val = (k) => {
          const el = mask ? mask.querySelector('#ai_' + k) : null;
          return el && typeof el.value === 'string' ? el.value.trim() : '';
        };
        const key = val('key');
        const conn = { model: val('model') };
        if (key) conn.key = key;
        if (!key && !c.hasKey) { toast('请填 API Key'); return; }
        postJSON('/api/pulse/engines/config', { id: id, conn: conn }).then(takeEngines)
          .then(() => testEngine(id)).catch((err) => toast(err.message || '没保存上'));
      });
  }

  function testEngine(id) {
    toast('正在测试连接，最长要等两分钟…', 4000);
    postJSON('/api/pulse/engines/test', { id: id }).then((d) => {
      toast(d.ok ? ('连接成功' + (d.model ? ' · ' + d.model : '')) : ('没连上：' + (d.error || '原因不明')), d.ok ? 3000 : 8000);
      takeEngines({ engines: d.engines, conn: ST.conn, active: d.ok ? id : '' });
      loadEngines();
    }).catch((err) => toast(err.message || '测试没成功'));
  }

  /* ------------------------------------------------ 明细里的 AI 看法（只是建议） */
  function aiBlock(x) {
    const id = x.id;
    const a = ST.ai.items[id];
    // 引擎开关开着但没接上：以前这里什么都不显示，用户以为"开了就该有建议"
    if (!ST.aiActive) {
      const e = (ST.engines || []).find((en) => en.on);
      if (!e) return '';
      if (e.code === 'unset') {
        return '<div class="dkAiView warn"><b>AI 建议：还没接上引擎</b>' +
          '<span>「' + esc(e.name) + '」的开关是开的，但还没填 API Key。网页上扫码登录不等于 API Key，两者不是一回事。</span>' +
          '<button class="dkBtn ghost sm" type="button" data-aicfg="' + esc(e.id) + '">去填写 ' + esc(e.name) + ' API Key</button></div>';
      }
      return '<div class="dkAiView warn"><b>AI 建议：' + esc(e.name) + ' 还没连上</b>' +
        '<span>状态：' + esc(e.state || '未就绪') + '。测通之后，点开任意一项就会在这里给出看法。</span>' +
        '<button class="dkBtn ghost sm" type="button" data-aitest="' + esc(e.id) + '">测试连接</button></div>';
    }
    if (a) {
      return '<div class="dkAiView"><b>AI 的看法 · ' + esc(TAG[a.tier] || '') + (a.category ? ' · ' + esc(a.category) : '') + '</b>' +
        (a.title ? '<p>' + esc(a.title) + (a.reason ? '：' + esc(a.reason) : '') + '</p>' : '') +
        '<span>只是建议，删不删由你勾选</span></div>';
    }
    if (ST.ai.busy === id) {
      return '<div class="dkAiView"><b>' + esc(ST.ai.engine || 'AI') + ' 正在看这一项…</b><span>最长要等一两分钟</span></div>';
    }
    if (ST.ai.fail === id) {
      return '<div class="dkAiView"><b>AI 这次没有给出看法</b><span>' + esc(ST.ai.error) + '</span></div>';
    }
    return '';
  }

  /* 点开一项才让已连接的引擎看这一项；保护项不交给 AI，没接引擎时明细里不提 AI */
  function askAiFor(x) {
    const id = x.id;
    if (!ST.aiActive || x.protected || ST.ai.items[id] || ST.ai.busy === id || ST.ai.fail === id) return;
    ST.ai.busy = id;
    renderDetail();                                 // 先把「正在看」显示出来（再进来时上面会直接返回）
    postJSON('/api/disk/ai-judge', { id: id }).then((d) => {
      const a = (d.items || {})[id];
      if (a) ST.ai.items[id] = a;
      else { ST.ai.fail = id; ST.ai.error = d.error || '它没有对这一项给出看法'; }
      ST.ai.engine = d.engine || ST.ai.engine;
    }, (e) => {
      ST.ai.fail = id;
      ST.ai.error = e.message || '原因不明';
    }).then(() => {
      if (ST.ai.busy === id) ST.ai.busy = '';
      if (ST.sel === id) renderDetail();
    });
  }

  function reveal(path) {
    jf('/api/disk/reveal?path=' + encodeURIComponent(path))
      .catch((e) => toast('没能定位：' + e.message));
  }

  /* ------------------------------------------------ 事件 */
  function bind() {
    if (ST.bound) return;
    ST.bound = true;

    document.querySelectorAll('#clModeBar button').forEach((b) => {
      b.addEventListener('click', () => setMode(b.dataset.mode));
    });

    const nav = $('dkNav');
    if (nav) nav.addEventListener('click', (e) => {
      const b = e.target.closest('button[data-page]');
      if (b) setPage(b.dataset.page);
    });

    // 扫描 / 停止
    const scan = $('dkScan');
    if (scan) scan.addEventListener('click', () => {
      if (ST.running) cancelScan(); else startScan();
    });

    // 盘卡：选盘 / 改阈值 / 开关
    const drv = $('dkDrives');
    if (drv) {
      drv.addEventListener('click', (e) => {
        if (e.target.closest('input') || e.target.closest('.dkSw')) return;
        const card = e.target.closest('.dkDrv');
        if (!card) return;
        ST.drive = card.dataset.l;
        renderDrives();
          syncTopMeta();
      });
      drv.addEventListener('change', (e) => {
        const t = e.target.closest('input[data-thr]');
        if (!t) return;
        const letter = t.dataset.thr;
        postCfg({ drives: { [letter]: { thresholdGB: +t.value } } });
      });
      drv.addEventListener('click', (e) => {
        const sw = e.target.closest('.dkSw[data-mon]');
        if (!sw) return;
        const letter = sw.dataset.mon;
        const d = ST.drives.find((x) => x.letter === letter);
        postCfg({ drives: { [letter]: { monitor: !(d && d.monitor) } } });
      });
    }

    // 审查页
    const tabs = $('dkTabs');
    if (tabs) tabs.addEventListener('click', (e) => {
      const b = e.target.closest('button[data-tab]');
      if (!b) return;
      ST.tab = b.dataset.tab;
      tabs.querySelectorAll('button').forEach((x) => x.classList.toggle('on', x === b));
      renderList();
    });
    const search = $('dkSearch');
    if (search) search.addEventListener('input', (e) => { ST.q = e.target.value; renderList(); });

    const list = $('dkList');
    if (list) list.addEventListener('click', (e) => {
      const pk = e.target.closest('.dkChk');
      if (pk) {
        const id = pk.dataset.pick;
        const it = ST.items.find((i) => i.id === id);
        if (!it || !pickable(it) || ST.cleaning) return;
        if (ST.pick.has(id)) ST.pick.delete(id); else ST.pick.add(id);
        renderList();
        return;
      }
      const row = e.target.closest('.dkRow');
      if (!row) return;
      ST.sel = row.dataset.id;
      renderList();
      renderDetail();
    });

    const all = $('dkSelAll');
    if (all) all.addEventListener('click', () => {
      const prim = ST.items.filter((x) => pickable(x) && x.tier === 'primary');
      if (!prim.length || ST.cleaning) return;
      const on = prim.every((x) => ST.pick.has(x.id));
      prim.forEach((x) => { if (on) ST.pick.delete(x.id); else ST.pick.add(x.id); });
      renderList();
    });

    const clean = $('dkClean');
    if (clean) clean.addEventListener('click', askClean);
    // 规则报告里命中的规则：点「定位」在资源管理器里选中它的目录
    const detail = $('dkDetail');
    if (detail) detail.addEventListener('click', (e) => {
      const cfg = e.target.closest('[data-aicfg]');
      if (cfg) { askEngineConfig(cfg.dataset.aicfg); return; }
      const tst = e.target.closest('[data-aitest]');
      if (tst) { testEngine(tst.dataset.aitest); return; }
      const b = e.target.closest('.dkRuleLoc');
      if (!b) return;
      const row = (ST.ruleReport || []).find((r) => r.id === b.dataset.loc && r.hit && r.path);
      if (row) reveal(row.path);
    });
    const tb = $('dkTrashBtn');
    if (tb) tb.addEventListener('click', askEmptyTrash);
    const rev = $('dkReveal');
    if (rev) rev.addEventListener('click', () => {
      const x = ST.items.find((i) => i.id === ST.sel);
      if (!x) return;
      reveal(x.path);
    });

    // 守护状态（在概览页）
    const gt = $('dkGuardToggle');
    if (gt) gt.addEventListener('click', () => {
      const c = ST.cfg || {};
      postJSON('/api/disk/guard', { on: !c.guardOn }).then(() => loadConfig());
    });
    // AI 引擎
    const eng = $('dkEngList');
    if (eng) eng.addEventListener('click', (e) => {
      const sw = e.target.closest('.dkSw[data-eng]');
      const btn = e.target.closest('button[data-eng]');
      if (!sw && !btn) return;
      const id = (sw || btn).dataset.eng;
      if (sw) {
        const cur = (ST.engines.find((x) => x.id === id) || {}).on;
        postJSON('/api/pulse/engines', { engines: { [id]: !cur } }).then(takeEngines)
          .then(() => toast(cur ? '已关掉这个引擎' : '已打开：点开一项时让它给出看法'))
          .catch((err) => toast(err.message || '保存没成功'));
        return;
      }
      const act = btn.dataset.act;
      if (act === 'config') return askEngineConfig(id);
      if (act === 'test') return testEngine(id);
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && ST.mask) closeMask();
    });
  }

  window.DKUI = {
    enter() {
      bind();
      ST.enterAt = Date.now() / 1000;
      const wrap = $('dkWrap');
      if (wrap && !wrap.hidden) { setPage(ST.page || 'home'); enterDisk(); }
      setMode(wrap && !wrap.hidden ? 'disk' : 'dup');
      loadTrash();
      loadEngines();
      if (ST.running || ST.cleaning) tick();
      renderList();
      renderDetail();
    },
    leave() { clearTimeout(ST.timer); stopRing(); },
  };
  window.DKSET = { setMode: setMode };
})();
