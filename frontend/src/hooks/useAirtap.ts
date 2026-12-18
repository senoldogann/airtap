import { useCallback, useEffect, useRef, useState } from 'react'
import { type AgentCursorEvent, parseAgentCursorEvent } from '../lib/cursorMotion'
import {
  CLOSE_BEHIND,
  CLOSE_REPLACED,
  CLOSE_UNSUPPORTED,
  H264Decoder,
  type StreamCodec,
  canDecodeH264,
} from '../lib/h264'
import { type PlannerOption, parsePlannerOptions } from '../lib/planners'
import type { ProfileState } from '../components/ProfileEditor'
import { speakOnDevice, stopSpeakingOnDevice } from '../lib/spokenResult'

declare global {
  interface Window {
    __AIRTAP_TOKEN__?: string
    webkitAudioContext?: typeof AudioContext
    SpeechRecognition?: new () => SpeechRecognitionLike
    webkitSpeechRecognition?: new () => SpeechRecognitionLike
  }
}

interface SpeechRecognitionLike {
  lang: string
  interimResults: boolean
  onstart: (() => void) | null
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null
  onerror: (() => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
}

interface SpeechRecognitionEventLike {
  resultIndex: number
  results: ArrayLike<{
    isFinal: boolean
    0: { transcript: string }
  }>
}

export interface HelloState {
  hostname: string
  pairingUrl: string
  screenW: number
  screenH: number
  connectedClients: number
  escArmed: boolean
  dryRun: boolean
  allowLiveMode: boolean
  yoloMode: boolean
  demoMode: boolean
  deciderModel: string
  plannerModel: string
  smartPlannerModel: string
  /** The running choice's id; null for a planner pinned on the command line. */
  plannerChoice: string | null
  plannerOptions: PlannerOption[]
  liveModel: string
  liveVoiceAvailable: boolean
}

export interface TouchTarget {
  x_norm: number
  y_norm: number
  screen_x: number
  screen_y: number
  resolved_ax_id?: string | null
  resolved_label?: string | null
  bbox_norm?: number[] | null
}

export interface StepItem {
  id: string
  status: 'pending' | 'running' | 'done' | 'paused' | 'failed' | 'aborted' | 'skipped'
  detail: string
  ms: number
}

export interface ApprovalItem {
  approval_id: string
  title: string
  detail: string
  timeout_s: number
}

const VALID_STATUSES = new Set(['pending', 'running', 'done', 'paused', 'failed', 'aborted', 'skipped'])

const PCM_WORKLET_CODE = `
class Pcm16kProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.phase = 0;
    this.prev = 0;
    this.out = new Int16Array(640);
    this.outIdx = 0;
    this.sumSq = 0;
  }
  process(inputs) {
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

function resolveToken(storageKey: string, stripQuery: boolean): string {
  const params = new URLSearchParams(window.location.search)
  const urlToken = params.get('token')
  const injected = window.__AIRTAP_TOKEN__ || ''
  const resolvedInjected = injected && !injected.startsWith('__') ? injected : ''
  let stored = ''
  try {
    stored = window.localStorage.getItem(storageKey) || ''
  } catch {
    stored = ''
  }
  const token = urlToken || resolvedInjected || stored || ''
  if (token) {
    try {
      window.localStorage.setItem(storageKey, token)
    } catch {
      // ignore storage errors in private browsing
    }
  }
  if (stripQuery && urlToken && window.history.replaceState) {
    try {
      window.history.replaceState({}, '', window.location.pathname)
    } catch {
      // ignore
    }
  }
  return token
}

function abToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let bin = ''
  for (let i = 0; i < bytes.byteLength; i++) bin += String.fromCharCode(bytes[i])
  return btoa(bin)
}

export function useAirtap(options: { mode: 'desktop' | 'mobile'; enableStream: boolean; ttsEnabled?: boolean }) {
  const [token] = useState(() =>
    resolveToken(options.mode === 'mobile' ? 'airtap_token' : 'airtap_desktop_token', options.mode === 'mobile'),
  )
  const [connected, setConnected] = useState(false)
  const [authError, setAuthError] = useState(false)
  const [hello, setHello] = useState<HelloState>({
    hostname: 'Mac',
    pairingUrl: '',
    screenW: 1710,
    screenH: 1112,
    connectedClients: 1,
    escArmed: false,
    dryRun: true,
    allowLiveMode: false,
    yoloMode: false,
    demoMode: false,
    deciderModel: 'gemini-decision-2',
    plannerModel: '',
    smartPlannerModel: '',
    plannerChoice: null,
    plannerOptions: [],
    liveModel: 'browser-stt',
    liveVoiceAvailable: false,
  })
  const [runActive, setRunActive] = useState(false)
  const [statusMessage, setStatusMessage] = useState('Hazır')
  const [ribbonVisible, setRibbonVisible] = useState(false)
  const [d2Ms, setD2Ms] = useState<number | null>(null)
  const [cachePct, setCachePct] = useState<number | null>(null)
  const [totalCost, setTotalCost] = useState(0)
  const [lastRunMs, setLastRunMs] = useState<number | null>(null)
  const [fps, setFps] = useState(0)
  const [hasFrame, setHasFrame] = useState(false)
  const [streamStatus, setStreamStatus] = useState<'connecting' | 'live' | 'interrupted' | 'replaced' | 'unauthorized'>('connecting')
  const [streamCodec, setStreamCodec] = useState<StreamCodec>('jpeg')
  const [steps, setSteps] = useState<StepItem[]>([])
  const [profile, setProfile] = useState<ProfileState>({ text: null, maxChars: 4000, error: null })
  const [pinnedTouch, setPinnedTouch] = useState<TouchTarget | null>(null)
  // Where the Mac's pointer was when the phone last asked (trackpad mode starts from it).
  const [macPointer, setMacPointer] = useState<{ x: number; y: number } | null>(null)
  const [agentCursor, setAgentCursor] = useState<AgentCursorEvent | null>(null)
  const [approval, setApproval] = useState<ApprovalItem | null>(null)
  const [approvalRemain, setApprovalRemain] = useState(45)
  const [listening, setListening] = useState(false)
  const [speechDetected, setSpeechDetected] = useState(false)
  const [interimVoice, setInterimVoice] = useState('')
  const [keyboardOpen, setKeyboardOpen] = useState(false)
  const [voiceState, setVoiceState] = useState<'idle' | 'connected' | 'reconnecting' | 'error'>('idle')

  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  // The phone remounts the canvas when it rotates (portrait and landscape are different layouts). A
  // still screen sends no new H.264 frame, so the new canvas would stay blank: copy the last picture over.
  // Unmounting keeps the old element in the ref until its successor mounts.
  const attachCanvas = useCallback((el: HTMLCanvasElement | null) => {
    if (!el) return
    const prev = canvasRef.current
    if (prev && prev !== el && prev.width > 0 && prev.height > 0) {
      el.width = prev.width
      el.height = prev.height
      el.getContext('2d', { alpha: false, desynchronized: true })?.drawImage(prev, 0, 0)
    }
    canvasRef.current = el
  }, [])
  const shellRef = useRef<HTMLDivElement | null>(null)
  const voiceOrbRef = useRef<HTMLDivElement | null>(null)
  const ctrlWSRef = useRef<WebSocket | null>(null)
  const streamWSRef = useRef<WebSocket | null>(null)
  const pendingBlobRef = useRef<Blob | null>(null)
  // Chosen once per page: H.264 when the phone decodes it (decision 0002), else JPEG.
  const codecRef = useRef<StreamCodec | null>(null)
  const decoderFailsRef = useRef(0)
  const drainingRef = useRef(false)
  const frameWindowRef = useRef(0)
  const fpsTickRef = useRef(performance.now())
  const ribbonTimerRef = useRef<number | null>(null)
  const runActiveRef = useRef(false)
  const liveVoiceRef = useRef(false)
  const pinnedTouchRef = useRef<TouchTarget | null>(null)
  const listeningRef = useRef(false)
  const speechDetectedRef = useRef(false)
  // True while the mic button is held: a release during the async mic setup ends the utterance there.
  const voiceHeldRef = useRef(false)
  const ttsEnabledRef = useRef(Boolean(options.ttsEnabled))

  // Audio playback & capture refs
  const playbackCtxRef = useRef<AudioContext | null>(null)
  const playbackGainRef = useRef<GainNode | null>(null)
  const nextPlayTimeRef = useRef(0)
  const activeNodesRef = useRef<Set<AudioBufferSourceNode>>(new Set())
  const micStreamRef = useRef<MediaStream | null>(null)
  const micCtxRef = useRef<AudioContext | null>(null)
  const micWorkletRef = useRef<AudioWorkletNode | null>(null)
  const micGainRef = useRef<GainNode | null>(null)
  const recRef = useRef<SpeechRecognitionLike | null>(null)

  useEffect(() => {
    runActiveRef.current = runActive
  }, [runActive])

  useEffect(() => {
    liveVoiceRef.current = hello.liveVoiceAvailable
  }, [hello.liveVoiceAvailable])

  useEffect(() => {
    pinnedTouchRef.current = pinnedTouch
  }, [pinnedTouch])

  useEffect(() => {
    ttsEnabledRef.current = Boolean(options.ttsEnabled)
    if (!options.ttsEnabled) stopSpeakingOnDevice()
  }, [options.ttsEnabled])

  const showRibbon = useCallback((text: string, persist = false) => {
    setStatusMessage(text)
    setRibbonVisible(true)
    if (ribbonTimerRef.current) window.clearTimeout(ribbonTimerRef.current)
    if (!persist && !runActiveRef.current) {
      ribbonTimerRef.current = window.setTimeout(() => setRibbonVisible(false), 4500)
    }
  }, [])

  const sendCtrl = useCallback((type: string, payload: Record<string, unknown> = {}) => {
    const ws = ctrlWSRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type, payload }))
      return true
    }
    return false
  }, [])

  const ensurePlaybackCtx = useCallback(() => {
    const AC = window.AudioContext || window.webkitAudioContext
    if (!AC) return null
    if (!playbackCtxRef.current) {
      const ctx = new AC()
      const gain = ctx.createGain()
      gain.gain.value = 1.0
      gain.connect(ctx.destination)
      playbackCtxRef.current = ctx
      playbackGainRef.current = gain
      nextPlayTimeRef.current = ctx.currentTime
    }
    if (playbackCtxRef.current.state === 'suspended') {
      playbackCtxRef.current.resume().catch(() => {})
    }
    return playbackCtxRef.current
  }, [])

  const unlockAudioInGesture = useCallback(() => {
    try {
      const ctx = ensurePlaybackCtx()
      if (!ctx) return
      const buf = ctx.createBuffer(1, 1, ctx.sampleRate)
      const src = ctx.createBufferSource()
      src.buffer = buf
      src.connect(playbackGainRef.current || ctx.destination)
      src.start(0)
    } catch {
      // ignore
    }
  }, [ensurePlaybackCtx])

  const flushAudioPlayback = useCallback(() => {
    const ctx = playbackCtxRef.current
    const gain = playbackGainRef.current
    if (ctx && gain) {
      try {
        const now = ctx.currentTime
        gain.gain.cancelScheduledValues(now)
        gain.gain.setValueAtTime(gain.gain.value, now)
        gain.gain.linearRampToValueAtTime(0.0, now + 0.015)
      } catch {
        // ignore
      }
    }
    for (const src of activeNodesRef.current) {
      try {
        src.stop(ctx ? ctx.currentTime + 0.018 : 0)
      } catch {
        // ignore
      }
      try {
        src.disconnect()
      } catch {
        // ignore
      }
    }
    activeNodesRef.current.clear()
    if (ctx) {
      nextPlayTimeRef.current = ctx.currentTime + 0.02
      if (gain) {
        try {
          gain.gain.setValueAtTime(1.0, ctx.currentTime + 0.02)
        } catch {
          // ignore
        }
      }
    } else {
      nextPlayTimeRef.current = 0
    }
  }, [])

  const playPcm24k = useCallback(
    (base64Str: string) => {
      try {
        const pCtx = ensurePlaybackCtx()
        if (!pCtx) return

        const bin = atob(base64Str)
        const bytes = new Uint8Array(bin.length)
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
        const view = new DataView(bytes.buffer)
        const samples = Math.floor(bytes.byteLength / 2)
        if (samples === 0) return

        const buf = pCtx.createBuffer(1, samples, 24000)
        const ch = buf.getChannelData(0)
        // Zero per-chunk fading: sample-accurate concatenation eliminates 25Hz crackling!
        for (let i = 0; i < samples; i++) {
          ch[i] = view.getInt16(i * 2, true) / 32768.0
        }

        const src = pCtx.createBufferSource()
        src.buffer = buf
        const dest = playbackGainRef.current || pCtx.destination
        src.connect(dest)
        activeNodesRef.current.add(src)
        src.onended = () => activeNodesRef.current.delete(src)

        const now = pCtx.currentTime
        // 180ms initial jitter buffer for the first chunk of a turn; exact back-to-back thereafter
        const startAt = nextPlayTimeRef.current <= now + 0.015 ? now + 0.18 : nextPlayTimeRef.current
        if (playbackGainRef.current && nextPlayTimeRef.current <= now + 0.015) {
          playbackGainRef.current.gain.setValueAtTime(1.0, startAt)
        }
        src.start(startAt)
        nextPlayTimeRef.current = startAt + buf.duration
      } catch {
        // ignore audio decode error
      }
    },
    [ensurePlaybackCtx],
  )

  const upsertStep = useCallback((id: string, statusRaw: string, detail: string, ms: number) => {
    const safeStatus = (VALID_STATUSES.has(statusRaw) ? statusRaw : 'pending') as StepItem['status']
    setSteps((prev) => {
      const idx = prev.findIndex((s) => s.id === id)
      if (idx >= 0) {
        const next = [...prev]
        next[idx] = { id, status: safeStatus, detail: detail || next[idx].detail, ms: ms || next[idx].ms }
        return next
      }
      return [{ id, status: safeStatus, detail, ms }, ...prev].slice(0, 60)
    })
  }, [])

  // Countdown timer for active Risk-2 approval
  useEffect(() => {
    if (!approval) return
    setApprovalRemain(Math.max(1, Number(approval.timeout_s || 45)))
    const id = window.setInterval(() => {
      setApprovalRemain((r) => Math.max(0, r - 1))
    }, 1000)
    return () => window.clearInterval(id)
  }, [approval])

  // iOS soft-keyboard visualViewport lock: write CSS vars directly to shellRef (NEVER documentElement.style so Liquid Glass MutationObserver never invalidates!)
  useEffect(() => {
    const vv = window.visualViewport
    if (!vv) return
    const updateViewport = () => {
      const kbOffset = Math.max(0, window.innerHeight - vv.height - vv.offsetTop)
      const el = shellRef.current
      if (el) {
        el.style.setProperty('--vvh', `${Math.round(vv.height)}px`)
        el.style.setProperty('--vvt', `${Math.max(0, Math.round(vv.offsetTop))}px`)
        el.style.setProperty('--kb', `${Math.round(kbOffset)}px`)
      }
      setKeyboardOpen(window.innerHeight - vv.height > 120)
    }
    updateViewport()
    vv.addEventListener('resize', updateViewport)
    vv.addEventListener('scroll', updateViewport)
    return () => {
      vv.removeEventListener('resize', updateViewport)
      vv.removeEventListener('scroll', updateViewport)
    }
  }, [])

  // Control WebSocket lifecycle with 5s ping / 12s watchdog & instant Safari resume
  useEffect(() => {
    let closed = false
    let retryMs = 600
    let retryTimer: number | null = null
    let lastActivityMs = performance.now()
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'

    const connect = (forceReset = false) => {
      if (closed) return
      const existing = ctrlWSRef.current
      if (existing) {
        if (!forceReset && (existing.readyState === WebSocket.OPEN || existing.readyState === WebSocket.CONNECTING)) {
          return
        }
        try {
          existing.close()
        } catch {
          // ignore
        }
        ctrlWSRef.current = null
      }
      const ws = new WebSocket(`${proto}//${window.location.host}/ws/control?token=${encodeURIComponent(token)}`)
      ctrlWSRef.current = ws
      lastActivityMs = performance.now()

