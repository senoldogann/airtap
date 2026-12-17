import { useEffect, useRef, useState } from 'react'
import { HugeiconsIcon } from '@hugeicons/react'
import {
  Activity01Icon,
  ArrowDown01Icon,
  ArrowUp02Icon,
  Cancel01Icon,
  FullScreenIcon,
  KeyboardIcon,
  Menu01Icon,
  Mic01Icon,
  PlayIcon,
  PlusSignIcon,
  RefreshIcon,
  SafariIcon,
  SlidersHorizontalIcon,
  SparklesIcon,
  StopIcon,
  ZapIcon,
  ZoomInAreaIcon,
  ZoomOutAreaIcon,
} from '@hugeicons/core-free-icons'
import {
  GlassButton,
  GlassButtonGroup,
  GlassButtonGroupItem,
  GlassButtonGroupSeparator,
  GlassCard,
  GlassCounter,
  GlassSlideToConfirm,
  GlassStyles,
  GlassTabs,
  setGlassTempo,
} from '@/components/liquid-glass'
import { useAirtap } from '@/hooks/useAirtap'

type BackdropTheme = 'aura' | 'studio' | 'travertine' | 'silver' | 'graphite'

const THEMES: Array<{ id: BackdropTheme; label: string; swatch: string }> = [
  { id: 'aura', label: 'Aura', swatch: 'linear-gradient(135deg,#b58f67,#23211f)' },
  { id: 'studio', label: 'Beton', swatch: 'linear-gradient(135deg,#aca79e,#5b5853)' },
  { id: 'travertine', label: 'Taş', swatch: 'linear-gradient(135deg,#f6f1e8,#d5cbbd)' },
  { id: 'silver', label: 'Izgara', swatch: 'linear-gradient(135deg,#f7f8fa,#dfe2e7)' },
  { id: 'graphite', label: 'Grafit', swatch: 'linear-gradient(135deg,#2a2826,#121110)' },
]

const CONTROL_TILES = [
  { label: 'Oynat', cmd: 'Oynat', icon: PlayIcon },
  { label: 'Tam Ekran', cmd: 'Tam ekran yap', icon: FullScreenIcon },
  { label: 'Yeni Sekme', cmd: 'Yeni sekme aç', icon: PlusSignIcon },
  { label: 'Yenile', cmd: 'Sayfayı yenile', icon: RefreshIcon },
  { label: 'Kaydır', cmd: 'Aşağı kaydır', icon: ArrowDown01Icon },
  { label: 'Safari', cmd: "Safari'yi aç", icon: SafariIcon },
]

const ARCHITECTURAL_CARD_OPTICS = {
  tintColor: '#242320',
  borderColor: '#ffffff',
  borderAlpha: 0.52,
  borderWidth: 1,
  outlineColor: '#000000',
  outlineAlpha: 0.14,
  outlineWidth: 0.25,
  saturation: 1.25,
}

function loadSavedTheme(): BackdropTheme {
  try {
    const v = localStorage.getItem('airtap_mobile_theme') as BackdropTheme | null
    if (v && THEMES.some((t) => t.id === v)) return v
  } catch {
    // ignore
  }
  return 'aura'
}

