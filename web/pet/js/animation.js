/* 序列帧动画播放器
   - 按帧名序列循环 / 单次播放，帧速可调，换动作无缝（同一 cvs/img 容器只换图）
   - 帧图懒加载 + 预取下一帧，避免切帧白闪
   - 与状态机解耦：只认「帧名列表 + fps + 是否循环」 */

(function (global) {
  'use strict';

  var DEFAULT_FPS = 8;

  function Anim(baseDir, img) {
    this.baseDir = baseDir || '';
    this.img = img;
    this.cache = {};
    this.seq = ['neutral'];
    this.fps = DEFAULT_FPS;
    this.loop = true;
    this.playing = false;
    this.idx = 0;
    this._timer = null;
    this.onFrame = null;
    this.onDone = null;
  }

  Anim.prototype.resolve = function (name) {
    // 帧名可能带子目录：packs/witch/neutral
    return this.baseDir + name + '.png';
  };

  Anim.prototype.preload = function (name) {
    if (this.cache[name]) return this.cache[name];
    var im = new Image();
    im.src = this.resolve(name);
    this.cache[name] = im;
    return im;
  };

  /** 播一段序列。opt: {fps, loop, onDone} */
  Anim.prototype.play = function (seq, opt) {
    opt = opt || {};
    if (typeof seq === 'string') seq = [seq];
    if (!seq || !seq.length) return;
    // 完全相同的序列正在循环：不重启，避免走动时每帧重置
    if (this.playing && this.loop && opt.loop !== false &&
        seq.length === this.seq.length && seq[0] === this.seq[0] && seq[1] === this.seq[1]) {
      if (opt.fps) this.fps = opt.fps;
      return;
    }
    this.seq = seq.slice();
    this.fps = opt.fps || DEFAULT_FPS;
    this.loop = opt.loop !== false;
    this.idx = 0;
    this.onDone = opt.onDone || null;
    this.playing = true;
    this._schedule();
    this._apply();
  };

  Anim.prototype._schedule = function () {
    var self = this;
    if (this._timer) clearTimeout(this._timer);
    this._timer = setTimeout(function () { self._tick(); }, Math.round(1000 / this.fps));
  };

  Anim.prototype._tick = function () {
    if (!this.playing) return;
    this.idx++;
    if (this.idx >= this.seq.length) {
      if (this.loop) {
        this.idx = 0;
      } else {
        this.playing = false;
        this._apply();
        if (this.onDone) { var f = this.onDone; this.onDone = null; f(); }
        return;
      }
    }
    this._apply();
    this._schedule();
  };

  Anim.prototype._apply = function () {
    var name = this.seq[this.idx] || 'neutral';
    var im = this.preload(name);
    var nxt = this.seq[this.idx + 1] || (this.loop ? this.seq[0] : null);
    if (nxt) this.preload(nxt);                       // 预取下一帧
    if (im && this.img.src !== im.src) this.img.src = im.src;   // 同一容器换图，不重建节点
    if (this.onFrame) this.onFrame(name, this.idx);
  };

  Anim.prototype.stop = function () {
    this.playing = false;
    if (this._timer) { clearTimeout(this._timer); this._timer = null; }
  };

  Anim.prototype.setBase = function (dir) {
    this.stop();
    this.baseDir = dir;
    this.cache = {};
    this._apply();
  };

  global.PetAnim = Anim;
})(window);
