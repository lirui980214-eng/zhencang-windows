/* 帧藏助手 · 前端浮层
 * 只做三件事：连 /ws/agent、把对话画出来、把 key 配置交回后端。
 * 不碰主界面的任何全局状态，坏了也不会连累素材网格。
 */
(function () {
  'use strict';

  var WS_URL = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/agent';
  var PET_URL = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/pet';
  var ws = null, retryTimer = 0, busy = false;
  var petWs = null, petRetry = 0, petBusy = false;
  var petFollow = 0;              // 面板移动时让桌宠跟着走（打开面板期间每 260ms 校正一次）
  var petLastGeo = '';

  var el = {};
  // 客户端把面板装进独立原生窗时，用这个地址打开同一个页面：只留面板，其余全隐藏
  var ONLY = /[?&]only=agent/.test(location.search);
  var state = { open: false, setting: false, cfg: null, emotion: 'neutral', tab: 'agent' };
  // 两套对话各自存着：切 tab、进设置页都不丢
  var store = { agent: [], pet: [] };

  var PET = { neutral: 'neutral', thinking: 'thinking', happy: 'happy', confused: 'confused', sad: 'sad' };  /* ---------------- 构件 ---------------- */
  function h(tag, cls, html) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html != null) n.innerHTML = html;
    return n;
  }

  function build() {
    el.pet = h('div', 'zca-fab');
    el.ball = h('div', 'zca-fabBall', '✦');
    el.pet.appendChild(el.ball);
    el.pet.title = '帧藏助手';

    el.panel = h('div', 'zca-panel');
    el.panel.hidden = true;

    var head = h('div', 'zca-head');
    el.dot = h('span', 'zca-dot');
    el.title = h('div', 'zca-title', '帧藏助手');
    el.sub = h('div', 'zca-sub', '在库里找东西、问数量');
    var wrap = h('div');
    wrap.style.cssText = 'display:flex;flex-direction:column;gap:2px;';
    wrap.appendChild(el.title); wrap.appendChild(el.sub);
    el.gear = h('button', 'zca-ico', '⚙');
    el.gear.title = '设置 AI 服务';
    head.appendChild(el.dot); head.appendChild(wrap);
    head.appendChild(el.gear);
    if (ONLY) {
      // 独立窗里没有浮球可点，给一个明确的关闭：
      var xBtn = h('button', 'zca-ico', '×');
      xBtn.title = '收起面板';
      xBtn.onclick = function () { closeNative(); };
      head.appendChild(xBtn);
    }

    el.body = h('div', 'zca-body');
    el.foot = h('div', 'zca-foot');
    el.input = h('textarea', 'zca-in');
    el.input.placeholder = '问点什么…（Enter 发送）';
    el.input.rows = 1;
    el.send = h('button', 'zca-send', '发送');
    el.foot.appendChild(el.input); el.foot.appendChild(el.send);

    el.panel.appendChild(head);
    el.tabs = h('div', 'zca-tabs');
    el.tabAgent = h('button', 'zca-tab on', '调度');
    el.tabPet = h('button', 'zca-tab', '桌宠');
    el.tabs.appendChild(el.tabAgent);
    el.tabs.appendChild(el.tabPet);
    el.panel.appendChild(el.tabs);
    el.panel.appendChild(el.body);
    el.panel.appendChild(el.foot);
    document.body.appendChild(el.pet);
    document.body.appendChild(el.panel);
    if (ONLY) { try { document.body.classList.add('zca-only'); el.pet.style.display = 'none'; } catch (e) {} }

    el.pet.onclick = function () { toggle(); };
    el.tabAgent.onclick = function () { switchTab('agent'); };
    el.tabPet.onclick = function () { switchTab('pet'); };
    el.gear.onclick = function () { showSetting(); };
    el.send.onclick = send;
    el.input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
    });
  }

  function toggle(force) {
    var was = state.open;
    state.open = force === undefined ? !state.open : !!state.open;
    el.panel.hidden = !state.open;
    el.pet.classList.toggle('on', state.open);
    petState(state.open ? 'busy' : 'idle', state.emotion);   // 用助手时桌面小人进入干活状态
    if (state.open) {
      // 面板展开就把影视/AI 的原生子窗口收起来（它们永远压在网页层上，会盖住面板）
      try { if (typeof window.__ZC_DOCK_SUSPEND === 'function') window.__ZC_DOCK_SUSPEND(true); } catch (e) {}
      // 只有「从收起变成展开」才重画内容。已经开着的时候再调一次（比如助手执行完
      // 板块动作回调进来），只把面板抬到前面，不许清对话——不然刚说的话和刚答的话
      // 会被 showChat 的 innerHTML='' 一起抹掉，用户看到的就是「对话没了」。
      if (!was) {
        // 面板里已经有话就别重画（重画会把刚说的抹掉）；只有空面板才铺一遍欢迎语
        if (!el.body.childNodes.length) showChat();
        if (!state.cfg || !state.cfg.has_key) showSetting();
      }
      if (state.tab === 'pet') connectPet();
      setTimeout(function () { el.input.focus(); }, 60);
      setTimeout(anchorPet, 90);           // 等面板绘制完再把小人挪到顶沿
      if (!petFollow) petFollow = setInterval(anchorPet, 260);   // 之后窗口一动它就跟着挪
    } else {
      // 独立窗里收起面板 = 让宿主把整个窗关掉，别留一个空壳在桌面上
      if (ONLY) closeNative();
      try { if (typeof window.__ZC_DOCK_SUSPEND === 'function') window.__ZC_DOCK_SUSPEND(false); } catch (e) {}
      if (petFollow) { clearInterval(petFollow); petFollow = 0; }
      petLastGeo = '';
      freePet();
    }
  }

  /* 展开时小人趴在面板顶沿，收起就放开它 */
  function hostObj() {
    try {
      return (window.chrome && window.chrome.webview && window.chrome.webview.hostObjects
        && window.chrome.webview.hostObjects.zcHost) || null;
    } catch (e) { return null; }
  }
  // 独立窗的收起：交给宿主关窗；宿主不在（网页调试）就只藏面板，别递归回 toggle
  function closeNative() {
    var host = hostObj();
    if (host && host.AgentWindow) { try { host.AgentWindow(false); return; } catch (e) {} }
    state.open = false;
    if (el.panel) el.panel.hidden = true;
  }

  function anchorPet() {
    var host = hostObj();
    if (!host || !host.MapRect || !host.PetAnchor) return;
    var r = el.panel.getBoundingClientRect();
    host.MapRect(r.left, r.top, r.width, r.height).then(function (js) {
      try {
        var p = JSON.parse(js);
        var geo = Math.round(p.x) + ',' + Math.round(p.y) + ',' + Math.round(p.w);
        if (geo === petLastGeo) return;        // 位置没变就别反复跨进程搬窗口
        petLastGeo = geo;
        host.PetAnchor(p.x, p.y, p.w);
      } catch (e) { }
    }).catch(function () { });
  }

  function freePet() {
    var host = hostObj();
    if (!host || !host.PetFree) return;
    try { host.PetFree(); } catch (e) { }
  }

  /* 把"在干活 / 闲下来了"告诉客户端宿主的桌面小人（浏览器里跑时没有这个对象，直接忽略） */
  function petState(mode, emotion, act) {
    try {
      var host = window.chrome && window.chrome.webview && window.chrome.webview.hostObjects
        && window.chrome.webview.hostObjects.zcHost;
      if (host && host.PetState) host.PetState(mode, emotion || 'neutral', act || '');
    } catch (e) { }
  }

  /* ---------------- 消息渲染 ---------------- */
  function bubble(text, mine) {
    var m = h('div', 'zca-msg' + (mine ? ' me' : ''));
    m.appendChild(h('div', 'zca-bubble', escapeHtml(text)));
    el.body.appendChild(m);
    el.body.scrollTop = el.body.scrollHeight;
    return m;
  }

  function toolLine(t) {
    var row = h('div', 'zca-tool');
    row.innerHTML = '🔧 <b>' + escapeHtml(t.name) + '</b>' + escapeHtml(t.summary || '');
    el.body.appendChild(row);
    el.body.scrollTop = el.body.scrollHeight;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function setEmotion(e, act) {
    state.emotion = e || 'neutral';
    el.dot.className = 'zca-dot ' + (state.emotion === 'neutral' ? '' : state.emotion);
    var k = PET[state.emotion] ? state.emotion : 'neutral';
    el.pet.className = 'zca-fab' + (state.open ? ' on' : '') + (k === 'neutral' ? '' : ' ' + k);
    petState(state.open ? 'busy' : 'idle', k, act);
  }

  /* ---------------- 让它出声 ----------------
     Windows WebView2 自带中文语音。桌宠回复时：桌面小人切说话状态 + 念出来，
     念完回到干活/待机。开关存本机，不联网。 */
  function petVoiceOn() { return localStorage.getItem('zc_pet_voice') !== '0'; }
  function pickZhVoice() {
    if (!window.speechSynthesis) return null;
    var vs = speechSynthesis.getVoices();
    for (var i = 0; i < vs.length; i++) {
      if (/zh[-_]CN|Huihui|Yaoyao|Kangkang|Xiaoxiao/i.test(vs[i].lang + ' ' + vs[i].name)) return vs[i];
    }
    for (var j = 0; j < vs.length; j++) { if (/zh/i.test(vs[j].lang)) return vs[j]; }
    return null;
  }
  function plainText(s) {
    return String(s == null ? '' : s)
      .replace(/<emo=[^>]*>/gi, '')
      .replace(/<act=[^>]*>/gi, '')
      .replace(/[*#`]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
  }
  function speakPet(text, emo) {
    var t = plainText(text);
    if (!t || !petVoiceOn()) return;
    petState('talk', emo || 'neutral');
    var back = function () { petState('idle', emo || 'neutral'); };
    if (!window.speechSynthesis) { setTimeout(back, Math.min(6000, 900 + t.length * 55)); return; }
    try { speechSynthesis.cancel(); } catch (e) { }
    var u = new SpeechSynthesisUtterance(t);
    u.lang = 'zh-CN';
    u.rate = 1.06;
    u.pitch = 1.06;
    u.volume = 1;
    var v = pickZhVoice(); if (v) u.voice = v;
    u.onend = back;
    u.onerror = back;
    speechSynthesis.speak(u);
  }
  if (window.speechSynthesis) { speechSynthesis.onvoiceschanged = function () { }; }

  /* ---------------- 两个对话：调度 / 桌宠 ---------------- */
  function curStore() { return store[state.tab === 'pet' ? 'pet' : 'agent']; }

  function detachBody() {
    var s = curStore();
    while (el.body.firstChild) {
      var n = el.body.removeChild(el.body.firstChild);
      if (n.classList && n.classList.contains('zca-hint')) continue;   // 提示语不入账，回来时按需重画
      s.push(n);
    }
  }

  function attachBody() {
    var s = curStore();
    s.forEach(function (n) { el.body.appendChild(n); });
    el.body.scrollTop = el.body.scrollHeight;
    if (!s.length) hintFor(state.tab);
  }

  function hintFor(tab) {
    if (tab === 'pet') {
      el.body.appendChild(h('div', 'zca-hint',
        '这里是桌宠，它有自己的独立脑子，不归「调度」管。<br>' +
        '闲聊、吐槽、陪它瞎想都行，它会记着你说过的话。<br>' +
        '要动库里的东西才去「调度」那边。'));
      return;
    }
    if (!state.cfg || !state.cfg.has_key) {
      el.body.appendChild(h('div', 'zca-hint',
        '还没有配 API Key。<br>点右上角 ⚙ 填自己的 DeepSeek 或方舟 Key，<br>只存本机，不上传。'));
      return;
    }
    el.body.appendChild(h('div', 'zca-hint',
      '可以问我：库里有多少素材、找某个关键词的视频、给这几张打个标签、跳到那条、放这首歌。'));
  }

  function switchTab(tab) {
    if (state.setting || tab === state.tab) return;
    detachBody();
    state.tab = tab;
    el.tabAgent.classList.toggle('on', tab === 'agent');
    el.tabPet.classList.toggle('on', tab === 'pet');
    el.input.placeholder = tab === 'pet' ? '跟桌宠说点什么…（Enter 发送）' : '让助手干活…（Enter 发送）';
    attachBody();
    if (tab === 'pet') connectPet();
    setTimeout(function () { el.input.focus(); }, 30);
  }

  /* ---------------- 设置：独立弹窗（跟「后台」那种盖整页的弹层一样的路子） ---------------- */
  function setModal() {
    var m = document.getElementById('zcaSetModal');
    if (m) return m;
    m = h('div', 'zca-smodal');
    m.id = 'zcaSetModal';
    m.hidden = true;
    var dlg = h('div', 'zca-sdlg');
    var head = h('div', 'zca-sdhead');
    head.appendChild(h('span', 'zca-sdtitle', '助手设置'));
    var close = h('button', 'zca-sdclose', '✕');
    close.title = '关掉设置';
    head.appendChild(close);
    var bd = h('div', 'zca-sdbody');
    dlg.appendChild(head);
    dlg.appendChild(bd);
    m.appendChild(dlg);
    m.addEventListener('click', function (e) { if (e.target === m) hideSet(); });
    close.onclick = hideSet;
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !m.hidden) hideSet(); });
    document.body.appendChild(m);
    return m;
  }

  function hideSet() {
    var m = document.getElementById('zcaSetModal');
    if (m) m.hidden = true;
    state.setting = false;
  }

  /* 设置从这里打开：不再挤在右边 384px 的小面板里，而是盖住整页的独立弹窗 */
  function showSetting() {
    state.setting = true;
    el.foot.hidden = false;
    var m = setModal();
    var bd = m.querySelector('.zca-sdbody');
    bd.innerHTML = '';
    buildSetPanel(bd);
    m.hidden = false;
    if (!state.cfg) {
      loadCfg().then(function () { if (!m.hidden) { bd.innerHTML = ''; buildSetPanel(bd); } }).catch(function () { });
    }
  }

  function buildSetPanel(bd) {
    var box = h('div', 'zca-set zca-set2');
    var colL = h('div', 'zca-col zca-colL');
    var colR = h('div', 'zca-col zca-colR');
    box.appendChild(colL);
    box.appendChild(colR);

    var mk = function (text, node) {
      var l = h('label'); l.appendChild(document.createTextNode(text)); l.appendChild(node);
      return l;
    };

    /* ---- 左栏：AI 服务 ---- */
    colL.appendChild(h('div', 'zca-sub2', 'AI 服务'));
    var sel = h('select');
    [['deepseek', 'DeepSeek'], ['ark', '火山方舟（豆包）'], ['ollama', '本地 Ollama']]
      .forEach(function (p) {
        var o = h('option', '', p[1]); o.value = p[0]; sel.appendChild(o);
      });
    var model = h('input'); model.placeholder = 'deepseek-flash';
    var key = h('input'); key.type = 'password'; key.placeholder = 'sk-…';
    var note = h('div', 'zca-note', 'Key 只存在本机（Windows 账户加密），不上传、不进备份。');
    var testBtn = h('button', 'zca-btn', '测试连通');
    var saveBtn = h('button', 'zca-btn pri', '保存');

    colL.appendChild(mk('服务商', sel));
    colL.appendChild(mk('模型', model));
    colL.appendChild(mk('API Key', key));
    var row = h('div', 'zca-row'); row.appendChild(testBtn); row.appendChild(saveBtn);
    colL.appendChild(row);
    colL.appendChild(note);

    /* 出声开关：只在桌宠那个对话里生效 */
    var vRow = h('div', 'zca-row');
    vRow.style.cssText = 'justify-content:flex-start;gap:8px;align-items:center';
    var vChk = h('input'); vChk.type = 'checkbox'; vChk.checked = petVoiceOn();
    vChk.style.cssText = 'width:16px;height:16px;accent-color:#c8a45c;cursor:pointer;margin:0';
    vChk.onchange = function () { localStorage.setItem('zc_pet_voice', vChk.checked ? '1' : '0'); };
    var vTxt = h('span', '', '让它出声（桌宠对话念出来）');
    vTxt.style.cssText = 'font-size:12px;color:#b9bdc6;cursor:pointer';
    vTxt.onclick = function () { vChk.click(); };
    vRow.appendChild(vChk); vRow.appendChild(vTxt);
    colL.appendChild(vRow);

    /* ---- 右栏：桌宠形象 ---- */
    colR.appendChild(h('div', 'zca-sub2', '桌宠形象'));
    var prevBox = h('div', 'zca-petPrevBox');
    var prev = h('img', 'zca-petPrev');
    prev.alt = '当前桌宠形象';
    prev.src = '/static/pet/neutral.png';
    prevBox.appendChild(prev);
    colR.appendChild(prevBox);
    var prevName = h('div', 'zca-petName', '睡衣女孩');
    colR.appendChild(prevName);

    var packBox = h('div', 'zca-packs');
    colR.appendChild(packBox);
    var packNote = h('div', 'zca-note', '换的是长相，脑子还是同一个它；点一下桌面上那个立刻变。');
    colR.appendChild(packNote);

    /* ---- 桌面显隐：桌宠右键「隐藏桌宠」之后，从这里把它叫回来 ---- */
    var deskRow = h('div', 'zca-row');
    var deskChk = h('input'); deskChk.type = 'checkbox';
    deskChk.checked = localStorage.getItem('zc_pet_desktop') !== '0';
    var deskTxt = h('span', '', '在桌面显示桌宠');
    deskTxt.style.cssText = 'font-size:12px;color:#b9bdc6;cursor:pointer';
    deskChk.onchange = function () {
      var on = deskChk.checked;
      localStorage.setItem('zc_pet_desktop', on ? '1' : '0');
      var host = hostObj();
      if (host && host.PetVisible) { try { host.PetVisible(on); } catch (e) { } }
    };
    deskTxt.onclick = function () { deskChk.click(); };
    deskRow.appendChild(deskChk); deskRow.appendChild(deskTxt);
    colR.appendChild(deskRow);

    function paintPacks(cur) {
      packBox.innerHTML = '';
      (state.packs || []).forEach(function (p) {
        var c = h('div', 'zca-pack' + (p.id === cur ? ' on' : ''));
        var im = h('img'); im.src = p.url; im.alt = p.name;
        c.appendChild(im);
        c.appendChild(h('span', '', p.name));
        c.onclick = function () {
          fetch('/api/pet/pack', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: p.id })
          })
            .then(function (r) { return r.json(); })
            .then(function (r) {
              if (!r || !r.ok) { packNote.className = 'zca-note bad'; packNote.textContent = (r && r.msg) || '没换成'; return; }
              state.pack = p.id;
              prev.src = p.url + '?v=' + Date.now();
              prevName.textContent = p.name;
              paintPacks(p.id);
              packNote.className = 'zca-note ok'; packNote.textContent = '已经换成「' + p.name + '」。';
              var host = hostObj(); if (host && host.PetReload) { try { host.PetReload(); } catch (e) { } }
            })
            .catch(function (e) { packNote.className = 'zca-note bad'; packNote.textContent = '切换失败：' + e.message; });
        };
        packBox.appendChild(c);
      });
    }

    fetch('/api/pet/packs').then(function (r) { return r.json(); }).then(function (r) {
      state.packs = (r && r.packs) || [];
      state.pack = (r && r.current) || '';
      paintPacks(state.pack);
      state.packs.forEach(function (p) {
        if (p.id === state.pack) { prev.src = p.url; prevName.textContent = p.name; }
      });
    }).catch(function () { });

    colR.appendChild(h('div', 'zca-sub2', '或者，传一张图当它'));
    var avatarNote = h('div', 'zca-note', '传图会替代整套动作（只剩这一张在动）；想保留内置动作，点上面对应的角色。建议透明底或纯色底的正面全身图。');
    var pickBtn = h('button', 'zca-btn', '选张图当它');
    var resetBtn = h('button', 'zca-btn', '恢复默认形象');
    var file = h('input'); file.type = 'file'; file.accept = 'image/*'; file.hidden = true;
    var arow = h('div', 'zca-row'); arow.appendChild(pickBtn); arow.appendChild(resetBtn);
    colR.appendChild(arow);
    colR.appendChild(avatarNote);
    colR.appendChild(file);

    pickBtn.onclick = function () { file.click(); };
    file.onchange = function () {
      var f = file.files && file.files[0];
      if (!f) return;
      avatarNote.className = 'zca-note'; avatarNote.textContent = '上传中…';
      var fd = new FormData(); fd.append('file', f);
      fetch('/api/pet/avatar', { method: 'POST', body: fd })
        .then(function (r) { return r.json(); })
        .then(function (r) {
          if (r && r.ok) {
            avatarNote.className = 'zca-note ok'; avatarNote.textContent = '换好了，桌面上那个已经是新形象。';
            var host = hostObj(); if (host && host.PetReload) { try { host.PetReload(); } catch (e) { } }
          } else {
            avatarNote.className = 'zca-note bad'; avatarNote.textContent = (r && r.msg) || '这张图没处理成，换一张试试。';
          }
        })
        .catch(function (e) { avatarNote.className = 'zca-note bad'; avatarNote.textContent = '上传失败：' + e.message; })
        .finally(function () { file.value = ''; });
    };

    resetBtn.onclick = function () {
      fetch('/api/pet/avatar/reset', { method: 'POST' })
        .then(function (r) { return r.json(); })
        .then(function () {
          avatarNote.className = 'zca-note ok'; avatarNote.textContent = '已恢复默认形象。';
          var host = hostObj(); if (host && host.PetReload) { try { host.PetReload(); } catch (e) { } }
        })
        .catch(function (e) { avatarNote.className = 'zca-note bad'; avatarNote.textContent = '重置失败：' + e.message; });
    };

    bd.appendChild(box);

    var cfg = state.cfg || {};
    sel.value = cfg.provider || 'deepseek';
    model.value = cfg.model || 'deepseek-flash';
    if (cfg.has_key) key.placeholder = cfg.key_masked + '（已配置，留空则不修改）';

    testBtn.onclick = function () {
      testBtn.disabled = true; note.className = 'zca-note'; note.textContent = '测试中…';
      body({ provider: sel.value, model: model.value.trim(), key: key.value.trim() }, '/api/agent/test')
        .then(function (r) {
          if (r && r.ok) { note.className = 'zca-note ok'; note.textContent = '连通正常（' + (r.model || model.value) + '）'; }
          else { note.className = 'zca-note bad'; note.textContent = (r && r.msg) || '连通失败'; }
        })
        .catch(function (e) { note.className = 'zca-note bad'; note.textContent = '请求失败：' + e.message; })
        .finally(function () { testBtn.disabled = false; });
    };

    saveBtn.onclick = function () {
      saveBtn.disabled = true;
      var patch = { provider: sel.value, model: model.value.trim() };
      if (key.value.trim()) patch.key = key.value.trim();
      body(patch, '/api/agent/config')
        .then(function (r) {
          state.cfg = r;
          note.className = 'zca-note ok'; note.textContent = '已保存，1 秒后自动关掉这个窗';
          setTimeout(hideSet, 900);
        })
        .catch(function (e) { note.className = 'zca-note bad'; note.textContent = '保存失败：' + e.message; })
        .finally(function () { saveBtn.disabled = false; });
    };
  }

  function showChat() {
    state.setting = false;
    el.panel.classList.remove('wide');        // 回对话就把宽度还回去
    el.foot.hidden = false;
    el.body.innerHTML = '';
    el.input.placeholder = state.tab === 'pet' ? '跟桌宠说点什么…（Enter 发送）' : '让助手干活…（Enter 发送）';
    attachBody();                                // 回到当前 tab 的那套对话，一个字都不丢
    if (state.tab === 'pet') connectPet();
  }

  /* ---------------- 界面执行 ---------------- */
  function runUi(ui) {
    (ui || []).forEach(function (a) {
      if (!a) return;
      var act = a.action;
      if (act === 'focus') doFocus(a.kind, a.ids || []);
      else if (act === 'play') doPlay(a.id);
      else if (act === 'refresh') doRefresh(a.ids || []);
      else if (act === 'switch_kind') doKind(a.kind);
      else if (act === 'search') doSearch(a.q);
      else if (act === 'filter') doFilter(a);
      else if (act === 'sort') doSort(a.value);
      else if (act === 'clear_filter') doClear();
      else if (act === 'open') doOpen(a.id);
      else if (act === 'pause') click('#pToggle');
      else if (act === 'next') click('#pNext');
      else if (act === 'prev') click('#pPrev');
      else if (act === 'seek') setRange('#pSeek', a.sec);
      else if (act === 'volume') setRange('#pVol', a.level);
      else if (act === 'playlist_play') doPlaylist(a.pid);
      else if (act === 'playlist_open') click('#pFav');
      else if (act === 'song_search') doSongSearch(a.q);
      else if (act === 'tuner') doTuner(a.on);
      else if (act === 'video_parse') doVideoParse(a.url);
      // 板块/子站这一层：AI 的四个子站、影视的四个子站、站内搜、动漫续播、链接内嵌打开
      else if (act === 'ai_site') doAiSite(a.site);
      else if (act === 'film_site') doFilmSite(a.site);
      else if (act === 'film_search') doFilmSearch(a.site, a.q);
      else if (act === 'film_continue') doFilmContinue(a.q);
      else if (act === 'web_open') doWebOpen(a.url);
    });
  }

  function task(fn) {
    // 面板可能刚被收起来：先确保它展开，再动界面
    try { if (typeof window.__zcOpenAgent === 'function') window.__zcOpenAgent(); } catch (e) {}
    try {
      if (window.__ZC_NATIVE__ && window.chrome && chrome.webview && chrome.webview.hostObjects) {
        var h = chrome.webview.hostObjects.zcHost;
        if (h && h.OpenAgentPanel) h.OpenAgentPanel();
      }
    } catch (e) {}
    setTimeout(fn, 120);
  }

  function doAiSite(site) {
    task(function () {
      if (typeof window.__ZC_AI_SITE === 'function') { window.__ZC_AI_SITE(site); return; }
      doKind('ai');
      setTimeout(function () {
        var c = document.querySelector('#aiSubTabs .chip[data-ai="' + site + '"]');
        if (c) c.click();
      }, 700);
    });
  }

  function doFilmSite(site) {
    task(function () {
      if (typeof window.__ZC_FILM_SITE === 'function') { window.__ZC_FILM_SITE(site); return; }
      doKind('film');
      setTimeout(function () {
        var c = document.querySelector('#filmSubTabs .chip[data-film="' + site + '"]');
        if (c) c.click();
      }, 700);
    });
  }

  function doFilmSearch(site, q) {
    task(function () {
      if (typeof window.__ZC_FILM_SEARCH === 'function') { window.__ZC_FILM_SEARCH(site, q); return; }
      doKind('film');
      setTimeout(function () {
        var c = document.querySelector('#filmSubTabs .chip[data-film="' + site + '"]');
        if (c) c.click();
        setTimeout(function () { if (window.__FILM_SEARCH) window.__FILM_SEARCH(q); }, 600);
      }, 700);
    });
  }

  function doFilmContinue(q) {
    task(function () {
      if (typeof window.__ZC_FILM_CONTINUE === 'function') { window.__ZC_FILM_CONTINUE(q); return; }
      doKind('film');
      setTimeout(function () {
        var c = document.querySelector('#filmSubTabs .chip[data-film="anime"]');
        if (c) c.click();
      }, 700);
    });
  }

  function doWebOpen(url) {
    task(function () {
      // 打开一条网址 = 回「链接」板块把这条记录本身打开（不是另开网页板块、也不弹系统浏览器）
      if (typeof window.__LINK_OPEN === 'function') { window.__LINK_OPEN(url); return; }
      if (typeof window.__WEB_OPEN === 'function') { window.__WEB_OPEN(url); return; }
      try { console.warn('[agent] link_open 还没接上', url); } catch (e) {}
    });
  }

  function kindOn(kind) {
    var tab = document.querySelector('#kindTabs .kindtab[data-kind="' + kind + '"]');
    return !!(tab && tab.classList.contains('on'));
  }

  /* 调音台开关：直接按界面那颗「调音」按钮（它的开合逻辑在 app.js 的 bindTuneDrawer 里）。
     app.js 整块在 IIFE 里，tuneOpen/tuneClose 取不到，所以这里按按钮、不依赖全局函数。 */
  function doTuner(on) {
    var open = (on !== false && on !== 0 && on !== 'off' && on !== 'false');
    task(function () {
      var dr = document.getElementById('tuneDrawer');
      if (!dr) return;
      if (dr.classList.contains('on') === open) return;   // 已经是这个状态，不用重复点
      var btn = document.getElementById('tuneBtn');
      if (btn) btn.click();
    });
  }

  /* 音乐页签的“在线搜歌”：切过去、填关键词、按搜索，让结果真出现在界面上 */
  function doSongSearch(q) {
    var go = function () {
      var box = document.getElementById('songInput');
      if (!box) return;
      box.value = q || '';
      var btn = document.getElementById('songSearchBtn');
      if (btn) btn.click();
    };
    if (kindOn('audio')) { go(); return; }
    var tab = document.querySelector('#kindTabs .kindtab[data-kind="audio"]');
    if (tab) tab.click();
    setTimeout(go, 900);                     // 等网格重建、搜索条出来
  }

  /* 视频页签的“粘贴链接解析”：切过去、填链接、按解析 */
  function doVideoParse(url) {
    var raw = String(url || '');
    var hit = raw.match(/https?:\/\/[^\s"'<>，。；、）)】]+/);
    var clean = hit ? hit[0] : raw.trim();
    var go = function () {
      var box = document.getElementById('vidInput');
      if (!box) return;
      box.value = clean;
      var btn = document.getElementById('vidProbeBtn');
      if (btn) btn.click();
    };
    if (kindOn('video')) { go(); return; }
    var tab = document.querySelector('#kindTabs .kindtab[data-kind="video"]');
    if (tab) tab.click();
    setTimeout(go, 900);
  }

  function click(sel) {
    var n = document.querySelector(sel);
    if (n) n.click();
  }

  function setRange(sel, v) {
    var n = document.querySelector(sel);
    if (!n) return;
    n.value = v;
    n.dispatchEvent(new Event('input', { bubbles: true }));
    n.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function doKind(kind) {
    var tab = document.querySelector('#kindTabs .kindtab[data-kind="' + kind + '"]');
    if (tab) tab.click();
  }

  function reload() {
    if (typeof window.loadItems === 'function') window.loadItems(true);
  }

  function doSearch(q) {
    var box = document.getElementById('q');
    if (!box) return;
    box.value = q || '';
    box.dispatchEvent(new Event('input', { bubbles: true }));   // 走界面原本的 debounce 搜索
  }

  function doFilter(a) {
    var esc2 = function (s) { return String(s).replace(/["\\]/g, '\\$&'); };
    var hit = false;
    if (a.type) {
      var c = document.querySelector('#typeChips .chip[data-type="' + esc2(a.type) + '"]');
      if (c) { c.click(); hit = true; }
    }
    if (a.tag) {
      var t = document.querySelector('.tagchip[data-tag="' + esc2(a.tag) + '"]');
      if (t) { t.click(); hit = true; }
      else { try { state.tag = a.tag; } catch (e) {} reload(); hit = true; }
    }
    if (a.project) { doSearch(a.project); hit = true; }
    if (!hit) reload();
  }

  function doSort(v) {
    var sel = document.getElementById('sortSel');
    if (!sel) return;
    sel.value = v;
    sel.dispatchEvent(new Event('change', { bubbles: true }));  // 让 app.js 自己写 state 并重排
  }

  function doClear() {
    var box = document.getElementById('q');
    if (box) { box.value = ''; box.dispatchEvent(new Event('input', { bubbles: true })); }
    var all = document.querySelector('#typeChips .chip[data-type=""]');
    if (all) all.click();
    try { state.tag = ''; } catch (e) {}
    var on = document.querySelector('.tagchip.on');
    if (on) on.click();
    reload();
  }

  /* 「打开」要真打开：先切到它所在的板块，等网格重建，再点卡片；链接再把网页拉起来 */
  function doOpen(id) {
    var openCard = function () {
      var card = document.querySelector('#grid .card[data-id="' + id + '"]');
      if (card) card.click();
    };
    fetch('/api/item/' + id, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (it) {
        if (!it || !it.id) { openCard(); return; }
        var tab = document.querySelector('#kindTabs .kindtab[data-kind="' + it.kind + '"]');
        var switched = !!(tab && !tab.classList.contains('on'));
        if (switched) {
          tab.click();
          setTimeout(openCard, 1200);
        } else {
          openCard();
        }
        if (it.kind === 'link' && it.path) {
          setTimeout(function () {
            // 助手打开链接 = 在「网页」板块里内嵌看，不弹系统浏览器
            // （用户原话：这样「多余地给我打开了网址」）。网页板块没接上才退回外部浏览器。
            if (typeof window.__WEB_OPEN === 'function') { window.__WEB_OPEN(it.path); return; }
            var sel = document.getElementById('linkOpenWith');
            if (typeof window.openUrlIn === 'function') window.openUrlIn(it.path, sel ? sel.value : '');
            else window.open(it.path, '_blank');
          }, switched ? 1900 : 450);
        }
      })
      .catch(function () { openCard(); });
  }

  function doPlaylist(pid) {
    if (typeof window.loadPlItems === 'function' && pid) window.loadPlItems(pid);
    setTimeout(function () { click('#plPlayAll'); }, 500);
  }

  function doFocus(kind, ids) {
    var tab = document.querySelector('#kindTabs .kindtab[data-kind="' + kind + '"]');
    if (tab) tab.click();
    // 切页签会异步重建网格，等它稳定再定位，否则高亮会被重建抹掉
    setTimeout(function () { locate(ids, 0); }, 1000);
  }

  function locate(ids, attempt) {
    var card = document.querySelector('#grid .card[data-id="' + ids[0] + '"]');
    if (!card) {
      if (attempt < 20) setTimeout(function () { locate(ids, attempt + 1); }, 180);
      return;
    }
    setTimeout(function () {
      if (!document.querySelector('#grid .card[data-id="' + ids[0] + '"]')) {
        if (attempt < 20) setTimeout(function () { locate(ids, attempt + 1); }, 180);
        return;
      }
      var y = card.getBoundingClientRect().top + window.pageYOffset
            - Math.max(90, (window.innerHeight - card.offsetHeight) / 2);
      try { window.scrollTo({ top: y, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, y); }
      setTimeout(function () {
        if (Math.abs(window.pageYOffset - y) > 60) window.scrollTo(0, y);
      }, 420);
      ids.forEach(function (id, i) {
        var c = document.querySelector('#grid .card[data-id="' + id + '"]');
        if (!c) return;
        c.classList.add('zca-focus');
        setTimeout(function () { c.classList.remove('zca-focus'); }, 1500 + i * 120);
      });
    }, 120);
  }

  function doPlay(id) {
    if (typeof window.playItem === 'function') window.playItem(id);
  }

  function doRefresh(ids) {
    if (!ids.length) return;
    ids.slice(0, 50).forEach(function (id) {
      fetch('/api/item/' + id).then(function (r) { return r.ok ? r.json() : null; }).then(function (it) {
        if (it && typeof window.refreshCard === 'function') window.refreshCard(id, it);
      }).catch(function () {});
    });
  }

  /* ---------------- 网络 ---------------- */
  function body(obj, url) {
    return fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(obj || {})
    }).then(function (r) { return r.json(); });
  }

  function loadCfg() {
    return fetch('/api/agent/config').then(function (r) { return r.json(); })
      .then(function (c) { state.cfg = c; return c; });
  }

  function connect() {
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
    try { ws = new WebSocket(WS_URL); } catch (e) { scheduleRetry(); return; }
    ws.onopen = function () { setConnected(true); };
    ws.onclose = function () { setConnected(false); scheduleRetry(); };
    ws.onerror = function () { setConnected(false); };
    ws.onmessage = function (ev) {
      var m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.type === 'status') { el.sub.textContent = m.text || '想一下…'; return; }
      if (m.type === 'need_key') {
        busy = false; el.send.disabled = false;
        bubble(m.msg || '先去设置里填 Key', false); showSetting(); return;
      }
      if (m.type === 'error') {
        busy = false; el.send.disabled = false;
        setEmotion(m.emotion || 'sad');
        bubble(m.msg || '出错了', false); el.sub.textContent = '出错了'; return;
      }
      if (m.type === 'done') {
        busy = false; el.send.disabled = false;
        (m.tools || []).forEach(toolLine);
        bubble(m.text || '', false);
        setEmotion(m.emotion || 'neutral');
        runUi(m.ui);
        el.sub.textContent = '在库里找东西、问数量';
        return;
      }
    };
  }

  /* ---------------- 桌宠：自己的独立通道，不归调度 ---------------- */
  function thoughtLine(text) {
    var row = h('div', 'zca-thought', text);
    el.body.appendChild(row);
    el.body.scrollTop = el.body.scrollHeight;
  }

  function connectPet() {
    if (petWs && (petWs.readyState === 0 || petWs.readyState === 1)) return;
    try { petWs = new WebSocket(PET_URL); } catch (e) { petRetry = setTimeout(connectPet, 2000); return; }
    petWs.onopen = function () { setConnected(true); };
    petWs.onclose = function () { petWs = null; petRetry = setTimeout(connectPet, 3000); };
    petWs.onerror = function () { };
    petWs.onmessage = function (ev) {
      var m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.type === 'status') { if (state.tab === 'pet') el.sub.textContent = m.text || '它在想…'; return; }
      if (m.type === 'thought') {
        if (state.tab === 'pet' && (m.thought || m.text)) thoughtLine(m.thought || m.text);
        return;
      }
      if (m.type === 'need_key') {
        petBusy = false; el.send.disabled = false;
        if (state.tab === 'pet') { bubble(m.msg || '先去设置里填 Key，它才能张嘴。', false); showSetting(); }
        return;
      }
      if (m.type === 'error') {
        petBusy = false; el.send.disabled = false;
        if (state.tab === 'pet') {
          bubble(m.msg || '它卡住了', false);
          el.sub.textContent = '它有点卡住';
          setEmotion(m.emotion || 'confused');
        }
        return;
      }
      if (m.type === 'done') {
        petBusy = false; el.send.disabled = false;
        if (state.tab === 'pet') {
          bubble(m.text || '', false);
          setEmotion(m.emotion || 'neutral', m.action);
          speakPet(m.text || '', m.emotion || 'neutral');     // 边显示边念出来
          el.sub.textContent = '它记得你说过的话';
        }
        return;
      }
    };
  }

  function sendPet() {
    if (petBusy) return;
    var text = el.input.value.trim();
    if (!text) return;
    if (!petWs || petWs.readyState !== 1) { connectPet(); bubble('它还没醒，等一秒再发。', false); return; }
    var hint = el.body.querySelector('.zca-hint');
    if (hint) hint.remove();
    petBusy = true; el.send.disabled = true;
    bubble(text, true);
    el.input.value = '';
    el.sub.textContent = '它在想…';
    setEmotion('thinking');
    petWs.send(JSON.stringify({ type: 'chat', text: text }));
  }

  function scheduleRetry() {
    clearTimeout(retryTimer);
    retryTimer = setTimeout(connect, 2000);
  }

  function setConnected(on) {
    el.dot.style.opacity = on ? '' : '.5';
  }

  function send() {
    if (state.tab === 'pet') { sendPet(); return; }
    if (busy) return;
    var text = el.input.value.trim();
    if (!text) return;
    if (!ws || ws.readyState !== 1) { connect(); bubble('还没连上本地服务，稍等一秒再发。', false); return; }
    var hint = el.body.querySelector('.zca-hint');
    if (hint) hint.remove();                 // 第一句话一发出，提示语就让位
    busy = true; el.send.disabled = true;
    bubble(text, true);
    el.input.value = '';
    el.sub.textContent = '想一下…';
    setEmotion('thinking');
    ws.send(JSON.stringify({ type: 'chat', text: text }));
  }

  /* ---------------- 启动 ---------------- */
  function init() {
    build();
    loadCfg().then(function () { setEmotion('neutral'); }).catch(function () {});
    connect();
    connectPet();        // 桌宠自己的脑子一直在线，它闲着才有得想
    // 上次把桌宠从桌面收起来过 → 这次启动就别让它冒出来（只有原生客户端有这个对象）
    try {
      if (localStorage.getItem('zc_pet_desktop') === '0') {
        var hst0 = hostObj();
        if (hst0 && hst0.PetVisible) hst0.PetVisible(false);
      }
    } catch (e) {}
    // 桌面桌宠点一下就从外面把面板叫出来；双击它就直接开到「和它聊聊」
    window.__zcOpenAgent = function (tab) {
      toggle(true);
      if (tab === 'pet' && !state.setting) switchTab('pet');
    };
    window.__zcCloseAgent = function () { if (state.open) toggle(false); };
    // 独立窗启动即展开，主界面已经被 body.zca-only 藏掉，只剩面板
    if (ONLY) setTimeout(function () {
      toggle(true);
      if (/[?&]tab=pet/.test(location.search) && !state.setting) switchTab('pet');
    }, 40);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
