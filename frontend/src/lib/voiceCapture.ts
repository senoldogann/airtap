/** One gesture owns one capture. A normal release can submit; an interruption must never submit. */
export type CapturePhase = 'idle' | 'starting' | 'listening' | 'finishing'
export interface VoiceHold { release(): void; cancel(): void }
export interface CaptureEvents {
  phase(phase: CapturePhase): void
  preview(text: string): void
  level(rms: number): void
  finish(problem?: string): void
}
export interface BrowserRecognition {
  lang: string
  interimResults: boolean
  continuous: boolean
  onstart: (() => void) | null
  onresult: ((event: { results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  stop(): void
  abort(): void
}
export const disconnected = 'Mac bağlantısı kesildi. Bağlantı geri geldiğinde yeniden konuş.'
const noSpeech = 'Ses algılanmadı. Mikrofonu basılı tutup tekrar konuş.'
const permission = 'Mikrofon izni verilmedi. Safari’de bu site için mikrofon ve konuşma tanıma izinlerini kontrol et.'
export function voiceProblem(code: string): string {
  switch (code) {
    case 'not-allowed': case 'service-not-allowed': case 'NotAllowedError': case 'SecurityError': return permission
    case 'no-speech': return noSpeech
    case 'audio-capture': case 'NotFoundError': case 'NotReadableError': return 'Mikrofon kullanılamıyor. Ses girişini kontrol edip tekrar dene.'
    case 'language-not-supported': return 'Konuşma tanıma servisi seçilen dili desteklemiyor. Yazarak gönderebilirsin.'
    case 'network': return 'Konuşma tanıma servisine ulaşılamadı. Bağlantını kontrol et veya yazarak gönder.'
    default: return 'Sesli giriş başlatılamadı veya kesildi. Tekrar dene ya da yazarak gönder.'
  }
}

export function browserHold(rec: BrowserRecognition, events: CaptureEvents, send: (text: string) => boolean): VoiceHold {
  let active = true
  let started = false
  let released = false
  let ended = false
  let final = ''
  let timer: ReturnType<typeof setTimeout> | undefined
  function finish(problem?: string) {
    if (!active) return
    active = false
    clearTimeout(timer)
    try { if (!ended) rec.abort() } catch { /* a stopped recognizer has nothing to abort */ }
    events.finish(problem)
  }
  function submit() {
    try { finish(final ? (send(final) ? undefined : disconnected) : noSpeech) } catch { finish(disconnected) }
  }
  rec.continuous = true
  rec.interimResults = true
  rec.onstart = () => {
    if (!active) return
    started = true
    events.phase('listening')
  }
  rec.onresult = ({ results }) => {
    if (!active || ended) return
    const parts = Array.from(results)
    final = parts.filter(item => item.isFinal).map(item => item[0].transcript.trim()).filter(Boolean).join(' ')
    events.preview(parts.map(item => item[0].transcript.trim()).filter(Boolean).join(' '))
  }
  rec.onerror = event => finish(voiceProblem(event.error))
  rec.onend = () => {
    if (!active) return
    ended = true
    if (released) submit()
    else if (!final) finish(noSpeech)
    else events.phase('finishing')
  }
  try { rec.start() } catch { finish(voiceProblem('start')) }
  return {
    release() {
      if (!active || released) return
      released = true
      if (!started) return finish('Mikrofon hazır olmadan bıraktın. Tekrar basılı tutup konuş.')
      if (ended) return submit()
      events.phase('finishing')
      timer = setTimeout(() => finish('Konuşma tanıma yanıt vermedi. Tekrar dene.'), 5000)
      try { rec.stop() } catch { finish(voiceProblem('stop')) }
    },
    cancel: () => finish(),
  }
}