      ws.onopen = () => {
        retryMs = 600
        lastActivityMs = performance.now()
        setConnected(true)
        setAuthError(false)
        // Asked on every connect: a request sent while the socket was still opening (or reconnecting) is lost,
        // and the settings sheet's profile box would wait for it forever.
        ws.send(JSON.stringify({ type: 'profile_get', payload: {} }))
      }

      ws.onclose = (ev) => {
        if (ctrlWSRef.current === ws) ctrlWSRef.current = null
        setConnected(false)
        if (ev.code === 4401 || ev.code === 4403) {
          setAuthError(true)
          showRibbon('Oturum sona erdi · Yeni QR okut', true)
          return
        }
        if (!closed) {
          if (retryTimer) window.clearTimeout(retryTimer)
          retryTimer = window.setTimeout(() => connect(false), retryMs)
          retryMs = Math.min(6000, Math.round(retryMs * 1.5))
        }
      }

      ws.onmessage = (ev) => {
        lastActivityMs = performance.now()
        let msg: { type?: string; payload?: Record<string, unknown> }
        try {
          msg = JSON.parse(ev.data)
        } catch {
          return
        }
        if (msg.type === 'pong') return
        const p = (msg.payload || {}) as Record<string, unknown>

        if (msg.type === 'hello') {
          setHello({
            hostname: String(p.hostname || 'Mac').split('.')[0],
            pairingUrl: String(p.pairing_url || ''),
            screenW: Number(p.screen_w || 1710),
            screenH: Number(p.screen_h || 1112),
            connectedClients: Number(p.connected_clients || 1),
            escArmed: Boolean(p.esc_armed),
            dryRun: Boolean(p.dry_run),
            allowLiveMode: Boolean(p.allow_live_mode),
            yoloMode: Boolean(p.yolo_mode),
            demoMode: Boolean(p.demo_mode),
            deciderModel: String(p.decider_model || 'gemini-decision-2'),
            plannerModel: String(p.planner_model || ''),
            smartPlannerModel: String(p.smart_planner_model || ''),
            plannerChoice: typeof p.planner_choice === 'string' ? p.planner_choice : null,
            plannerOptions: parsePlannerOptions(p.planner_choices, p.planner_unavailable),
            liveModel: String(p.live_model || 'browser-stt'),
            liveVoiceAvailable: Boolean(p.live_voice_available),
          })
          const pending = p.pending_approvals as ApprovalItem[] | undefined
          if (Array.isArray(pending) && pending.length > 0) {
            setApproval(pending[0])
          }
        } else if (msg.type === 'profile') {
          setProfile({ text: String(p.text ?? ''), maxChars: Number(p.max_chars || 4000), error: null })
        } else if (msg.type === 'profile_error') {
          setProfile((prev) => ({ ...prev, error: String(p.message || 'Kaydedilemedi') }))
        } else if (msg.type === 'planner_changed') {
          setHello((prev) => ({
            ...prev,
            plannerModel: String(p.planner_model || ''),
            smartPlannerModel: String(p.smart_planner_model || ''),
            plannerChoice: typeof p.planner_choice === 'string' ? p.planner_choice : null,
          }))
        } else if (msg.type === 'clients_changed') {
          setHello((prev) => ({ ...prev, connectedClients: Number(p.connected_clients || 1) }))
        } else if (msg.type === 'voice_state') {
          const st = String(p.state || 'idle')
          if (st === 'connected' || st === 'reconnecting' || st === 'error') {
            setVoiceState(st)
          }
          if (st === 'error' && p.detail) {
            showRibbon(String(p.detail), false)
          } else if (st === 'reconnecting') {
            showRibbon('Ses oturumu yenileniyor...', false)
          }
        } else if (msg.type === 'agent_cursor') {
          setAgentCursor(parseAgentCursorEvent(p))
        } else if (msg.type === 'pointer_at') {
          setMacPointer({ x: Number(p.x_norm), y: Number(p.y_norm) })
        } else if (msg.type === 'touch_resolved') {
          setPinnedTouch(p as unknown as TouchTarget)
        } else if (msg.type === 'telemetry') {
          if (p.phase === 'reflex' || p.phase === 'checkpoint') {
            setD2Ms(Number(p.latency_ms ?? 0))
          }
          if (p.phase === 'plan' || p.phase === 'cache') {
            setCachePct(Math.round(Number(p.cache_hit_pct ?? 0)))
          }
          if (typeof p.cost_usd === 'number') {
            setTotalCost((c) => c + (p.cost_usd as number))
          }
        } else if (msg.type === 'run_accepted') {
          setRunActive(true)
          showRibbon(String(p.goal || 'Planlanıyor...').slice(0, 56), true)
        } else if (msg.type === 'plan_started') {
          setRunActive(true)
          const planSteps = (p.steps as Array<{ id: string; op: string; label?: string }>) || []
          for (const s of planSteps) {
            upsertStep(s.id, 'pending', `${s.op}: ${s.label || s.op}`, 0)
          }
          showRibbon(String(p.summary || p.goal || 'Çalışıyor...'), true)
        } else if (msg.type === 'step_update') {
          const st = String(p.status || 'pending')
          const detail = String(p.detail || st)
          upsertStep(String(p.step_id || ''), st, detail, Number(p.duration_ms || 0))
          showRibbon(detail, runActiveRef.current || st === 'paused')
        } else if (msg.type === 'approval_required') {
          setApproval({
            approval_id: String(p.approval_id || ''),
            title: String(p.title || 'Kritik Aksiyon'),
            detail: String(p.detail || ''),
            timeout_s: Number(p.timeout_s || 45),
          })
          if (navigator.vibrate) navigator.vibrate([40, 30, 40])
        } else if (msg.type === 'assistant_interrupted') {
          flushAudioPlayback()
          stopSpeakingOnDevice()
        } else if (msg.type === 'user_heard') {
          if (p.text) showRibbon(`Sen: ${String(p.text)}`, false)
        } else if (msg.type === 'assistant_say') {
          const hasServerAudio = typeof p.audio_b64 === 'string' && p.audio_b64.length > 0
          if (hasServerAudio) playPcm24k(p.audio_b64 as string)
          if (typeof p.text === 'string' && p.text) {
            showRibbon(p.text, false)
            if (options.mode === 'mobile' && !hasServerAudio) {
              speakOnDevice(p.text, ttsEnabledRef.current)
            }
          }
        } else if (msg.type === 'run_finished') {
          setRunActive(false)
          setApproval(null)
          const ms = Number(p.total_ms || 0)
          setLastRunMs(ms)
          const status = String(p.status || 'completed')
          const suffix = p.saved_routine ? ' · $0 Rutin' : ''
          const labels: Record<string, string> = {
            aborted: 'Durduruldu',
            denied: 'İptal edildi',
            failed: p.error ? `Hata: ${String(p.error)}` : 'Başarısız',
            needs_clarification: 'Netleştirme bekleniyor',
            dry_run_done: 'Dry-Run Tamamlandı',
            completed: 'Tamamlandı',
          }
          const resultLabel = labels[status] || status
          showRibbon(`${resultLabel} · ${ms}ms${suffix}`, status === 'failed')
          if (options.mode === 'mobile' && (status !== 'completed' || !window.speechSynthesis?.speaking)) {
            speakOnDevice(resultLabel, ttsEnabledRef.current)
          }
          setPinnedTouch(null)
        }
      }
    }

    connect(false)

    // 5s heartbeat ping + 12s dead-socket watchdog
    const pingInterval = window.setInterval(() => {
      const ws = ctrlWSRef.current
      if (!ws) return
      if (ws.readyState === WebSocket.OPEN) {
        if (performance.now() - lastActivityMs > 12000) {
          connect(true)
          return
        }
        try {
          ws.send(JSON.stringify({ type: 'ping', payload: {} }))
        } catch {
          connect(true)
        }
      }
    }, 5000)

    const onResume = () => {
      if (document.visibilityState === 'hidden') return
      const stale = performance.now() - lastActivityMs > 8000
      connect(stale)
    }
    document.addEventListener('visibilitychange', onResume)
    window.addEventListener('online', onResume)
    window.addEventListener('pageshow', onResume)

    return () => {
      closed = true
      stopSpeakingOnDevice()
      window.clearInterval(pingInterval)
      document.removeEventListener('visibilitychange', onResume)
      window.removeEventListener('online', onResume)
      window.removeEventListener('pageshow', onResume)
      if (retryTimer) window.clearTimeout(retryTimer)
      ctrlWSRef.current?.close()
      ctrlWSRef.current = null
    }
  }, [options.mode, token, showRibbon, upsertStep, flushAudioPlayback, playPcm24k])

  // Binary Live Stream WebSocket lifecycle (fixed GPU canvas size + post-draw ack + 10s ping/22s watchdog)
  useEffect(() => {
    if (!options.enableStream) {
      setFps(0)
      setHasFrame(false)
      setStreamStatus('connecting')
      return
    }
    let closed = false
    let retryMs = 600
    let retryTimer: number | null = null
    let lastStreamMs = performance.now()
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'

    const countFrame = () => {
      frameWindowRef.current += 1
      const now = performance.now()
      if (now - fpsTickRef.current >= 1000) {
        setFps(Math.round((frameWindowRef.current * 1000) / (now - fpsTickRef.current)))
        frameWindowRef.current = 0
        fpsTickRef.current = now
      }
    }

    const isCurrentStream = (ws: WebSocket | null): ws is WebSocket =>
      !closed && ws !== null && streamWSRef.current === ws && ws.readyState === WebSocket.OPEN

    const ackFrame = (ws: WebSocket) => {
      if (!isCurrentStream(ws)) return
      try {
        ws.send('ack')
      } catch {
        // the socket is closing; onclose reconnects
      }
    }

    // H.264: draw each decoded frame as soon as it exists (no rAF gate: every frame must be decoded in
    // order), then ack it to the socket that carried it.
    const drawVideoFrame = (frame: VideoFrame, ws: WebSocket) => {
      if (!isCurrentStream(ws)) {
        frame.close()
        return
      }
      const canvas = canvasRef.current
      if (canvas) {
        // displayWidth, not codedWidth: the coded size is padded to 16 px and would shift touch mapping.
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth
          canvas.height = frame.displayHeight
        }
        const c = canvas.getContext('2d', { alpha: false, desynchronized: true })
        c?.drawImage(frame, 0, 0, frame.displayWidth, frame.displayHeight)
        setHasFrame(true)
        setStreamStatus('live')
      }
      frame.close()
      decoderFailsRef.current = 0
      ackFrame(ws)
      countFrame()
    }

    // A decoder error ends this connection; the next one starts on a keyframe. Three in a row without a
    // decoded frame switch this page to JPEG and say so.
    const onDecoderError = (err: Error, ws: WebSocket) => {
      if (!isCurrentStream(ws)) return
      console.warn('H.264 decode failed', err)
      decoderFailsRef.current += 1
      if (decoderFailsRef.current >= 3) {
        codecRef.current = 'jpeg'
        setStreamCodec('jpeg')
        showRibbon('Video çözülemedi; JPEG akışına geçildi')
      }
      ws.close()
    }

    const drainCanvas = async () => {
      if (drainingRef.current) return
      drainingRef.current = true
      try {
        while (pendingBlobRef.current && !closed) {
          const blob = pendingBlobRef.current
          const source = streamWSRef.current
          pendingBlobRef.current = null
          const bmp = await createImageBitmap(blob)
          await new Promise((r) => requestAnimationFrame(r))
          // Decoding and animation-frame scheduling can outlive a disconnected socket.
          if (!isCurrentStream(source)) {
            bmp.close()
            continue
          }
          const canvas = canvasRef.current
          if (canvas) {
            // Draw frames 1:1 at the size the Mac sent: a smaller backing store resampled every frame
            // twice and blurred text, most visibly when zoomed. Reallocate only when the size changes.
            if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
              canvas.width = bmp.width
              canvas.height = bmp.height
            }
            const c = canvas.getContext('2d', { alpha: false, desynchronized: true })
            c?.drawImage(bmp, 0, 0)
            setHasFrame(true)
            setStreamStatus('live')
          }

          // Ack AFTER drawImage for true render-paced backpressure
          ackFrame(source)
          bmp.close()
          countFrame()
        }
      } catch {
        // ignore decode error
      } finally {
        drainingRef.current = false
        if (pendingBlobRef.current && !closed) void drainCanvas()
      }
    }

    const connectStream = (forceReset = false) => {
      if (closed) return
      const existing = streamWSRef.current
      if (existing) {
        if (!forceReset && (existing.readyState === WebSocket.OPEN || existing.readyState === WebSocket.CONNECTING)) {
          return
        }
        try {
          existing.close()
        } catch {
          // ignore
        }
        streamWSRef.current = null
      }
      // A new connection is not live until it actually renders a frame. A still screen can be
      // healthy at 0 fps, so do not infer interruption from the frame rate.
      setStreamStatus('connecting')
      setFps(0)
      frameWindowRef.current = 0
      fpsTickRef.current = performance.now()
      pendingBlobRef.current = null
      const codec = codecRef.current ?? 'jpeg'
      const query = codec === 'h264' ? '&codec=h264' : ''
      const ws = new WebSocket(`${proto}//${window.location.host}/ws/stream?token=${encodeURIComponent(token)}${query}`)
      ws.binaryType = codec === 'h264' ? 'arraybuffer' : 'blob'
      const decoder =
        codec === 'h264'
          ? new H264Decoder(
              (frame) => drawVideoFrame(frame, ws),
              (err) => onDecoderError(err, ws),
            )
          : null
      streamWSRef.current = ws
      lastStreamMs = performance.now()

      ws.onopen = () => {
        if (!isCurrentStream(ws)) return
        retryMs = 600
        lastStreamMs = performance.now()
      }
      ws.onmessage = (ev) => {
        if (!isCurrentStream(ws)) return
        lastStreamMs = performance.now()
        if (typeof ev.data === 'string') return // pong
        if (decoder) {
          try {
            decoder.push(ev.data as ArrayBuffer)
          } catch (err) {
            onDecoderError(err instanceof Error ? err : new Error(String(err)), ws)
          }
          return
        }
        pendingBlobRef.current = ev.data as Blob
        void drainCanvas()
      }
      ws.onclose = (ev) => {
        decoder?.close()
        if (closed || streamWSRef.current !== ws) return
        streamWSRef.current = null
        setFps(0)
        if (ev.code === 4401 || ev.code === 4403) {
          setStreamStatus('unauthorized')
          return
        }
        // Another page took the video stream; coming back to this one reconnects (onResume).
        if (ev.code === CLOSE_REPLACED) {
          setStreamStatus('replaced')
          return
        }
        setStreamStatus('interrupted')
        if (ev.code === CLOSE_UNSUPPORTED) {
          codecRef.current = 'jpeg'
          setStreamCodec('jpeg')
        }
        const immediate = ev.code === CLOSE_UNSUPPORTED || ev.code === CLOSE_BEHIND
        if (!closed) {
          if (retryTimer) window.clearTimeout(retryTimer)
          const delay = immediate ? 0 : retryMs
          retryTimer = window.setTimeout(() => connectStream(false), delay)
          retryMs = immediate ? 600 : Math.min(6000, Math.max(600, Math.round(retryMs * 1.5)))
        }
      }
    }

    const begin = async () => {
      if (codecRef.current === null) {
        let h264 = false
        if (options.mode === 'mobile') {
          try {
            h264 = await canDecodeH264()
          } catch (err) {
            console.warn('H.264 capability check failed', err)
          }
        }
        codecRef.current = h264 ? 'h264' : 'jpeg'
        setStreamCodec(codecRef.current)
      }
      connectStream(false)
    }
    void begin()

    const streamWatchdog = window.setInterval(() => {
      const ws = streamWSRef.current
      if (!ws) return
      if (ws.readyState === WebSocket.OPEN) {
        if (performance.now() - lastStreamMs > 22000) {
          connectStream(true)
          return
        }
        try {
          ws.send('ping')
        } catch {
          connectStream(true)
        }
      }
    }, 10000)

    const onResume = () => {
      if (document.visibilityState === 'hidden') return
      const stale = performance.now() - lastStreamMs > 12000
      connectStream(stale)
    }
    document.addEventListener('visibilitychange', onResume)
    window.addEventListener('online', onResume)
    window.addEventListener('pageshow', onResume)

    return () => {
      closed = true
      window.clearInterval(streamWatchdog)
      document.removeEventListener('visibilitychange', onResume)
      window.removeEventListener('online', onResume)
      window.removeEventListener('pageshow', onResume)
      if (retryTimer) window.clearTimeout(retryTimer)
      streamWSRef.current?.close()
      streamWSRef.current = null
      pendingBlobRef.current = null
    }
  }, [options.enableStream, options.mode, token, showRibbon])

  const sendCommand = useCallback(
    (goal: string, source: 'text' | 'voice' | 'touch' = 'text', touchOverride?: TouchTarget | null) => {
      unlockAudioInGesture()
      const t = touchOverride !== undefined ? touchOverride : pinnedTouchRef.current
      if (!goal.trim() && !t) return
      sendCtrl('command', { goal: goal.trim(), touch: t, source })
    },
    [sendCtrl, unlockAudioInGesture],
  )

  const previewTouch = useCallback(
    (xNorm: number, yNorm: number) => {
      setPinnedTouch({
        x_norm: xNorm,
        y_norm: yNorm,
        screen_x: Math.round(xNorm * hello.screenW),
        screen_y: Math.round(yNorm * hello.screenH),
        resolved_label: 'Çözümleniyor...',
      })
      if (navigator.vibrate) navigator.vibrate(12)
      sendCtrl('touch_preview', { x_norm: xNorm, y_norm: yNorm })
    },
    [hello.screenH, hello.screenW, sendCtrl],
  )

  const clearTouch = useCallback(() => {
    setPinnedTouch(null)
    sendCtrl('touch_clear')
  }, [sendCtrl])

  const triggerStop = useCallback(
    (reason = 'user_stop') => {
      if (navigator.vibrate) navigator.vibrate(35)
      flushAudioPlayback()
      stopSpeakingOnDevice()
      const sent = sendCtrl('stop', { reason })
      if (!sent) {
        fetch(`/api/stop?token=${encodeURIComponent(token)}`, { method: 'POST' }).catch(() => {})
      }
      setApproval(null)
    },
    [flushAudioPlayback, sendCtrl, token],
  )

  const respondApproval = useCallback(
    (approved: boolean) => {
      if (!approval) return
      if (navigator.vibrate) navigator.vibrate(approved ? 16 : 25)
      sendCtrl('approval_response', { approval_id: approval.approval_id, approved })
      setApproval(null)
    },
    [approval, sendCtrl],
  )

  const setMode = useCallback(
    (mode: 'dry' | 'live' | 'yolo') => {
      sendCtrl('set_mode', { dry_run: mode === 'dry', yolo: mode === 'yolo' })
    },
    [sendCtrl],
  )

  const setPlanner = useCallback(
    (choice: string) => {
      sendCtrl('set_planner', { choice })
    },
    [sendCtrl],
  )

  const saveProfile = useCallback(
    (text: string) => {
      sendCtrl('profile_set', { text })
    },
    [sendCtrl],
  )

  const sendDirectText = useCallback(
    (text: string, enter = false) => {
      sendCtrl('type_direct', { text, enter })
    },
    [sendCtrl],
  )

  const sendDirectKey = useCallback(
    (key: string) => {
      sendCtrl('key_direct', { key })
    },
    [sendCtrl],
  )

  // Direct control: the finger is the Mac's mouse; no model in between.
  const sendPointer = useCallback(
    (phase: 'press' | 'drag' | 'release' | 'move', xNorm: number, yNorm: number, button: 'left' | 'right', clickState: number) => {
      sendCtrl('pointer_direct', { phase, x_norm: xNorm, y_norm: yNorm, button, click_state: clickState })
    },
    [sendCtrl],
  )

  const sendScroll = useCallback(
    (xNorm: number, yNorm: number, dxNorm: number, dyNorm: number) => {
      sendCtrl('scroll_direct', { x_norm: xNorm, y_norm: yNorm, dx_norm: dxNorm, dy_norm: dyNorm })
    },
    [sendCtrl],
  )

  const askPointer = useCallback(() => {
    sendCtrl('pointer_where', {})
  }, [sendCtrl])

  // Live keyboard: text and keys share the pointer's ordered queue on the Mac.
  const sendLiveText = useCallback(
    (text: string) => {
      sendCtrl('text_direct', { text })
    },
    [sendCtrl],
  )

  const sendKeys = useCallback(
    (keys: string[]) => {
      sendCtrl('keys_direct', { keys })
    },
    [sendCtrl],
  )

  const clearSteps = useCallback(() => setSteps([]), [])

  const stopLivePcmVoice = useCallback(() => {
    listeningRef.current = false
    speechDetectedRef.current = false
    setListening(false)
    setSpeechDetected(false)
    voiceOrbRef.current?.style.setProperty('--lvl', '0')
    sendCtrl('audio_end')
    if (micWorkletRef.current) {
      try { micWorkletRef.current.disconnect() } catch { /* ignore */ }
      micWorkletRef.current = null
    }
    if (micGainRef.current) {
      try { micGainRef.current.disconnect() } catch { /* ignore */ }
      micGainRef.current = null
    }
    if (micCtxRef.current) {
      try { void micCtxRef.current.close() } catch { /* ignore */ }
      micCtxRef.current = null
    }
    if (micStreamRef.current) {
      micStreamRef.current.getTracks().forEach((t) => t.stop())
      micStreamRef.current = null
    }
  }, [sendCtrl])

  const stopVoice = useCallback(() => {
    if (micStreamRef.current) stopLivePcmVoice()
    if (recRef.current) recRef.current.stop()
  }, [stopLivePcmVoice])

  const startVoice = useCallback(async () => {
    stopSpeakingOnDevice()
    unlockAudioInGesture()

    if (liveVoiceRef.current && navigator.mediaDevices?.getUserMedia && window.AudioWorkletNode) {
      const AC = window.AudioContext || window.webkitAudioContext
      if (AC) {
        const preCtx = new AC({ latencyHint: 'interactive' })
        preCtx.resume().catch(() => {})
        try {
          const stream = await navigator.mediaDevices.getUserMedia({
            audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
          })
          micStreamRef.current = stream
          // Opens the utterance on the Mac; the next tap (audio_end) sends it.
          sendCtrl('voice_start')
          micCtxRef.current = preCtx
          if (preCtx.state === 'suspended') await preCtx.resume()
          const blobUrl = URL.createObjectURL(new Blob([PCM_WORKLET_CODE], { type: 'application/javascript' }))
          await preCtx.audioWorklet.addModule(blobUrl)
          URL.revokeObjectURL(blobUrl)

          const src = preCtx.createMediaStreamSource(stream)
          const worklet = new AudioWorkletNode(preCtx, 'pcm16k-processor')
          const gain = preCtx.createGain()
          gain.gain.value = 0
          micWorkletRef.current = worklet
          micGainRef.current = gain

          // Stream continuous 16kHz PCM cleanly to Gemini Live's native VAD (zero client sentence-chopping & zero echo self-flush!)
          let first = true
          let noiseFloor = 0.008
          let ringUntil = 0

          worklet.port.onmessage = (ev) => {
            if (!listeningRef.current) return
            const { pcm, rms } = ev.data as { pcm: ArrayBuffer; rms: number }
            const nowMs = performance.now()
            if (first) {
              first = false
              showRibbon('Dinliyorum — bırakınca gönderilir', true)
            }

            // Always stream continuous PCM so Gemini's server-side VAD never gets chopped mid-sentence
            sendCtrl('audio_chunk', { pcm_b64: abToBase64(pcm), sample_rate: 16000 })

            // Purely visual orb feedback via direct DOM ref (0 React re-renders/sec!)
            const assistantSpeaking = activeNodesRef.current.size > 0
            if (!assistantSpeaking && rms < noiseFloor * 2.2) {
              noiseFloor = Math.min(0.025, noiseFloor * 0.96 + rms * 0.04)
            }
            const visualActive = !assistantSpeaking && rms >= Math.max(0.018, noiseFloor * 2.6)
            if (visualActive) ringUntil = nowMs + 320
            const showRing = visualActive || nowMs < ringUntil
            if (showRing !== speechDetectedRef.current) {
              speechDetectedRef.current = showRing
              setSpeechDetected(showRing)
            }
            // Mic level as a CSS variable on the composer: its waves follow the voice with no re-render.
            const lvl = showRing ? Math.min(1, rms * 5.0) : Math.min(0.18, rms * 1.8)
            voiceOrbRef.current?.style.setProperty('--lvl', lvl.toFixed(3))
          }
          src.connect(worklet)
          worklet.connect(gain)
          gain.connect(preCtx.destination)
          listeningRef.current = true
          setListening(true)
          if (navigator.vibrate) navigator.vibrate(15)
          if (!voiceHeldRef.current) stopLivePcmVoice()
          return
        } catch {
          try { void preCtx.close() } catch { /* ignore */ }
          stopLivePcmVoice()
          showRibbon('Live mikrofon başlatılamadı, tarayıcı sesine geçiliyor...', false)
        }
      }
    }

    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!SpeechRec) {
      showRibbon('Sesli giriş için HTTPS (--tunnel) kullan veya yazarak gönder.', false)
      return
    }
    const rec = new SpeechRec()
    recRef.current = rec
    rec.lang = navigator.language?.startsWith('en') ? 'en-US' : 'tr-TR'
    rec.interimResults = true
    rec.onstart = () => {
      if (!voiceHeldRef.current) {
        rec.stop()
        return
      }
      listeningRef.current = true
      setListening(true)
      if (navigator.vibrate) navigator.vibrate(15)
      showRibbon('Dinliyorum...', true)
    }
    rec.onresult = (ev) => {
      let txt = ''
      let isFinal = false
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        txt += ev.results[i][0].transcript
        if (ev.results[i].isFinal) isFinal = true
      }
      setInterimVoice(txt)
      if (isFinal && txt.trim()) {
        sendCommand(txt.trim(), 'voice')
        setInterimVoice('')
      }
    }
    rec.onerror = () => {
      listeningRef.current = false
      setListening(false)
      setInterimVoice('')
    }
    rec.onend = () => {
      listeningRef.current = false
      setListening(false)
      setInterimVoice('')
    }
    rec.start()
  }, [sendCommand, sendCtrl, showRibbon, stopLivePcmVoice, unlockAudioInGesture])

  /** Push-to-talk: pressing the mic starts an utterance, releasing it sends it (decision 0001). */
  const pressVoice = useCallback(() => {
    stopSpeakingOnDevice()
    voiceHeldRef.current = true
    if (!listeningRef.current) void startVoice()
  }, [startVoice])

  const releaseVoice = useCallback(() => {
    voiceHeldRef.current = false
    if (listeningRef.current) stopVoice()
  }, [stopVoice])

  return {
    token,
    connected,
    authError,
    hello,
    runActive,
    statusMessage,
    ribbonVisible,
    d2Ms,
    cachePct,
    totalCost,
    lastRunMs,
    fps,
    streamCodec,
    streamStatus,
    hasFrame,
    steps,
    pinnedTouch,
    approval,
    approvalRemain,
    listening,
    speechDetected,
    voiceState,
    interimVoice,
    keyboardOpen,
    canvasRef,
    attachCanvas,
    shellRef,
    voiceOrbRef,
    sendCommand,
    sendDirectText,
    sendDirectKey,
    sendLiveText,
    sendKeys,
    askPointer,
    macPointer,
    agentCursor,
    sendPointer,
    sendScroll,
    previewTouch,
    clearTouch,
    triggerStop,
    respondApproval,
    setMode,
    setPlanner,
    profile,
    saveProfile,
    clearSteps,
    pressVoice,
    releaseVoice,
  }
}
