import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { HugeiconsIcon } from '@hugeicons/react'
import type { IconSvgElement } from '@hugeicons/react'
import {
  ArrowUp02Icon,
  Cancel01Icon,
  AiMagicIcon,
  KeyboardIcon,
  LaptopIcon,
  Moon02Icon,
  Settings01Icon,
  StopIcon,
  Sun03Icon,
  ZoomInAreaIcon,
  ZoomOutAreaIcon,
} from '@hugeicons/core-free-icons'
import { GlassButton, GlassLayer, GlassStyles, type GlassOptics, setGlassTempo } from '@/components/liquid-glass'
import { useAirtap } from '@/hooks/useAirtap'
import { type MouseButton, type PointerPhase, useDirectGestures } from '@/hooks/useDirectGestures'
import { useTrackpadGestures } from '@/hooks/useTrackpadGestures'
import { tokenFromPairingText } from '@/lib/pairing'
import { loadTtsEnabled, saveTtsEnabled } from '@/lib/spokenResult'
import { type ZoomAnchor, clampZoom, fitHeightZoom, followDelta, pointOnCanvas, scrollToAnchor } from '@/lib/zoom'
import {
  MODIFIERS,
  type ModState,
  type Modifier,
  NO_MODIFIERS,
  afterKey,
  anyModifier,
  charKey,
  tapModifier,
  withModifiers,
} from '@/lib/modifiers'
import { LiveKeyboard } from './LiveKeyboard'
import { AgentCursorOverlay } from '@/components/AgentCursorOverlay'
import { VoiceButton, VoiceFeedback } from '@/components/VoiceControl'
import { PlannerPicker } from '@/components/PlannerPicker'
import { ProfileEditor } from '@/components/ProfileEditor'
import { ActivityPanel } from '@/components/ActivityPanel'
import { runSteps } from '@/lib/activity'

type Theme = 'dark' | 'light'
type RunMode = 'dry' | 'live' | 'yolo'

const THEME_KEY = 'airtap_mobile_theme_v2'
const CONTROL_KEY = 'airtap_control_v1'
type ControlMode = 'ai' | 'direct' | 'trackpad'
const SCREEN_MIDDLE = { x: 0.5, y: 0.5 }

function loadControl(): ControlMode {
  try {
    const v = localStorage.getItem(CONTROL_KEY)
    if (v === 'direct' || v === 'trackpad') return v
    return localStorage.getItem('airtap_direct_v1') === '1' ? 'direct' : 'ai'
  } catch {
    return 'ai'
  }
}
const SURFACE: Record<Theme, string> = { dark: '#202124', light: '#fafaf9' }

/**
 * The composer's and the key strip's glass, tinted by the theme's --glass-tint (index.css): smoky warm glass
 * with a thin light line inside the rim on the dark theme, milky glass on the light one.
 */
const BAR_OPTICS: GlassOptics = {
  saturation: 1.15,
  borderColor: '#ffffff',
  borderAlpha: 0.5,
  dark: { tint: 0.56, borderColor: '#ffffff', borderAlpha: 0.2, outlineColor: '#000000', outlineAlpha: 0.12 },
}
const BAR_TINT = 0.55
/** Round glass buttons: how much tint covers what they bend, on each theme. */
const BUTTON_TINT: Record<Theme, number> = { dark: 0.5, light: 0.5 }
const BAR_BLUR = 10
/** The zoom button's scale in landscape, where the view already fills the height. */
const ZOOM_IN_SCALE = 1.85
/** A zoomed view follows the agent's or the trackpad's pointer once it comes this close (share of the view) to an edge. */
const FOLLOW_BAND = 0.18

const loadApprovalSheet = () => import('./ApprovalSheet')
const ApprovalSheet = lazy(loadApprovalSheet)

// Daemon key names, sent as keys_direct; sticky modifiers (the bar's first chips) go in front.
const DIRECT_KEYS: ReadonlyArray<{ label: string; keys: string[] }> = [
  { label: 'Esc', keys: ['escape'] },
  { label: 'Tab', keys: ['tab'] },
  { label: '←', keys: ['left'] },
  { label: '↑', keys: ['up'] },
  { label: '↓', keys: ['down'] },
  { label: '→', keys: ['right'] },
  { label: '⌫', keys: ['delete'] },
  { label: '↩', keys: ['return'] },
  { label: '⌘C', keys: ['cmd', 'c'] },
  { label: '⌘V', keys: ['cmd', 'v'] },
  { label: '⌘Z', keys: ['cmd', 'z'] },
  { label: '⌘A', keys: ['cmd', 'a'] },
  { label: '⌘Tab', keys: ['cmd', 'tab'] },
  { label: 'Spotlight', keys: ['cmd', 'space'] },
  { label: '⌘F', keys: ['cmd', 'f'] },
  { label: '⌘T', keys: ['cmd', 't'] },
  { label: '⌘W', keys: ['cmd', 'w'] },
  { label: '⌘Q', keys: ['cmd', 'q'] },
  { label: '⌦', keys: ['forwarddelete'] },
  { label: 'Home', keys: ['home'] },
  { label: 'End', keys: ['end'] },
  { label: 'PgUp', keys: ['pageup'] },
  { label: 'PgDn', keys: ['pagedown'] },
  ...Array.from({ length: 12 }, (_, i) => ({ label: `F${i + 1}`, keys: [`f${i + 1}`] })),
]
/** A second tap on a modifier within this locks it. */
const MOD_LOCK_MS = 350

type TypeTarget = 'mac' | 'agent'
const TYPE_TARGET_KEY = 'airtap_type_target_v1'

function loadTypeTarget(): TypeTarget {
  try {
    return localStorage.getItem(TYPE_TARGET_KEY) === 'agent' ? 'agent' : 'mac'
  } catch {
    return 'mac'
  }
}

