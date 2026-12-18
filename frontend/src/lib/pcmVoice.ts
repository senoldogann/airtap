import { type CaptureEvents, type VoiceHold, disconnected, voiceProblem } from './voiceCapture'
import { PCM_WORKLET_CODE } from './pcmWorklet'

function abToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let bin = ''
  for (let i = 0; i < bytes.byteLength; i++) bin += String.fromCharCode(bytes[i])
  return btoa(bin)
}

/** The OPEN socket is captured once; a reconnect must never inherit sound or finish another hold. */
export function pcmHold(ctx: AudioContext, socket: WebSocket, events: CaptureEvents): VoiceHold {
  let active = true
  let opened = false
  let draining = false
  let stream: MediaStream | undefined
  let node: AudioWorkletNode | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  const stopTracks = () => stream?.getTracks().forEach(track => track.stop())
  const send = (type: string, payload = {}) => {
    if (socket.readyState !== WebSocket.OPEN) throw new Error(disconnected)
    socket.send(JSON.stringify({ type, payload }))
  }
  function finish(problem?: string) {
    if (!active) return
    active = false
    clearTimeout(timer)
    stopTracks()
    if (node) { node.port.onmessage = null; node.disconnect() }
    void ctx.close().catch(() => {})
    // Closing this hold's socket tells the Mac to discard the utterance (voice_drop).
    // audio_end means *submit*, and global stop would interrupt unrelated work.
    if (opened && socket.readyState === WebSocket.OPEN) socket.close()
    events.finish(problem)
  }
  async function start() {
    // Start both requests in the user gesture, before the first await. Permission may outlive the hold.
    const running = ctx.resume().then(() => true, () => false)
    const acquired = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    if (!active) { acquired.getTracks().forEach(track => track.stop()); return }
    stream = acquired
    if (!(await running)) { finish(voiceProblem('AudioContext')); return }
    if (!active) return
    const url = URL.createObjectURL(new Blob([PCM_WORKLET_CODE], { type: 'application/javascript' }))
    try { await ctx.audioWorklet.addModule(url) } finally { URL.revokeObjectURL(url) }
    if (!active) return

    const source = ctx.createMediaStreamSource(stream)
    node = new AudioWorkletNode(ctx, 'pcm16k-processor')
    const gain = ctx.createGain()
    gain.gain.value = 0
    node.port.onmessage = ({ data }: MessageEvent<{ pcm?: ArrayBuffer; rms: number; flushed?: boolean }>) => {
      if (!active) return
      try {
        if (data.pcm) {
          send('audio_chunk', { pcm_b64: abToBase64(data.pcm), sample_rate: 16000 })
          if (!draining) events.level(data.rms)
        } else if (draining && data.flushed) {
          send('audio_end')
          opened = false
          finish()
        }
      } catch { finish(disconnected) }
    }
    node.onprocessorerror = () => finish(voiceProblem('AudioWorklet'))
    for (const track of stream.getAudioTracks()) track.addEventListener('ended', () => {
      if (!draining) finish(voiceProblem('audio-capture'))
    }, { once: true })
    source.connect(node)
    node.connect(gain)
    gain.connect(ctx.destination)
    send('voice_start')
    opened = true
    events.phase('listening')
  }
  void start().catch((e: unknown) => finish(e instanceof Error && e.message === disconnected
    ? disconnected : voiceProblem(e instanceof Error ? e.name : 'capture')))
  return {
    release() {
      if (!active || draining) return
      if (!opened || !node) return finish('Mikrofon hazır olmadan bıraktın. Tekrar basılı tutup konuş.')
      draining = true
      stopTracks()
      events.phase('finishing')
      // A stalled processor must not keep the hold (or its socket) open indefinitely.
      timer = setTimeout(() => finish('Ses tamamlanamadı. Tekrar basılı tutup konuş.'), 1000)
      try { node.port.postMessage('flush') } catch { finish(voiceProblem('AudioWorklet')) }
    },
    cancel: () => finish(),
  }
}
