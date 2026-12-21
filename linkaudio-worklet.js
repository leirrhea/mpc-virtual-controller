// AudioWorklet processor for linkaudio.js: ring buffer per channel.
// It waits until TARGET seconds are buffered, plays, and if it falls more than MAX behind
// (the PC was busy) it skips ahead, so the sound stays close to the MPC.
class MPCAudioProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    var n = sampleRate * 4;
    this.L = new Float32Array(n);
    this.R = new Float32Array(n);
    this.n = n;
    this.w = 0;
    this.r = 0;
    this.primed = false;
    this.peak = 0;
    this.t = 0;
    this.target = Math.round(sampleRate * 0.09);
    this.max = Math.round(sampleRate * 0.35);
    this.port.onmessage = (e) => {
      var d = e.data;
      if (d.reset) {
        this.w = this.r = 0;
        this.primed = false;
        return;
      }
      var l = d.l, r = d.r;
      for (var i = 0; i < l.length; i++) {
        this.L[this.w] = l[i];
        this.R[this.w] = r[i];
        this.w = (this.w + 1) % this.n;
      }
    };
  }

  avail() {
    return (this.w - this.r + this.n) % this.n;
  }

  process(ins, outs) {
    var o = outs[0];
    var L = o[0];
    var R = o[1] || o[0];
    var f = L.length;
    var a = this.avail();
    if (!this.primed && a >= this.target) this.primed = true;
    if (this.primed && a > this.max) {
      this.r = (this.w - this.target + this.n) % this.n;
      a = this.target;
    }
    if (this.primed && a >= f) {
      for (var i = 0; i < f; i++) {
        L[i] = this.L[this.r];
        R[i] = this.R[this.r];
        var m = Math.abs(L[i]) > Math.abs(R[i]) ? Math.abs(L[i]) : Math.abs(R[i]);
        if (m > this.peak) this.peak = m;
        this.r = (this.r + 1) % this.n;
      }
    } else {
      L.fill(0);
      if (R !== L) R.fill(0);
      if (this.primed) this.primed = false;
    }
    if ((this.t += f) >= sampleRate / 8) {
      this.port.postMessage({ level: this.peak, buffered: a / sampleRate, playing: this.primed });
      this.t = 0;
      this.peak = 0;
    }
    return true;
  }
}

registerProcessor("mpc-audio", MPCAudioProcessor);