/** In Mac-control modes: whether the composer types on the Mac or writes to the assistant. The button looks
 * the same either way (a plain glyph, like the composer's other icons); the glyph and the placeholder say which. */
function TypeTargetButton({ target, onToggle }: { target: TypeTarget; onToggle: () => void }) {
  const toMac = target === 'mac'
  return (
    <button
      type="button"
      aria-label={toMac ? 'Yazı Mac’e gidiyor; ajana yazmak için dokun' : 'Yazı ajana gidiyor; Mac’e yazmak için dokun'}
      onMouseDown={(e) => e.preventDefault()}
      onClick={onToggle}
      data-target={target}
      className="type-target flex size-10 shrink-0 items-center justify-center rounded-full"
    >
      <HugeiconsIcon icon={toMac ? LaptopIcon : AiMagicIcon} className="size-5" strokeWidth={1.8} />
    </button>
  )
}

function loadTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

function IconButton({
  icon,
  label,
  onClick,
  badge,
  tint,
}: {
  icon: IconSvgElement
  label: string
  onClick: () => void
  badge: boolean
  tint: number
}) {
  return (
    <GlassButton aria-label={label} title={label} onClick={onClick} tint={tint} className="size-11 px-0">
      <HugeiconsIcon icon={icon} className="size-5" strokeWidth={1.8} />
      {badge && <span className="absolute top-2 right-2 size-2 rounded-full bg-[#ff453a]" />}
    </GlassButton>
  )
}

/** A bar of glass (the composer, the key strip): put it first in a host marked `data-glass-host`. */
function BarGlass() {
  return <GlassLayer material="clear" tint={BAR_TINT} blur={BAR_BLUR} swell={false} pull={false} optics={BAR_OPTICS} />
}

function StopButton({ onStop, sizeClass, tint }: { onStop: () => void; sizeClass: string; tint: number }) {
  return (
    <GlassButton
      aria-label="Durdur"
      tint={tint}
      className={`${sizeClass} px-0`}
      onPointerDown={(e) => {
        e.preventDefault()
        onStop()
      }}
    >
      <HugeiconsIcon icon={StopIcon} className="size-5 text-[#ff453a]" strokeWidth={2} />
    </GlassButton>
  )
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T
  options: ReadonlyArray<{ value: T; label: string }>
  onChange: (next: T) => void
}) {
  return (
    <div className="segmented grid" style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          onClick={() => onChange(o.value)}
          className={`h-9 text-[13.5px] font-semibold ${o.value === value ? 'is-active' : ''}`}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

function SheetSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-[12px] font-semibold opacity-60">{title}</h3>
      {children}
    </section>
  )
}

