/* 全局状态机：idle / talking / angrily / sleeping（+ walking / running / acting 三个动作态）
   规则集中在 TRANS 表里，动作层只订阅「状态变了」和「该播什么」两件事 */

(function (global) {
  'use strict';

  var SEQ = {
    idle:     { frames: ['neutral'],            fps: 4,  loop: true },
    blink:    { frames: ['neutral', 'blink'],   fps: 14, loop: false, then: 'idle' },
    walking:  { frames: ['walk_1', 'walk_2', 'walk_3', 'walk_4'], fps: 5, loop: true },
    running:  { frames: ['walk_1', 'walk_3', 'walk_2', 'walk_4'], fps: 7.4, loop: true },
    talking:  { frames: ['neutral', 'happy'],   fps: 7,  loop: true },
    happily:  { frames: ['happy', 'neutral'],   fps: 5,  loop: true },
    angrily:  { frames: ['sad', 'fluff'],       fps: 5.5, loop: true },
    sleeping: { frames: ['sleep'],              fps: 1,  loop: true },
    waving:   { frames: ['neutral', 'wave'],    fps: 5,  loop: true },
    yawning:  { frames: ['yawn'],               fps: 1,  loop: true },
  };

  // 单次动作（演完自动回到 idle）
  var ONCE = {
    blink:   { frames: ['blink'],  fps: 14 },
    stretch: { frames: ['stretch'], fps: 1 },
    jump:    { frames: ['neutral', 'jump', 'neutral'], fps: 9 },
    sneeze:  { frames: ['sneeze'], fps: 1 },
    bored:   { frames: ['bored'],  fps: 1 },
    chin:    { frames: ['chin'],   fps: 1 },
  };

  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  function Machine(anim, opts) {
    this.anim = anim;
    this.state = 'idle';
    this.act = null;               // 正在演的单次动作
    this.actUntil = 0;
    this._idleSince = Date.now();
    this._nextBlink = Date.now() + 2600;
    this._nextChip = Date.now() + 7000;
    this.onChange = (opts && opts.onChange) || null;
    this._tickTimer = null;
    this.volume = 1;
  }

  Machine.prototype.start = function () {
    var self = this;
    if (this._tickTimer) clearInterval(this._tickTimer);
    this._tickTimer = setInterval(function () { self.tick(); }, 100);
    this.anim.play(SEQ.idle.frames, SEQ.idle);
    this.emit();
  };

  Machine.prototype.stop = function () {
    if (this._tickTimer) { clearInterval(this._tickTimer); this._tickTimer = null; }
    this.anim.stop();
  };

  /** 切主状态 */
  Machine.prototype.set = function (state, opt) {
    opt = opt || {};
    if (this.state === state && !opt.force) {
      if (state === 'talking') this._kickTalk();
      return;
    }
    this.state = state;
    this.act = null;
    this.actUntil = 0;
    this._idleSince = Date.now();
    var s = SEQ[state] || SEQ.idle;
    var self = this;
    this.anim.play(s.frames, {
      fps: s.fps, loop: true, onDone: null
    });
    if (state === 'talking') this._kickTalk();
    this.emit();
  };

  Machine.prototype._kickTalk = function () {
    var s = SEQ.talking;
    this.anim.play(s.frames, { fps: s.fps, loop: true });
  };

  /** 演一个单次动作，结束后回当前主状态（睡着不打断） */
  Machine.prototype.once = function (name, ms) {
    if (this.state === 'sleeping') return;
    var cfg = ONCE[name];
    if (!cfg) return;
    this.act = name;
    this.actUntil = Date.now() + (ms || 900);
    // 单次动作统一按 loop 播，时长由 actUntil 控制（单帧动作不会一帧就结束）
    this.anim.play(cfg.frames, { fps: cfg.fps, loop: true });
    this.emit();
  };

  Machine.prototype._endAct = function () {
    this.act = null;
    this.actUntil = 0;
    this.set(this.state === 'talking' ? 'talking' : this.state, { force: true });
  };

  /** 每 100ms 自己打点：眨眼 / 随机小动作 / 太久没人理就睡 */
  Machine.prototype.tick = function () {
    var now = Date.now();
    if (this.state === 'sleeping') { this._idleSince = now; return; }
    if (this.act) {
      if (now >= this.actUntil) this._endAct();
      return;
    }
    if (this.state === 'idle' || this.state === 'happily') {
      if (now >= this._nextBlink) {
        this._nextBlink = now + 2600 + Math.random() * 3200;
        this.once('blink', 400);
      }
      if (now >= this._nextChip) {
        this._nextChip = now + 7000 + Math.random() * 11000;
        var chips = ['stretch', 'chin', 'bored'];
        this.once(chips[Math.floor(Math.random() * chips.length)],
          chips[0] === 'stretch' ? 2800 : 3000);
      }
      if (now - this._idleSince > 48000) {
        this.set('sleeping');
      }
    }
  };

  /** 桌宠被叫醒 */
  Machine.prototype.wake = function (stretch) {
    if (this.state !== 'sleeping') return;
    this.set('idle');
    if (stretch) this.once('stretch', 2800);
  };

  Machine.prototype.emit = function () {
    if (this.onChange) this.onChange(this.state, this.act);
  };

  Machine.SEQ = SEQ;
  global.PetState = Machine;
})(window);