export function MobileApp() {
  useEffect(() => {
    setGlassTempo('quick')
  }, [])

  const air = useAirtap({ mode: 'mobile', enableStream: true })
  const [theme, setTheme] = useState<BackdropTheme>(loadSavedTheme)
  const [zoomScale, setZoomScale] = useState(1)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [drawerTab, setDrawerTab] = useState<'timeline' | 'control'>('control')
  const [landInputOpen, setLandInputOpen] = useState(false)
  const [directKeyMode, setDirectKeyMode] = useState(false)
  const [inputText, setInputText] = useState('')
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [isLandscape, setIsLandscape] = useState(() =>
    typeof window !== 'undefined' ? window.matchMedia('(orientation: landscape) and (max-height: 540px)').matches : false,
  )

  const pointersRef = useRef<Map<number, { x: number; y: number }>>(new Map())
  const pinchStartRef = useRef<{ dist: number; scale: number } | null>(null)
  const tapMetaRef = useRef({ x: 0, y: 0, t: 0, lastTap: 0 })

  useEffect(() => {
    const mq = window.matchMedia('(orientation: landscape) and (max-height: 540px)')
    const onChange = () => setIsLandscape(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const selectTheme = (next: BackdropTheme) => {
    setTheme(next)
    try {
      localStorage.setItem('airtap_mobile_theme', next)
    } catch {
      // ignore
    }
  }

  const isLight = theme === 'travertine' || theme === 'silver'
  const zoomed = zoomScale > 1.05
  const activeMode: 'dry' | 'live' | 'yolo' = air.hello.dryRun ? 'dry' : air.hello.yoloMode ? 'yolo' : 'live'
  const modeLabel = air.hello.demoMode ? 'Demo' : activeMode === 'yolo' ? 'YOLO' : activeMode === 'live' ? 'Live' : 'Dry'

  // Sync Tailwind dark class ONLY when light/dark theme actually flips (avoids Liquid Glass MutationObserver invalidation)
  useEffect(() => {
    document.documentElement.classList.toggle('dark', !isLight)
  }, [isLight])

  // Sync iOS Safari top status bar + bottom URL bar seamlessly WITHOUT touching documentElement.style!
  useEffect(() => {
    const themeChromeColors: Record<BackdropTheme, string> = {
      aura: air.auraColor,
      studio: '#7c7870',
      travertine: '#e6dfd4',
      silver: '#f2f3f5',
      graphite: '#191816',
    }
    const col = themeChromeColors[theme]
    document.body.style.backgroundColor = col
    let meta = document.querySelector('meta[name="theme-color"]')
    if (!meta) {
      meta = document.createElement('meta')
      meta.setAttribute('name', 'theme-color')
      document.head.appendChild(meta)
    }
    meta.setAttribute('content', col)
  }, [theme, air.auraColor])

  const placeTouchAt = (clientX: number, clientY: number) => {
    const canvas = air.canvasRef.current
    if (!canvas) return
    const rect = canvas.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const xNorm = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
    const yNorm = Math.min(1, Math.max(0, (clientY - rect.top) / rect.height))
    air.previewTouch(xNorm, yNorm)
  }

  const handlePointerDown = (e: React.PointerEvent) => {
    if ((e.target as HTMLElement).closest('[data-touch-controls]')) return
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (pointersRef.current.size === 2) {
      const pts = Array.from(pointersRef.current.values())
      pinchStartRef.current = {
        dist: Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y),
        scale: zoomScale,
      }
      return
    }
    tapMetaRef.current.x = e.clientX
    tapMetaRef.current.y = e.clientY
    tapMetaRef.current.t = performance.now()
    if (!zoomed) {
      placeTouchAt(e.clientX, e.clientY)
    }
  }

  const handlePointerMove = (e: React.PointerEvent) => {
    if (!pointersRef.current.has(e.pointerId)) return
    pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (pointersRef.current.size === 2 && pinchStartRef.current) {
      const pts = Array.from(pointersRef.current.values())
      const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y)
      if (pinchStartRef.current.dist > 10) {
        const nextScale = Math.min(2.6, Math.max(1, pinchStartRef.current.scale * (dist / pinchStartRef.current.dist)))
        setZoomScale(Number(nextScale.toFixed(2)))
      }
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

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    const raw = inputText || air.interimVoice
    if (directKeyMode) {
      if (raw) {
        air.sendDirectText(raw, true)
      } else {
        air.sendDirectKey('Return')
      }
      setInputText('')
      return
    }
    const goal = raw.trim()
    if (!goal && !air.pinnedTouch) return
    air.sendCommand(goal, 'text')
    setInputText('')
    setLandInputOpen(false)
    inputRef.current?.blur()
  }

  const openPanel = (tab: 'timeline' | 'control') => {
    setDrawerTab(tab)
    setDrawerOpen(true)
  }

  const canvasViewport = (
    <div
      className={`relative flex max-h-full max-w-full items-center justify-center rounded-[20px] border transition-colors ${
        zoomed ? 'overflow-auto border-white/55' : 'overflow-hidden border-white/24'
      } bg-black/35 shadow-[0_22px_56px_rgba(10,10,9,0.44)]`}
    >
      <div
        className="relative inline-flex items-center justify-center"
        style={{ touchAction: zoomed ? 'pan-x pan-y' : 'none' }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        {!air.hasFrame && (
          <div
            className={`flex aspect-[16/10] flex-col items-center justify-center gap-3 p-6 text-center ${
              isLandscape ? 'h-[76dvh] w-auto' : 'w-[min(94vw,620px)]'
            }`}
          >
            <div className="size-7 animate-spin rounded-full border-2 border-white/25 border-t-white" />
            <p className="text-[13px] font-medium text-white/80">
              {air.authError ? 'Oturum sona erdi · Yeni QR okut' : 'Canlı Mac ekranına bağlanılıyor...'}
            </p>
          </div>
        )}

        <canvas
          ref={air.canvasRef}
          style={zoomed ? { width: `${Math.round(zoomScale * 100)}vw`, maxWidth: 'none', maxHeight: 'none' } : undefined}
          className={`pointer-events-none block object-contain ${air.hasFrame ? '' : 'hidden'} ${
            zoomed
              ? 'h-auto'
              : isLandscape
                ? 'h-auto max-h-[calc(var(--vvh,100dvh)-16px)] w-auto max-w-[calc(100vw-78px)]'
                : air.keyboardOpen
                  ? 'h-auto max-h-[calc(var(--vvh,100dvh)-74px)] w-auto max-w-[calc(100vw-16px)]'
                  : 'h-auto max-h-[calc(var(--vvh,100dvh)-194px)] w-auto max-w-[calc(100vw-16px)] lg:max-w-[min(86vw,1160px)]'
          }`}
        />

        {/* Touch-to-Point Luminous Lens */}
        {air.pinnedTouch && (
          <div
            className="pointer-events-none absolute z-20 -translate-x-1/2 -translate-y-1/2"
            style={{ left: `${air.pinnedTouch.x_norm * 100}%`, top: `${air.pinnedTouch.y_norm * 100}%` }}
          >
            <div
              data-touch-controls=""
              className={`pointer-events-auto absolute flex items-center gap-2 whitespace-nowrap rounded-full border border-white/35 bg-neutral-900/86 py-1 pr-1.5 pl-3 text-xs font-medium text-white shadow-xl backdrop-blur-xl ${
                air.pinnedTouch.y_norm < 0.32 ? 'top-12' : 'bottom-12'
              } ${
                air.pinnedTouch.x_norm < 0.26
                  ? 'left-[-12px]'
                  : air.pinnedTouch.x_norm > 0.74
                    ? 'right-[-12px]'
                    : 'left-1/2 -translate-x-1/2'
              }`}
            >
              <span className="max-w-[130px] truncate">
                {air.pinnedTouch.resolved_ax_id
                  ? `${air.pinnedTouch.resolved_ax_id} · ${air.pinnedTouch.resolved_label || ''}`
                  : air.pinnedTouch.resolved_label || `(${air.pinnedTouch.screen_x}, ${air.pinnedTouch.screen_y})`}
              </span>
              <button
                type="button"
                className="rounded-full bg-white px-2.5 py-1 text-[11px] font-semibold text-neutral-900 active:scale-95"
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
                className="flex size-6 items-center justify-center rounded-full bg-white/15 text-white/80 active:scale-95"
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
  )

  return (
    <>
      <GlassStyles />
      {/* Edge-to-edge unclipped backdrop bleeds behind iOS clock & Safari floating URL bar */}
      <div className="studio-backdrop" data-theme={theme} aria-hidden="true" />
      {theme === 'aura' && (
        <div
          aria-hidden="true"
          className="aura-glow"
          style={{
            background: `radial-gradient(120% 85% at 50% 42%, ${air.auraColor}, rgba(20,19,17,0.96) 76%)`,
          }}
        />
      )}
      <div
        ref={air.shellRef}
        className={`mobile-shell flex flex-col justify-between ${isLight ? 'text-neutral-900' : 'text-[#f8f7f4]'}`}
      >

      {isLandscape ? (
        /* ================= CINEMA LANDSCAPE MODE (~88% Mac Screen) ================= */
        <div className="relative z-10 grid h-dvh w-full grid-cols-[minmax(0,1fr)_58px] gap-2 py-2 pr-[max(8px,env(safe-area-inset-right))] pl-[max(10px,env(safe-area-inset-left))]">
          <main className="relative flex min-h-0 min-w-0 items-center justify-center">
            {canvasViewport}

            {/* Tiny tucked floating status pill in top-left corner */}
            <div
              className={`pointer-events-none absolute top-2 left-2 z-20 flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[11px] font-semibold ${
                isLight ? 'studio-panel-light text-neutral-900' : 'studio-panel text-white'
              }`}
            >
              <span
                className={`size-1.5 rounded-full ${
                  air.runActive ? 'bg-amber-400' : air.connected ? 'bg-emerald-400' : 'bg-neutral-400'
                }`}
              />
              <span className={activeMode === 'yolo' ? 'text-amber-300' : ''}>{modeLabel}</span>
              <span className="font-mono opacity-75">{air.fps}fps</span>
            </div>

            {/* Floating Keyboard Composer Overlay in Landscape */}
            {landInputOpen && (
              <form
                onSubmit={handleSubmit}
                className={`absolute right-3 bottom-2 left-3 z-30 flex h-11 items-center gap-1.5 rounded-full px-1.5 ${
                  isLight ? 'studio-panel-light text-neutral-900' : 'studio-panel text-white'
                }`}
              >
                <button
                  type="button"
                  aria-label={directKeyMode ? 'AI komut moduna geç' : 'Doğrudan Mac klavyesine geç'}
                  onClick={() => setDirectKeyMode((v) => !v)}
                  className={`flex h-8 shrink-0 items-center gap-1 rounded-full px-2.5 text-[11px] font-semibold ${
                    directKeyMode
                      ? 'bg-amber-500/25 text-amber-200'
                      : isLight
                        ? 'bg-black/8 text-neutral-800'
                        : 'bg-white/14 text-white/90'
                  }`}
                >
                  <HugeiconsIcon icon={directKeyMode ? KeyboardIcon : SparklesIcon} className="size-3.5" />
                  <span>{directKeyMode ? 'Mac' : 'AI'}</span>
                </button>
                <input
                  type="text"
                  autoFocus
                  value={inputText || air.interimVoice}
                  onChange={(e) => setInputText(e.target.value)}
                  placeholder={directKeyMode ? "Mac'e doğrudan yaz (Enter gönderir)..." : 'Komut yaz...'}
                  autoComplete="off"
                  className={`min-w-0 flex-1 select-text bg-transparent text-[16px] outline-none ${
                    isLight ? 'text-neutral-900 placeholder:text-neutral-500' : 'text-white placeholder:text-white/60'
                  }`}
                />
                {directKeyMode && (
                  <button
                    type="button"
                    aria-label="Sil"
                    onClick={() => air.sendDirectKey('Delete')}
                    className="flex h-8 items-center justify-center rounded-full bg-white/12 px-2.5 text-xs font-semibold"
                  >
                    ⌫
                  </button>
                )}
                <GlassButton
                  type="submit"
                  size="sm"
                  tint={isLight ? 0.5 : 0.24}
                  aria-label="Gönder"
                  icon={<HugeiconsIcon icon={ArrowUp02Icon} />}
                  className="w-8 !px-0"
                />
                <button
                  type="button"
                  aria-label="Kapat"
                  onClick={() => setLandInputOpen(false)}
                  className="flex size-8 shrink-0 items-center justify-center rounded-full bg-white/12 text-current"
                >
                  <HugeiconsIcon icon={Cancel01Icon} className="size-4" />
                </button>
              </form>
            )}
          </main>

          {/* Ultra-Slim 52px Right Vertical Liquid Glass Rail */}
          <aside className="flex flex-col items-center justify-between py-1">
            <div className="flex flex-col items-center gap-2">
              <GlassButton
                size="md"
                tint={isLight ? 0.52 : 0.24}
                aria-label="Klavye"
                icon={<HugeiconsIcon icon={KeyboardIcon} />}
                className="w-10 !px-0"
                onClick={() => setLandInputOpen((v) => !v)}
              />
              <GlassButton
                size="md"
                tint={isLight ? 0.52 : 0.24}
                aria-label={zoomed ? 'Sığdır' : 'Yakınlaştır'}
                icon={<HugeiconsIcon icon={zoomed ? ZoomOutAreaIcon : ZoomInAreaIcon} />}
                className="w-10 !px-0"
                onClick={() => setZoomScale((s) => (s > 1.05 ? 1 : 1.85))}
              />
              <GlassButton
                size="md"
                tint={isLight ? 0.52 : 0.24}
                aria-label="Kontrol ve Akış"
                icon={<HugeiconsIcon icon={Menu01Icon} />}
                className="w-10 !px-0"
                onClick={() => openPanel('control')}
              />
            </div>

            <div className="relative flex items-center justify-center">
              {air.speechDetected && (
                <span className="voice-listening-ring pointer-events-none absolute -inset-1.5 rounded-full border-2 border-white/80" />
              )}
              <GlassButton
                size="lg"
                material={air.listening ? 'tinted' : 'clear'}
                tint={isLight ? 0.52 : 0.24}
                aria-label={air.listening ? 'Mikrofonu kapat' : 'Konuş'}
                icon={<HugeiconsIcon icon={Mic01Icon} />}
                className={`w-12 !px-0 ${air.listening ? 'bg-neutral-900 text-white' : ''}`}
                onClick={() => void air.toggleVoice()}
              />
            </div>

            <GlassButton
              size="md"
              material={air.runActive ? 'tinted' : 'clear'}
              tint={isLight ? 0.52 : 0.24}
              aria-label="STOP"
              icon={<HugeiconsIcon icon={StopIcon} />}
              className={`w-10 !px-0 ${air.runActive ? 'bg-red-600 text-white' : ''}`}
              onPointerDown={() => air.triggerStop('phone_stop')}
            />
          </aside>
        </div>
      ) : (
        /* ================= PORTRAIT IPHONE MODE ================= */
        <>
          {!air.keyboardOpen && (
            <header className="relative z-20 flex shrink-0 items-center justify-between gap-2 px-3 pt-[max(10px,env(safe-area-inset-top))] pb-1">
              <div
                onClick={() => openPanel('control')}
                className={`flex h-10 min-w-0 max-w-[calc(100%-104px)] cursor-pointer items-center gap-2 rounded-full px-3.5 text-[13px] ${
                  isLight ? 'studio-panel-light text-neutral-900' : 'studio-panel text-[#f8f7f4]'
                }`}
              >
                <span
                  className={`size-2 shrink-0 rounded-full ${
                    air.runActive
                      ? 'bg-amber-400 shadow-[0_0_8px_rgba(251,191,36,0.85)]'
                      : air.connected
                        ? 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.85)]'
                        : 'bg-neutral-400'
                  }`}
                />
                <span className="truncate font-semibold tracking-tight">{air.hello.hostname}</span>
                <span
                  className={`shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${
                    activeMode === 'yolo'
                      ? 'bg-amber-500/25 text-amber-300'
                      : activeMode === 'live'
                        ? isLight
                          ? 'bg-emerald-600/15 text-emerald-800'
                          : 'bg-emerald-400/20 text-emerald-200'
                        : isLight
                          ? 'bg-black/8 text-neutral-700'
                          : 'bg-white/14 text-white/80'
                  }`}
                >
                  {modeLabel}
                </span>
                <span className={`shrink-0 font-mono text-[11px] tabular-nums ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                  <GlassCounter value={air.fps} />fps
                </span>
              </div>

              <GlassButtonGroup size="md" aria-label="Görünüm ve menü" className="shrink-0">
                <GlassButtonGroupItem
                  aria-label={zoomed ? 'Ekrana sığdır' : 'Yakınlaştır'}
                  onClick={() => setZoomScale((s) => (s > 1.05 ? 1 : 1.85))}
                >
                  <HugeiconsIcon icon={zoomed ? ZoomOutAreaIcon : ZoomInAreaIcon} />
                </GlassButtonGroupItem>
                <GlassButtonGroupSeparator />
                <GlassButtonGroupItem aria-label="Kontrol ve adım akışı" onClick={() => openPanel('control')}>
                  <HugeiconsIcon icon={Menu01Icon} />
                </GlassButtonGroupItem>
              </GlassButtonGroup>
            </header>
          )}

          {/* Pure, uncluttered live Mac screen stage (no center status/completed clutter!) */}
          <main className="relative z-10 flex min-h-0 flex-1 flex-col items-center justify-center px-2 py-1.5">
            {canvasViewport}
          </main>

          <footer className="relative z-20 flex shrink-0 flex-col items-center gap-2.5 px-3 pt-1 pb-[max(10px,env(safe-area-inset-bottom))]">
            <form
              onSubmit={handleSubmit}
              className={`flex h-12 w-full max-w-[540px] items-center gap-1.5 rounded-full px-1.5 ${
                isLight ? 'studio-panel-light text-neutral-900' : 'studio-panel text-white'
              }`}
            >
              <button
                type="button"
                aria-label={directKeyMode ? 'AI komut moduna geç' : 'Doğrudan Mac klavyesine geç'}
                onClick={() => {
                  setDirectKeyMode((v) => !v)
                  inputRef.current?.focus()
                }}
                className={`flex h-9 shrink-0 items-center gap-1 rounded-full px-2.5 text-[11.5px] font-semibold transition-colors ${
                  directKeyMode
                    ? 'bg-amber-500/25 text-amber-200'
                    : isLight
                      ? 'bg-black/7 text-neutral-800'
                      : 'bg-white/12 text-white/90'
                }`}
              >
                <HugeiconsIcon icon={directKeyMode ? KeyboardIcon : SparklesIcon} className="size-3.5" />
                <span>{directKeyMode ? 'Mac' : 'AI'}</span>
              </button>

              <input
                ref={inputRef}
                type="text"
                value={inputText || air.interimVoice}
                onChange={(e) => setInputText(e.target.value)}
                placeholder={directKeyMode ? "Mac'e doğrudan yaz (Enter gönderir)..." : 'Konuş, dokun veya komut yaz...'}
                autoComplete="off"
                className={`min-w-0 flex-1 select-text bg-transparent text-[16px] outline-none ${
                  isLight ? 'text-neutral-900 placeholder:text-neutral-500' : 'text-white placeholder:text-white/60'
                }`}
              />

              {directKeyMode && (
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    aria-label="Escape"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => air.sendDirectKey('Escape')}
                    className={`flex h-8 items-center justify-center rounded-full px-2 font-mono text-[10.5px] font-semibold ${
                      isLight ? 'bg-black/8 text-neutral-800' : 'bg-white/14 text-white'
                    }`}
                  >
                    Esc
                  </button>
                  <button
                    type="button"
                    aria-label="Sil"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => air.sendDirectKey('Delete')}
                    className={`flex h-8 items-center justify-center rounded-full px-2.5 text-xs font-semibold ${
                      isLight ? 'bg-black/8 text-neutral-800' : 'bg-white/14 text-white'
                    }`}
                  >
                    ⌫
                  </button>
                </div>
              )}

              <GlassButton
                type="submit"
                size="md"
                tint={isLight ? 0.45 : 0.24}
                aria-label="Gönder"
                icon={<HugeiconsIcon icon={ArrowUp02Icon} />}
                className="w-10 !px-0"
              />
            </form>

            {!air.keyboardOpen && (
              <div className="grid w-full max-w-[540px] grid-cols-[1fr_auto_1fr] items-center gap-3">
                <div className="justify-self-start">
                  <GlassButton
                    size="md"
                    tint={isLight ? 0.5 : 0.26}
                    icon={<HugeiconsIcon icon={air.pinnedTouch ? Cancel01Icon : SlidersHorizontalIcon} />}
                    iconPosition="start"
                    onClick={() => (air.pinnedTouch ? air.clearTouch() : openPanel('control'))}
                  >
                    {air.pinnedTouch ? 'Temizle' : 'Kontrol'}
                  </GlassButton>
                </div>

                <div className="relative flex items-center justify-center">
                  {air.speechDetected && (
                    <span
                      aria-hidden="true"
                      className="voice-listening-ring pointer-events-none absolute -inset-2 rounded-full border-2 border-white/80"
                    />
                  )}
                  <div
                    ref={air.voiceOrbRef}
                    style={{
                      transform: 'scale(1)',
                      transition: 'transform 80ms ease-out',
                      willChange: 'transform',
                    }}
                  >
                    <GlassButton
                      size="lg"
                      material={air.listening ? 'tinted' : 'clear'}
                      tint={isLight ? 0.52 : 0.24}
                      aria-label={air.listening ? 'Mikrofonu kapat' : 'Sesli komut başlat'}
                      icon={<HugeiconsIcon icon={Mic01Icon} />}
                      onClick={() => void air.toggleVoice()}
                      className={`w-14 !px-0 ${
                        air.speechDetected
                          ? 'bg-emerald-600 text-white'
                          : air.listening
                            ? 'bg-neutral-900 text-white'
                            : ''
                      }`}
                    />
                  </div>
                </div>

                <div className="justify-self-end">
                  <GlassButton
                    size="md"
                    material={air.runActive ? 'tinted' : 'clear'}
                    tint={isLight ? 0.5 : 0.26}
                    icon={<HugeiconsIcon icon={StopIcon} />}
                    iconPosition="start"
                    className={air.runActive ? 'bg-red-600 text-white' : ''}
                    onPointerDown={() => air.triggerStop('phone_stop')}
                  >
                    STOP
                  </GlassButton>
                </div>
              </div>
            )}
          </footer>
        </>
      )}

      {/* Risk-2 Approval Overlay (only when NOT in YOLO mode) */}
      {air.approval && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/42 p-5 backdrop-blur-md">
          <div className="flex w-full max-w-[400px] flex-col gap-3">
            <GlassCard blur={4} tint={0.38} optics={ARCHITECTURAL_CARD_OPTICS} className="rounded-[30px] p-6 text-white">
              <div className="mb-2 flex items-center justify-between text-xs font-medium text-white/75">
                <span>Güvenlik Onayı · Risk 2</span>
                <span className="font-mono tabular-nums">{air.approvalRemain}s</span>
              </div>
              <h2 className="text-[21px] font-semibold leading-snug tracking-tight text-white">
                {air.approval.title}
              </h2>
              <p className="mt-2 text-[14px] leading-relaxed text-white/82 break-words">{air.approval.detail}</p>
              <div className="mt-5">
                <GlassSlideToConfirm
                  size="md"
                  fillClassName="bg-red-600 text-white"
                  pendingLabel="Onaylanıyor"
                  successLabel="Onaylandı"
                  onConfirm={() => air.respondApproval(true)}
                >
                  Onaylamak için kaydır
                </GlassSlideToConfirm>
              </div>
            </GlassCard>

            <GlassButton size="lg" tint={0.3} className="w-full" onClick={() => air.respondApproval(false)}>
              İptal
            </GlassButton>
          </div>
        </div>
      )}

      {/* Redesigned 2-Tab Apple Control Center & Activity Sheet */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-40 flex items-end justify-center bg-black/42 p-3 pb-[max(14px,env(safe-area-inset-bottom))] backdrop-blur-sm"
          onClick={(e) => {
            if (e.target === e.currentTarget) setDrawerOpen(false)
          }}
        >
          <GlassCard
            blur={4}
            tint={isLight ? 0.78 : 0.46}
            optics={isLight ? undefined : ARCHITECTURAL_CARD_OPTICS}
            className={`flex max-h-[78dvh] w-full max-w-[480px] flex-col gap-4 overflow-y-auto rounded-[32px] p-5 ${
              isLight ? 'text-neutral-900' : 'text-white'
            }`}
          >
            {/* Sheet Header with Segmented Tabs */}
            <div className="flex items-center justify-between gap-3">
              <GlassTabs<'control' | 'timeline'>
                aria-label="Panel sekmesi"
                size="sm"
                value={drawerTab}
                onValueChange={setDrawerTab}
                options={[
                  {
                    value: 'control',
                    label: (
                      <span className="inline-flex items-center gap-1.5">
                        <HugeiconsIcon icon={SlidersHorizontalIcon} className="size-3.5" />
                        Kontrol
                      </span>
                    ),
                  },
                  {
                    value: 'timeline',
                    label: (
                      <span className="inline-flex items-center gap-1.5">
                        <HugeiconsIcon icon={Activity01Icon} className="size-3.5" />
                        Akış {air.steps.length > 0 ? `(${air.steps.length})` : ''}
                      </span>
                    ),
                  },
                ]}
              />
              <button
                type="button"
                aria-label="Kapat"
                onClick={() => setDrawerOpen(false)}
                className={`flex size-8 items-center justify-center rounded-full ${
                  isLight ? 'bg-black/8 text-neutral-700' : 'bg-white/14 text-white/85'
                }`}
              >
                <HugeiconsIcon icon={Cancel01Icon} className="size-4" />
              </button>
            </div>

            {drawerTab === 'control' ? (
              <div className="flex flex-col gap-4">
                {/* 3-Way Mode Selector (Dry / Live / YOLO) */}
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-between">
                    <span className={`text-[11px] font-semibold tracking-wide ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>
                      Çalışma Modu
                    </span>
                    {activeMode === 'yolo' && (
                      <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-amber-400">
                        <HugeiconsIcon icon={ZapIcon} className="size-3" />
                        Onaysız tam hız (STOP aktif)
                      </span>
                    )}
                  </div>
                  <GlassTabs<'dry' | 'live' | 'yolo'>
                    aria-label="Çalışma modu"
                    size="md"
                    value={activeMode}
                    onValueChange={(next) => {
                      if (next !== 'dry' && !air.hello.allowLiveMode) return
                      air.setMode(next)
                    }}
                    className="w-full justify-between"
                    options={[
                      { value: 'dry', label: 'Dry' },
                      { value: 'live', label: 'Live' },
                      { value: 'yolo', label: 'YOLO ⚡' },
                    ]}
                  />
                </div>

                {/* 5-Way Backdrop Swatches */}
                <div className="flex flex-col gap-2">
                  <span className={`text-[11px] font-semibold tracking-wide ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>
                    Arka Plan
                  </span>
                  <div className="grid grid-cols-5 gap-2">
                    {THEMES.map((t) => {
                      const active = theme === t.id
                      return (
                        <button
                          key={t.id}
                          type="button"
                          onClick={() => selectTheme(t.id)}
                          className={`flex flex-col items-center gap-1.5 rounded-2xl p-2 transition-all ${
                            active
                              ? isLight
                                ? 'bg-black/10 ring-1 ring-neutral-900/40'
                                : 'bg-white/18 ring-1 ring-white/65'
                              : isLight
                                ? 'bg-black/[0.04]'
                                : 'bg-white/[0.06]'
                          }`}
                        >
                          <span
                            className="size-7 rounded-full border border-white/40 shadow-sm"
                            style={{ background: t.swatch }}
                          />
                          <span className="text-[10.5px] font-semibold">{t.label}</span>
                        </button>
                      )
                    })}
                  </div>
                </div>

                {/* Clean iOS Control Center 2x3 Action Tiles */}
                <div className="flex flex-col gap-2">
                  <span className={`text-[11px] font-semibold tracking-wide ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>
                    Hızlı Aksiyonlar
                  </span>
                  <div className="grid grid-cols-3 gap-2">
                    {CONTROL_TILES.map((tile) => (
                      <button
                        key={tile.label}
                        type="button"
                        onClick={() => {
                          setDrawerOpen(false)
                          air.sendCommand(tile.cmd, 'text')
                        }}
                        className={`flex flex-col items-center justify-center gap-1.5 rounded-2xl px-2 py-3 text-center transition-transform active:scale-95 ${
                          isLight
                            ? 'bg-black/[0.05] text-neutral-900 hover:bg-black/[0.09]'
                            : 'bg-white/[0.09] text-white hover:bg-white/[0.14]'
                        }`}
                      >
                        <HugeiconsIcon icon={tile.icon} className="size-5 opacity-90" />
                        <span className="text-[11.5px] font-medium">{tile.label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            ) : (
              /* Clean Vertical Timeline Tab */
              <div className="flex flex-col gap-3">
                <div
                  className={`flex items-center justify-between rounded-2xl px-3.5 py-2.5 font-mono text-[11.5px] tabular-nums ${
                    isLight ? 'bg-black/[0.05] text-neutral-700' : 'bg-white/[0.08] text-white/80'
                  }`}
                >
                  <span>D2 {air.d2Ms !== null ? `${air.d2Ms}ms` : '—'}</span>
                  <span className="opacity-35">·</span>
                  <span>Cache {air.cachePct !== null ? `${air.cachePct}%` : '—'}</span>
                  <span className="opacity-35">·</span>
                  <span>{air.fps} fps</span>
                  {air.steps.length > 0 && (
                    <button
                      type="button"
                      onClick={air.clearSteps}
                      className="ml-1 font-sans text-[11px] font-semibold underline underline-offset-2 opacity-80"
                    >
                      Temizle
                    </button>
                  )}
                </div>

                <div className="flex max-h-64 flex-col gap-1 overflow-y-auto pr-1">
                  {air.steps.length === 0 ? (
                    <p className={`py-8 text-center text-[13px] ${isLight ? 'text-neutral-500' : 'text-white/60'}`}>
                      Konuş veya ekrana dokun — adımlar burada temiz bir zaman çizelgesiyle akacak.
                    </p>
                  ) : (
                    air.steps.map((s) => (
                      <div
                        key={s.id}
                        className="flex items-center justify-between gap-3 rounded-xl px-2.5 py-2"
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span
                            className={`size-2 shrink-0 rounded-full ${
                              s.status === 'done'
                                ? 'bg-emerald-400'
                                : s.status === 'running'
                                  ? 'animate-pulse bg-amber-300'
                                  : s.status === 'failed' || s.status === 'aborted'
                                    ? 'bg-red-400'
                                    : s.status === 'paused'
                                      ? 'bg-amber-400'
                                      : 'bg-white/35'
                            }`}
                          />
                          <span className="truncate text-[13px] font-medium">{s.detail}</span>
                        </div>
                        <span className="shrink-0 font-mono text-[11px] tabular-nums opacity-65">
                          {s.ms ? `${s.ms}ms` : ''}
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}
          </GlassCard>
        </div>
      )}
      </div>
    </>
  )
}