export function MobileApp() {
  const [ttsEnabled, setTtsEnabled] = useState<boolean>(loadTtsEnabled)
  const air = useAirtap({ mode: 'mobile', enableStream: true, ttsEnabled })
  const setSpokenReply = (next: 'off' | 'on') => {
    const enabled = next === 'on'
    setTtsEnabled(enabled)
    saveTtsEnabled(enabled)
  }
  useEffect(() => {
    setGlassTempo('quick')
  }, [])
  const [theme, setTheme] = useState<Theme>(loadTheme)
  const [sweep, setSweep] = useState<Theme | null>(null)
  const [zoomScale, setZoomScale] = useState(1)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [landInputOpen, setLandInputOpen] = useState(false)
  const [control, setControl] = useState<ControlMode>(loadControl)
  // Both direct and trackpad drive the Mac's own input: live keyboard and key bar in both.
  const directMode = control !== 'ai'
  // Direct and trackpad modes type on the Mac by default; the composer's toggle writes to the assistant.
  const [typeTarget, setTypeTarget] = useState<TypeTarget>(loadTypeTarget)
  const typingToMac = directMode && typeTarget === 'mac'
  const toggleTypeTarget = () => {
    const next: TypeTarget = typeTarget === 'mac' ? 'agent' : 'mac'
    setTypeTarget(next)
    try {
      localStorage.setItem(TYPE_TARGET_KEY, next)
    } catch {
      // Private mode: the choice lasts for this page only.
    }
    if (next === 'agent') window.setTimeout(() => inputRef.current?.focus(), 0)
  }
  const stageRef = useRef<HTMLDivElement | null>(null)
  const [inputText, setInputText] = useState('')
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [isLandscape, setIsLandscape] = useState(() =>
    typeof window !== 'undefined' ? window.matchMedia('(orientation: landscape) and (max-height: 540px)').matches : false,
  )

  const pointersRef = useRef<Map<number, { x: number; y: number }>>(new Map())
  const pinchStartRef = useRef<{ dist: number; scale: number; u: number; v: number } | null>(null)
  const tapMetaRef = useRef({ x: 0, y: 0, t: 0, lastTap: 0 })
  // Where a finger last pressed on the Mac's screen (normalized): the place a zoomed view keeps in sight.
  const focusRef = useRef<{ x: number; y: number } | null>(null)

  const { sendPointer } = air
  const sendPointerTracked = useCallback(
    (phase: PointerPhase, xNorm: number, yNorm: number, button: MouseButton, clickState: number) => {
      if (phase === 'press') focusRef.current = { x: xNorm, y: yNorm }
      sendPointer(phase, xNorm, yNorm, button, clickState)
    },
    [sendPointer],
  )

  // Zoom about a point: the anchor's spot of the Mac's screen ends up under its client point. A new scale
  // scrolls once React has laid out the new width; the same scale (a pan, or a clamped pinch) scrolls now.
  const zoomScaleRef = useRef(zoomScale)
  const pendingAnchorRef = useRef<ZoomAnchor | null>(null)
  const canvasRef = air.canvasRef
  const zoomAt = useCallback(
    (scale: number, anchor: ZoomAnchor) => {
      const next = clampZoom(scale)
      const stage = stageRef.current
      const canvas = canvasRef.current
      if (next === zoomScaleRef.current) {
        if (stage && canvas) scrollToAnchor(stage, canvas, anchor)
        return
      }
      zoomScaleRef.current = next
      pendingAnchorRef.current = anchor
      setZoomScale(next)
    },
    [canvasRef],
  )
  useLayoutEffect(() => {
    zoomScaleRef.current = zoomScale
    const anchor = pendingAnchorRef.current
    pendingAnchorRef.current = null
    const stage = stageRef.current
    const canvas = canvasRef.current
    if (anchor && stage && canvas) scrollToAnchor(stage, canvas, anchor)
  }, [zoomScale, canvasRef])

  // Sticky modifiers apply to the next key from the bar, the live keyboard or a gesture shortcut.
  const [mods, setMods] = useState<ModState>(NO_MODIFIERS)
  const modsRef = useRef<ModState>(NO_MODIFIERS)
  const lastModTap = useRef<{ mod: Modifier; t: number } | null>(null)
  const updateMods = useCallback((next: ModState) => {
    modsRef.current = next
    setMods(next)
  }, [])
  const tapMod = (mod: Modifier) => {
    const now = performance.now()
    const quick = lastModTap.current?.mod === mod && now - lastModTap.current.t < MOD_LOCK_MS
    lastModTap.current = { mod, t: now }
    updateMods(tapModifier(modsRef.current, mod, quick))
  }
  const { sendKeys: sendRawKeys, sendLiveText } = air
  const sendKeysMod = useCallback(
    (keys: string[]) => {
      const state = modsRef.current
      sendRawKeys(withModifiers(state, keys))
      if (anyModifier(state)) updateMods(afterKey(state))
    },
    [sendRawKeys, updateMods],
  )
  // A single typed character with a modifier armed is a shortcut (⌘ then "t" = ⌘T); anything else is text.
  const sendTyped = useCallback(
    (text: string) => {
      if (anyModifier(modsRef.current) && [...text].length === 1) sendKeysMod([charKey(text)])
      else sendLiveText(text)
    },
    [sendKeysMod, sendLiveText],
  )

  const direct = useDirectGestures({
    canvasRef: air.canvasRef,
    zoomScale,
    zoomAt,
    sendPointer: sendPointerTracked,
    sendScroll: air.sendScroll,
    sendKeys: sendKeysMod,
  })

  const trackpadStart = useMemo(() => air.macPointer ?? SCREEN_MIDDLE, [air.macPointer])
  const trackpad = useTrackpadGestures({
    canvasRef: air.canvasRef,
    zoomScale,
    zoomAt,
    start: trackpadStart,
    sendPointer: sendPointerTracked,
    sendScroll: air.sendScroll,
    sendKeys: sendKeysMod,
  })

  // Trackpad mode starts from wherever the Mac's pointer really is.
  const { askPointer, connected } = air
  useEffect(() => {
    if (control === 'trackpad' && connected) askPointer()
  }, [control, connected, askPointer])

  const chooseControl = (next: ControlMode) => {
    setControl(next)
    air.clearTouch()
    try {
      localStorage.setItem(CONTROL_KEY, next)
    } catch {
      // Private mode: the choice lasts for this page only.
    }
  }

  const light = theme === 'light'
  const zoomed = zoomScale > 1.05
  // A zoomed view needs the whole height, and an open keyboard leaves no room.
  const showActivity = !zoomed && !air.keyboardOpen

  // The keyboard opening shrinks the live view but not its scroll offset, so a zoomed view lost the input
  // just tapped (it sat below the new bottom edge). Whenever the view changes size while zoomed, scroll
  // the last pressed point back to its middle. The observer's first call only records the size, so
  // zooming in itself (button or pinch) never jumps.
  useEffect(() => {
    const stage = stageRef.current
    if (!stage || !zoomed) return
    let last: { w: number; h: number } | null = null
    let frame = 0
    const recentre = () => {
      const focus = focusRef.current
      const canvas = canvasRef.current
      if (!focus || !canvas) return
      const c = canvas.getBoundingClientRect()
      const v = stage.getBoundingClientRect()
      stage.scrollLeft += c.left + focus.x * c.width - (v.left + v.width / 2)
      stage.scrollTop += c.top + focus.y * c.height - (v.top + v.height / 2)
    }
    const ro = new ResizeObserver(([entry]) => {
      const { width: w, height: h } = entry.contentRect
      const changed = last !== null && (Math.abs(last.w - w) > 1 || Math.abs(last.h - h) > 1)
      last = { w, h }
      if (!changed) return
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(recentre)
    })
    ro.observe(stage)
    return () => {
      ro.disconnect()
      cancelAnimationFrame(frame)
    }
  }, [zoomed, canvasRef])
  const activeMode: RunMode = air.hello.dryRun ? 'dry' : air.hello.yoloMode ? 'yolo' : 'live'

  useEffect(() => {
    const mq = window.matchMedia('(orientation: landscape) and (max-height: 540px)')
    const onChange = () => setIsLandscape(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  // Keep the phone's screen awake while it shows the Mac; the lock is released whenever the page
  // is hidden, so take it again on return.
  useEffect(() => {
    const wl = (navigator as Navigator & { wakeLock?: { request: (type: 'screen') => Promise<{ release: () => Promise<void> }> } })
      .wakeLock
    if (!wl) return
    let lock: { release: () => Promise<void> } | null = null
    const take = () => {
      if (document.visibilityState !== 'visible') return
      wl.request('screen').then(
        (l) => {
          lock = l
        },
        (err: unknown) => console.warn('wake lock refused', err),
      )
    }
    take()
    document.addEventListener('visibilitychange', take)
    return () => {
      document.removeEventListener('visibilitychange', take)
      void lock?.release()
    }
  }, [])

  // Fetch the approval sheet once the screen is up, so a risk-2 pause never waits on the network.
  useEffect(() => {
    const id = window.setTimeout(() => void loadApprovalSheet(), 1500)
    return () => window.clearTimeout(id)
  }, [])

  // Theme drives the page, Safari's bars and Tailwind's dark variant together.
  useLayoutEffect(() => {
    document.documentElement.classList.remove('phone-light-start')
    document.documentElement.classList.toggle('dark', !light)
    document.documentElement.style.colorScheme = theme
    document.documentElement.style.backgroundColor = SURFACE[theme]
    document.body.style.backgroundColor = SURFACE[theme]
    let meta = document.querySelector('meta[name="theme-color"]')
    if (!meta) {
      meta = document.createElement('meta')
      meta.setAttribute('name', 'theme-color')
      document.head.appendChild(meta)
    }
    meta.setAttribute('content', SURFACE[theme])
  }, [theme, light])

  useEffect(() => {
    if (!sweep) return
    const media = window.matchMedia('(prefers-reduced-motion: reduce), (forced-colors: active)')
    const stop = () => { if (media.matches) setSweep(null) }
    media.addEventListener('change', stop)
    return () => media.removeEventListener('change', stop)
  }, [sweep])

  const toggleTheme = () => {
    const next: Theme = light ? 'dark' : 'light'
    const skipMotion = window.matchMedia('(prefers-reduced-motion: reduce), (forced-colors: active)').matches
    setSweep(skipMotion ? null : next)
    setTheme(next)
    try {
      localStorage.setItem(THEME_KEY, next)
    } catch {
      // Private mode: the choice lasts for this page only.
    }
  }

  // Portrait: the Mac's screen as tall as the space between the bars (about 2.4x on an iPhone), sharp because
  // the stream carries the Mac's real pixels; it scrolls sideways and follows the pointer. Landscape: 1.85x.
  const toggleZoom = () => {
    if (zoomed) {
      setZoomScale(1)
      return
    }
    const stage = stageRef.current
    const canvas = canvasRef.current
    const main = stage?.parentElement
    if (!stage || !canvas || !main || !canvas.width || !canvas.height) return
    const v = stage.getBoundingClientRect()
    const css = getComputedStyle(main)
    const stageBorder = v.height - stage.clientHeight
    const room = main.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom) - stageBorder
    const scale = isLandscape ? ZOOM_IN_SCALE : fitHeightZoom(room, window.innerWidth, canvas.width, canvas.height)
    const focus = focusRef.current ?? { x: 0.5, y: 0.5 }
    zoomAt(scale, { u: focus.x, v: focus.y, clientX: v.left + v.width / 2, clientY: v.top + v.height / 2 })
  }

  // A zoomed view keeps the pointer that moves on its own in sight: the agent's while it runs, else the
  // trackpad's. Once it nears an edge the view glides to put it back in the middle.
  const { agentCursor, runActive } = air
  const trackpadPointer = trackpad.pointer
  useEffect(() => {
    if (!zoomed) return
    let frame: number | null = null
    const follow = (u: number, v: number) => {
      const stage = stageRef.current
      const canvas = canvasRef.current
      if (!stage || !canvas) return
      const { dx, dy } = followDelta(stage.getBoundingClientRect(), canvas.getBoundingClientRect(), u, v, FOLLOW_BAND)
      if (dx !== 0 || dy !== 0) {
        const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
        stage.scrollBy({ left: dx, top: dy, behavior: reduceMotion ? 'instant' : 'smooth' })
      }
    }
    if (runActive && agentCursor && agentCursor.x !== null && agentCursor.y !== null && agentCursor.screen_w > 0 && agentCursor.screen_h > 0) {
      follow(agentCursor.x / agentCursor.screen_w, agentCursor.y / agentCursor.screen_h)
      return
    }
    if (control !== 'trackpad') return
    const wake = () => {
      if (frame !== null) return
      frame = requestAnimationFrame(() => {
        frame = null
        const { x, y } = trackpadPointer.read()
        follow(x, y)
      })
    }
    const unsubscribe = trackpadPointer.subscribe(wake)
    wake()
    return () => {
      unsubscribe()
      if (frame !== null) cancelAnimationFrame(frame)
    }
  }, [zoomed, runActive, agentCursor, control, canvasRef, trackpadPointer])

  const placeTouchAt = (clientX: number, clientY: number) => {
    const canvas = air.canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const xNorm = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
    const yNorm = Math.min(1, Math.max(0, (clientY - rect.top) / rect.height))
    focusRef.current = { x: xNorm, y: yNorm }
    air.previewTouch(xNorm, yNorm)
  }

  const handlePointerDown = (e: React.PointerEvent) => {
    if ((e.target as HTMLElement).closest('[data-touch-controls]')) return
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (pointersRef.current.size === 2) {
      if (!zoomed) air.clearTouch()
      const pts = Array.from(pointersRef.current.values())
      const canvas = air.canvasRef.current
      const at = canvas ? pointOnCanvas(canvas, (pts[0].x + pts[1].x) / 2, (pts[0].y + pts[1].y) / 2) : null
      pinchStartRef.current = {
        dist: Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y),
        scale: zoomScale,
        u: at?.u ?? 0.5,
        v: at?.v ?? 0.5,
      }
      return
    }
    tapMetaRef.current.x = e.clientX
    tapMetaRef.current.y = e.clientY
    tapMetaRef.current.t = performance.now()
    if (!zoomed) placeTouchAt(e.clientX, e.clientY)
  }

  const handlePointerMove = (e: React.PointerEvent) => {
    if (!pointersRef.current.has(e.pointerId)) return
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (pointersRef.current.size === 2 && pinchStartRef.current) {
      const pts = Array.from(pointersRef.current.values())
      const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y)
      const start = pinchStartRef.current
      const ratio = start.dist > 10 ? dist / start.dist : 1
      zoomAt(start.scale * ratio, {
        u: start.u,
        v: start.v,
        clientX: (pts[0].x + pts[1].x) / 2,
        clientY: (pts[0].y + pts[1].y) / 2,
      })
    }
  }

  const handlePointerUp = (e: React.PointerEvent) => {
    const wasPinch = pointersRef.current.size >= 2
    pointersRef.current.delete(e.pointerId)
    if (pointersRef.current.size < 2) pinchStartRef.current = null
    if (wasPinch || (e.target as HTMLElement).closest('[data-touch-controls]')) return
    const now = performance.now()
    const dist = Math.hypot(e.clientX - tapMetaRef.current.x, e.clientY - tapMetaRef.current.y)
    if (dist < 10 && now - tapMetaRef.current.t < 320) {
      if (now - tapMetaRef.current.lastTap < 280 && zoomed) {
        setZoomScale(1)
        tapMetaRef.current.lastTap = 0
        return
      }
      tapMetaRef.current.lastTap = now
      if (zoomed) placeTouchAt(e.clientX, e.clientY)
    }
  }

  const handlePointerCancel = (e: React.PointerEvent) => {
    pointersRef.current.delete(e.pointerId)
    if (pointersRef.current.size < 2) pinchStartRef.current = null
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (air.capturePhase !== 'idle') return
    if (typingToMac) {
      air.sendKeys(['return'])
      return
    }
    const goal = inputText.trim()
    if (!goal && !air.pinnedTouch) return
    air.sendCommand(goal, 'text')
    setInputText('')
    setLandInputOpen(false)
    inputRef.current?.blur()
  }

  const hasText = inputText.trim().length > 0
  const capturing = air.capturePhase !== 'idle'
  const placeholder = air.listening
    ? 'Sesli komut…'
    : directMode ? 'Ajana yaz' : 'Komut yaz'

  const themeIcon = light ? Moon02Icon : Sun03Icon
  const themeLabel = light ? 'Koyu tema' : 'Açık tema'
  const zoomIcon = zoomed ? ZoomOutAreaIcon : ZoomInAreaIcon
  const zoomLabel = zoomed ? 'Ekrana sığdır' : 'Yakınlaştır'

  const modeLabel: Record<RunMode, string> = { dry: 'Prova', live: 'Onaylı', yolo: 'Onaysız' }
  const statusLine = (
    <div className="status-line flex min-w-0 items-center gap-2">
      <span className={`status-dot ${air.connected ? 'is-on' : 'is-off'}`} aria-hidden="true" />
      <span className="min-w-0 truncate text-[15px] font-semibold">{air.hello.hostname || 'Mac'}</span>
      <span className={`status-mode shrink-0 ${activeMode === 'yolo' ? 'is-yolo' : ''}`}>{modeLabel[activeMode]}</span>
    </div>
  )

  const topControls = (
    <>
      <IconButton icon={themeIcon} label={themeLabel} onClick={toggleTheme} badge={false} tint={BUTTON_TINT[theme]} />
      <IconButton icon={zoomIcon} label={zoomLabel} onClick={toggleZoom} badge={false} tint={BUTTON_TINT[theme]} />
      <IconButton icon={Settings01Icon} label="Ayarlar" onClick={() => setSettingsOpen(true)} badge={!air.connected} tint={BUTTON_TINT[theme]} />
    </>
  )

  const composerInput = (autoFocus: boolean) => (
    <input
      ref={inputRef}
      type="text"
      autoFocus={autoFocus}
      aria-label="Ajana yaz"
      readOnly={capturing}
      value={capturing ? air.interimVoice : inputText}
      onChange={(e) => setInputText(e.target.value)}
      placeholder={placeholder}
      autoComplete="off"
      enterKeyHint="send"
      className="composer-input min-w-0 flex-1 select-text bg-transparent text-[16px] outline-none"
    />
  )

  const microphone = <VoiceButton phase={air.capturePhase} partial={air.interimVoice} disabled={!air.connected}
    onPress={air.pressVoice} onRelease={air.releaseVoice} onCancel={air.cancelVoice} />
  const voiceFeedback = <VoiceFeedback phase={air.capturePhase} error={air.voiceError} />

  // One strip of glass holds the chips: a glass per chip would be 47 of them, all drawn on the phone.
  const directKeys = directMode && (
    <div data-glass-host="" className="key-strip mb-2 w-full max-w-[540px] rounded-[18px] p-1">
      <BarGlass />
      <div data-touch-controls="" className="key-bar flex gap-1 overflow-x-auto rounded-[14px]">
      {MODIFIERS.map(({ mod, label }) => (
        <button
          key={mod}
          type="button"
          aria-label={`${label} ${mods[mod] === 'lock' ? 'kilitli' : mods[mod] === 'once' ? 'açık' : 'kapalı'}`}
          aria-pressed={mods[mod] !== 'off'}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => tapMod(mod)}
          className={`key-chip key-mod h-8 w-9 shrink-0 text-[14px] font-semibold ${
            mods[mod] === 'lock' ? 'is-locked' : mods[mod] === 'once' ? 'is-armed' : ''
          }`}
        >
          {label}
        </button>
      ))}
      {DIRECT_KEYS.map((k) => (
        <button
          key={k.label}
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => sendKeysMod(k.keys)}
          className="key-chip h-8 shrink-0 px-3 text-[12px] font-semibold"
        >
          {k.label}
        </button>
      ))}
      </div>
    </div>
  )

  // Defined after the assistant-mode handlers above, which it references.
  const gestures =
    control === 'trackpad'
      ? trackpad
      : control === 'direct'
        ? direct
        : { onPointerDown: handlePointerDown, onPointerMove: handlePointerMove, onPointerUp: handlePointerUp, onPointerCancel: handlePointerCancel }

  const needsPairing = air.authError || air.streamStatus === 'unauthorized'
  // A frozen picture is useful for context, but never present it as a live screen after a disconnect.
  const streamWarning =
    needsPairing
      ? 'Oturum sona erdi. Yeni bağlantı linkini yapıştır.'
      : air.streamStatus === 'replaced'
        ? 'Yayın başka bir sayfada açık.'
        : air.streamStatus === 'live'
          ? ''
          : air.hasFrame
            ? 'Yeniden bağlanılıyor · Son görüntü'
            : 'Mac ekranına bağlanılıyor'

  const canvasViewport = (
    <>
    <div
      ref={stageRef}
      data-stream-status={air.streamStatus}
      className={`stage relative flex max-h-full max-w-full ${zoomed ? 'overflow-auto' : 'overflow-hidden'}`}
    >
      {/* Auto margins, not justify/items-center: centred content that overflows would hang past the left
          and top edges, where no scroll reaches (a zoomed view lost its left quarter). */}
      <div
        className="direct-surface relative m-auto inline-flex shrink-0 items-center justify-center"
        style={{ touchAction: zoomed && !directMode ? 'pan-x pan-y' : 'none' }}
        onPointerDown={gestures.onPointerDown}
        onPointerMove={gestures.onPointerMove}
        onPointerUp={gestures.onPointerUp}
        onPointerCancel={gestures.onPointerCancel}
      >
        {!air.hasFrame && (
          <div
            className={`flex aspect-[16/10] flex-col items-center justify-center gap-3 p-6 text-center ${
              isLandscape ? 'h-[76dvh] w-auto' : 'w-[min(94vw,620px)]'
            }`}
          >
            {needsPairing ? (
              <PairLinkForm message={streamWarning} />
            ) : (
              <>
                <div className="size-6 animate-spin rounded-full border-2 border-current/25 border-t-current opacity-70" />
                <p className="text-[13px] font-medium opacity-75">{streamWarning}</p>
              </>
            )}
          </div>
        )}

        <canvas
          ref={air.attachCanvas}
          style={zoomed ? { width: `${(zoomScale * 100).toFixed(2)}vw`, maxWidth: 'none', maxHeight: 'none' } : undefined}
          className={`pointer-events-none block object-contain ${air.hasFrame ? '' : 'hidden'} ${
            zoomed
              ? 'h-auto'
              : isLandscape
                ? 'h-auto max-h-[calc(var(--vvh,100dvh)-16px)] w-auto max-w-[calc(100vw-78px)]'
                : air.keyboardOpen
                  ? 'h-auto max-h-[calc(var(--vvh,100dvh)-74px)] w-auto max-w-[calc(100vw-16px)]'
                  : 'h-auto max-h-[calc(var(--vvh,100dvh)-150px)] w-auto max-w-[calc(100vw-16px)] lg:max-w-[min(86vw,1160px)]'
          }`}
        />

        <div
          role="status"
          className="pointer-events-none absolute top-2 left-2 z-30 rounded-lg bg-black/80 px-2.5 py-1.5 text-xs font-medium text-white empty:hidden"
        >
          {air.hasFrame ? streamWarning : ''}
        </div>

        {control === 'direct' && direct.mark && (
          <div
            key={direct.mark.kind === 'hold' ? 'hold' : direct.mark.id}
            className={`finger-mark finger-mark-${direct.mark.kind} pointer-events-none absolute z-20`}
            style={{ left: `${direct.mark.xNorm * 100}%`, top: `${direct.mark.yNorm * 100}%` }}
          />
        )}

        {!directMode && air.pinnedTouch && (
          <div
            className="pointer-events-none absolute z-20 -translate-x-1/2 -translate-y-1/2"
            style={{ left: `${air.pinnedTouch.x_norm * 100}%`, top: `${air.pinnedTouch.y_norm * 100}%` }}
          >
            <div
              data-touch-controls=""
              className={`touch-card pointer-events-auto absolute flex items-center gap-2 py-1 pr-1 pl-3 text-xs font-medium whitespace-nowrap ${
                air.pinnedTouch.y_norm < 0.32 ? 'top-12' : 'bottom-12'
              } ${
                air.pinnedTouch.x_norm < 0.26
                  ? 'left-[-12px]'
                  : air.pinnedTouch.x_norm > 0.74
                    ? 'right-[-12px]'
                    : 'left-1/2 -translate-x-1/2'
              }`}
            >
              <span className="max-w-[140px] truncate">
                {air.pinnedTouch.resolved_label || `(${air.pinnedTouch.screen_x}, ${air.pinnedTouch.screen_y})`}
              </span>
              <button
                type="button"
                className="rounded-[9px] bg-white px-2.5 py-1 text-[12px] font-semibold text-neutral-900 active:scale-95"
                onClick={(e) => {
                  e.stopPropagation()
                  const lbl = air.pinnedTouch?.resolved_label
                  air.sendCommand(lbl ? `Click ${lbl}` : 'Click here', 'touch', air.pinnedTouch)
                }}
              >
                Tıkla
              </button>
              <button
                type="button"
                aria-label="İşareti kaldır"
                className="flex size-7 items-center justify-center rounded-[9px] bg-white/15 text-white/85 active:scale-95"
                onClick={(e) => {
                  e.stopPropagation()
                  air.clearTouch()
                }}
              >
                <HugeiconsIcon icon={Cancel01Icon} className="size-3.5" />
              </button>
            </div>
            <div className="size-10 rounded-full border-2 border-white bg-white/20 shadow-[0_0_0_6px_rgba(255,255,255,0.14),0_0_24px_rgba(255,255,255,0.5)]" />
            <div className="absolute top-1/2 left-1/2 size-1.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white" />
          </div>
        )}
      </div>
    </div>
    {air.hasFrame && (
      <AgentCursorOverlay
        event={air.agentCursor}
        runActive={air.runActive}
        screenW={air.hello.screenW}
        screenH={air.hello.screenH}
        streamRef={air.canvasRef}
        stageRef={stageRef}
        pointer={control === 'trackpad' ? trackpadPointer : null}
      />
    )}
    </>
  )

  return (
    <div className="mobile-root" data-theme={theme} data-theme-switching={sweep ? '' : undefined}>
      <GlassStyles />
      {sweep && <div key={sweep} className="theme-sweep" data-glass-skip="" data-to={sweep} aria-hidden="true"
        onAnimationEnd={() => setSweep(null)} />}
      <div ref={air.shellRef} className="mobile-shell flex flex-col justify-between">
        {isLandscape ? (
          <div className="relative z-10 grid h-full w-full grid-cols-[minmax(0,1fr)_52px] gap-2 py-2 pr-[max(8px,env(safe-area-inset-right))] pl-[max(10px,env(safe-area-inset-left))]">
            <main className="relative flex min-h-0 min-w-0 items-center justify-center">
              {canvasViewport}
              {landInputOpen && directMode && <div className="absolute right-3 bottom-16 left-3 z-30">{directKeys}</div>}
              {landInputOpen && (
                <form
                  data-glass-host=""
                  onSubmit={handleSubmit}
                  className={`composer absolute right-3 bottom-2 left-3 z-30 flex h-12 items-center gap-1 rounded-[20px] pr-1.5 ${directMode ? 'pl-1' : 'pl-5'}`}
                >
                  <BarGlass />
                  {directMode && <TypeTargetButton target={typeTarget} onToggle={toggleTypeTarget} />}
                  {typingToMac ? <LiveKeyboard sendText={sendTyped} sendKeys={sendKeysMod} /> : composerInput(true)}
                  <button type="submit" aria-label="Gönder" disabled={capturing} className="send-button size-9">
                    <HugeiconsIcon icon={ArrowUp02Icon} className="size-[18px]" strokeWidth={2.2} />
                  </button>
                </form>
              )}
            </main>
            <aside className="flex flex-col items-center justify-between py-1">
              <div className="flex flex-col items-center gap-2">{topControls}</div>
              <div className="flex flex-col items-center gap-2">
                <IconButton icon={KeyboardIcon} label="Klavye" onClick={() => setLandInputOpen((v) => !v)} badge={false} tint={BUTTON_TINT[theme]} />
                {air.runActive && <StopButton onStop={() => air.triggerStop('phone_stop')} sizeClass="size-11" tint={BUTTON_TINT[theme]} />}
                <div ref={air.voiceOrbRef} className="voice-anchor voice-anchor-round">
                  {voiceFeedback}
                  {microphone}
                </div>
              </div>
            </aside>
          </div>
        ) : (
          <>
            {!air.keyboardOpen && (
              <header className="relative z-20 flex shrink-0 items-center justify-between gap-3 px-4 pt-[calc(env(safe-area-inset-top)+12px)] pb-1">
                {statusLine}
                <div className="flex shrink-0 items-center gap-2">{topControls}</div>
              </header>
            )}

            <main
              className={`relative z-10 flex min-h-0 flex-1 flex-col items-center px-2 py-1.5 ${
                showActivity ? 'justify-start gap-4' : 'justify-center'
              }`}
            >
              {canvasViewport}
              {showActivity && (
                <ActivityPanel
                  control={control}
                  run={air.run}
                  runActive={air.runActive}
                  status={air.statusMessage}
                  reply={air.reply}
                  steps={runSteps(air.steps, air.run)}
                />
              )}
            </main>

            <footer className="relative z-20 flex shrink-0 flex-col items-center px-3 pt-1 pb-[max(10px,env(safe-area-inset-bottom))]">
              {directKeys}
              <div className="flex w-full max-w-[540px] items-center gap-2">
                <div ref={air.voiceOrbRef} className="voice-anchor min-w-0 flex-1">
                  {voiceFeedback}
                  <form
                    data-glass-host=""
                    onSubmit={handleSubmit}
                    className={`composer flex h-14 w-full items-center gap-1 rounded-[22px] pr-2 ${directMode ? 'pl-2' : 'pl-5'}`}
                  >
                    <BarGlass />
                    {directMode && <TypeTargetButton target={typeTarget} onToggle={toggleTypeTarget} />}
                    {typingToMac ? <LiveKeyboard sendText={sendTyped} sendKeys={sendKeysMod} /> : composerInput(false)}
                    {(typingToMac || capturing || !hasText) && microphone}
                    {!capturing && (typingToMac || hasText) && (
                      <button type="submit" aria-label={typingToMac ? 'Return' : 'Gönder'} className={`send-button size-10 ${typingToMac ? 'is-return' : ''}`}>
                        <HugeiconsIcon icon={ArrowUp02Icon} className="size-5" strokeWidth={2.2} />
                      </button>
                    )}
                  </form>
                </div>
                {air.runActive && <StopButton onStop={() => air.triggerStop('phone_stop')} sizeClass="size-14" tint={BUTTON_TINT[theme]} />}
              </div>
            </footer>
          </>
        )}

        {air.approval && (
          <Suspense fallback={null}>
            <ApprovalSheet
              title={air.approval.title}
              detail={air.approval.detail}
              remainS={air.approvalRemain}
              onRespond={air.respondApproval}
            />
          </Suspense>
        )}

        {settingsOpen && (
          <div
            className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 p-3 pb-[max(14px,env(safe-area-inset-bottom))]"
            onClick={(e) => {
              if (e.target === e.currentTarget) setSettingsOpen(false)
            }}
          >
            <div className="sheet flex max-h-[78dvh] w-full max-w-[480px] flex-col gap-5 overflow-y-auto p-5">
              <div className="flex items-center justify-between">
                <div className="flex min-w-0 items-center gap-2">
                  <span className={`size-2 shrink-0 rounded-full ${air.connected ? 'bg-[#30d158]' : 'bg-[#ff453a]'}`} />
                  <span className="truncate text-[15px] font-semibold">{air.hello.hostname}</span>
                  <span className="shrink-0 text-[13px] tabular-nums opacity-55">
                    {air.streamStatus === 'live' ? `${air.fps} fps` : streamWarning} · {air.streamCodec === 'h264' ? 'H.264' : 'JPEG'}
                  </span>
                </div>
                <button type="button" aria-label="Kapat" onClick={() => setSettingsOpen(false)} className="icon-button">
                  <HugeiconsIcon icon={Cancel01Icon} className="size-[18px]" />
                </button>
              </div>

              <SheetSection title="Çalışma modu">
                <Segmented<RunMode>
                  value={activeMode}
                  onChange={(next) => {
                    if (next !== 'dry' && !air.hello.allowLiveMode) return
                    air.setMode(next)
                  }}
                  options={[
                    { value: 'dry', label: 'Prova' },
                    { value: 'live', label: 'Onaylı' },
                    { value: 'yolo', label: 'Onaysız' },
                  ]}
                />
              </SheetSection>

              <SheetSection title="Model">
                <PlannerPicker
                  options={air.hello.plannerOptions}
                  current={air.hello.plannerChoice}
                  fastSpec={air.hello.plannerModel}
                  smartSpec={air.hello.smartPlannerModel}
                  deciderModel={air.hello.deciderModel}
                  voiceModel={air.hello.liveVoiceAvailable ? air.hello.liveModel : 'Tarayıcının konuşma tanıması'}
                  onPick={air.setPlanner}
                />
              </SheetSection>

              <SheetSection title="Hakkımda">
                <ProfileEditor profile={air.profile} onSave={air.saveProfile} />
              </SheetSection>

              <SheetSection title="Kontrol">
                <Segmented<ControlMode>
                  value={control}
                  onChange={chooseControl}
                  options={[
                    { value: 'ai', label: 'Asistan' },
                    { value: 'direct', label: 'Doğrudan' },
                    { value: 'trackpad', label: 'Trackpad' },
                  ]}
                />
                {control === 'direct' && (
                  <p className="text-[12px] leading-snug opacity-60">
                    Dokun: tıkla · Hızlı iki dokunuş: çift tık · Basılı tut: uzun bas, tutarken kaydır: sürükle · Kaydır: kaydır ·
                    İki parmakla dokun: sağ tık · Yazı kutusu canlı klavye.
                  </p>
                )}
                {control === 'trackpad' && (
                  <p className="text-[12px] leading-snug opacity-60">
                    Parmağını kaydır: imleç gider (hızlı kaydırınca daha uzağa) · Dokun: imlecin olduğu yere tıkla · Basılı tut ve
                    kaydır: sürükle · İki parmakla dokun: sağ tık · İki parmakla kaydır: kaydır · Dock için imleci alt kenara götür.
                  </p>
                )}
              </SheetSection>

              <SheetSection title="Sesli yanıt">
                <Segmented<'off' | 'on'>
                  value={ttsEnabled ? 'on' : 'off'}
                  onChange={setSpokenReply}
                  options={[
                    { value: 'off', label: 'Kapalı' },
                    { value: 'on', label: 'Açık' },
                  ]}
                />
                <p className="text-[12px] leading-snug opacity-60">
                  Kısa sonucu telefonda cihaz içi seslendirir; Mac’teki işlemi bekletmez.
                </p>
              </SheetSection>

              <SheetSection title="Son adımlar">
                {air.steps.length === 0 ? (
                  <p className="py-3 text-[13px] opacity-55">Henüz adım yok.</p>
                ) : (
                  <div className="flex max-h-60 flex-col gap-0.5 overflow-y-auto">
                    {air.steps.map((s) => (
                      <div key={s.id} className="flex items-center justify-between gap-3 py-1.5">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span
                            className={`size-2 shrink-0 rounded-full ${
                              s.status === 'done'
                                ? 'bg-[#30d158]'
                                : s.status === 'failed' || s.status === 'aborted'
                                  ? 'bg-[#ff453a]'
                                  : 'bg-[#ffd60a]'
                            }`}
                          />
                          <span className="truncate text-[13px]">{s.detail}</span>
                        </div>
                        <span className="shrink-0 text-[12px] tabular-nums opacity-50">{s.ms ? `${s.ms} ms` : ''}</span>
                      </div>
                    ))}
                  </div>
                )}
              </SheetSection>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

/** A Home Screen web app keeps its own storage: after a server restart (new token) the link is pasted here. */
function PairLinkForm({ message }: { message: string }) {
  const [text, setText] = useState('')
  const [invalid, setInvalid] = useState(false)
  return (
    <form
      noValidate
      className="pair-form flex w-full max-w-[420px] flex-col items-stretch gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        const token = tokenFromPairingText(text)
        if (!token) {
          setInvalid(true)
          return
        }
        window.location.replace(`/m?token=${encodeURIComponent(token)}`)
      }}
    >
      <p className="text-[13px] font-medium opacity-75">{invalid ? 'Bu link bir bağlantı linki değil.' : message}</p>
      <input
        className="pair-input h-11 rounded-xl px-3 text-[14px]"
        type="url"
        inputMode="url"
        autoComplete="off"
        autoCapitalize="off"
        spellCheck={false}
        placeholder="https://…/m?token=…"
        value={text}
        onChange={(event) => {
          setText(event.target.value)
          setInvalid(false)
        }}
      />
      <button type="submit" className="pair-submit h-11 rounded-xl text-[14px] font-semibold">
        Bağlan
      </button>
    </form>
  )
}
