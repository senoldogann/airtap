/** AudioWorklet source, loaded as a same-origin Blob by the permission-gated capture session. */
export const PCM_WORKLET_CODE = `
class Pcm16kProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.phase = 0;
    this.prev = 0;
    this.out = new Int16Array(640);
    this.outIdx = 0;
    this.sumSq = 0;
    this.closed = false;
    this.port.onmessage = ({ data }) => {
      if (data !== 'flush' || this.closed) return;
      this.closed = true;
      if (this.outIdx) {
        const buf = this.out.buffer.slice(0, this.outIdx * 2);
        this.port.postMessage({ pcm: buf, rms: Math.sqrt(this.sumSq / this.outIdx) }, [buf]);
      }
      this.port.postMessage({ flushed: true });
    };
  }
  process(inputs) {
    if (this.closed) return false;
    const input = inputs[0]?.[0];
    if (!input || input.length === 0) return true;
    while (this.phase < input.length) {
      const i0 = Math.floor(this.phase);
      const frac = this.phase - i0;
      const s0 = i0 === 0 ? this.prev : input[i0 - 1];
      const s1 = input[i0];
      const interp = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
      this.sumSq += interp * interp;
      this.out[this.outIdx++] = interp < 0 ? interp * 0x8000 : interp * 0x7fff;
      if (this.outIdx >= 640) {
        const rms = Math.sqrt(this.sumSq / 640);
        const buf = this.out.buffer.slice(0);
        this.port.postMessage({ pcm: buf, rms }, [buf]);
        this.outIdx = 0;
        this.sumSq = 0;
      }
      this.phase += this.ratio;
    }
    this.prev = input[input.length - 1];
    this.phase -= input.length;
    return true;
  }
}
registerProcessor("pcm16k-processor", Pcm16kProcessor);
`
