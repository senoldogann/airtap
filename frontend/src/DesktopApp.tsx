import { useEffect, useRef, useState } from 'react'
import { HugeiconsIcon } from '@hugeicons/react'
import {
  ArrowRight01Icon,
  Copy01Icon,
  Delete01Icon,
  SmartPhone01Icon,
  StopIcon,
  Tick01Icon,
  ViewIcon,
  ViewOffIcon,
} from '@hugeicons/core-free-icons'
import {
  GlassButton,
  GlassCard,
  GlassCounter,
  GlassSlideToConfirm,
  GlassStyles,
  GlassTabs,
  setGlassTempo,
} from '@/components/liquid-glass'
import { useAirtap } from '@/hooks/useAirtap'

type DesktopTheme = 'studio' | 'travertine' | 'silver' | 'graphite'

const DESKTOP_THEMES: Array<{ id: DesktopTheme; label: string }> = [
  { id: 'studio', label: 'Beton' },
  { id: 'travertine', label: 'Taş' },
  { id: 'silver', label: 'Izgara' },
  { id: 'graphite', label: 'Grafit' },
]

const QUICK_TESTS = [
  { label: "Safari'yi aç", cmd: "Safari'yi aç" },
  { label: 'Ekranı özetle', cmd: 'Ekranda ne var özetle' },
  { label: 'Yeni sekme', cmd: 'Yeni sekme aç' },
  { label: 'Oynat / Duraklat', cmd: 'Oynat' },
  { label: 'Risk-2 Testi', cmd: 'Terminalde rm -rf /tmp/airtap-test çalıştır', risk: true },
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

function loadDesktopTheme(): DesktopTheme {
  try {
    const v = localStorage.getItem('airtap_desktop_theme') as DesktopTheme | null
    if (v && DESKTOP_THEMES.some((t) => t.id === v)) return v
  } catch {
    // ignore
  }
  return 'studio'
}

export function DesktopApp() {
  useEffect(() => {
    setGlassTempo('quick')
  }, [])

  const [previewOn, setPreviewOn] = useState(false)
  const [theme, setTheme] = useState<DesktopTheme>(loadDesktopTheme)
  const [cmdInput, setCmdInput] = useState('')
  const [copied, setCopied] = useState(false)
  const lastEscRef = useRef(0)

  const air = useAirtap({ mode: 'desktop', enableStream: previewOn })
  const isLight = theme === 'travertine' || theme === 'silver'
  const activeMode: 'dry' | 'live' | 'yolo' = air.hello.dryRun ? 'dry' : air.hello.yoloMode ? 'yolo' : 'live'

  useEffect(() => {
    const colors: Record<DesktopTheme, string> = {
      studio: '#7c7870',
      travertine: '#e6dfd4',
      silver: '#f2f3f5',
      graphite: '#191816',
    }
    document.documentElement.style.backgroundColor = colors[theme]
    document.body.style.backgroundColor = colors[theme]
    document.documentElement.classList.toggle('dark', !isLight)
  }, [theme, isLight])

  const selectTheme = (next: DesktopTheme) => {
    setTheme(next)
    try {
      localStorage.setItem('airtap_desktop_theme', next)
    } catch {
      // ignore
    }
  }

  // Double-Esc local kill switch
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        const now = Date.now()
        if (now - lastEscRef.current < 700) {
          air.triggerStop('double_esc')
        }
        lastEscRef.current = now
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [air])

  const handleCopy = async () => {
    if (!air.hello.pairingUrl) return
    try {
      await navigator.clipboard.writeText(air.hello.pairingUrl)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // ignore
    }
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    const goal = cmdInput.trim()
    if (!goal) return
    air.sendCommand(goal, 'text')
    setCmdInput('')
  }

  const qrSrc = `/api/qr.svg?token=${encodeURIComponent(air.token)}`
  const mobileHref = `/m?token=${encodeURIComponent(air.token)}`

  return (
    <div className={`relative min-h-dvh w-full ${isLight ? 'text-neutral-900' : 'text-[#f8f7f4]'}`}>
      <GlassStyles />
      <div className="studio-backdrop" data-theme={theme} aria-hidden="true" />

      <div className="relative z-10 mx-auto flex min-h-dvh max-w-[1080px] flex-col gap-5 px-5 py-6">
        {/* Top Bar — 40px Glass controls row */}
        <header
          className={`flex flex-wrap items-center justify-between gap-3 rounded-[26px] px-4 py-3 ${
            isLight ? 'studio-panel-light' : 'studio-panel'
          }`}
        >
          <div className="flex min-w-0 items-center gap-3">
            <div
              className={`flex size-9 shrink-0 items-center justify-center rounded-xl border text-[15px] font-bold tracking-tight ${
                isLight
                  ? 'border-black/10 bg-neutral-900 text-white'
                  : 'border-white/35 bg-white/90 text-neutral-900'
              }`}
            >
              A
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="text-[16px] font-semibold tracking-tight">Airtap</h1>
                {air.hello.escArmed && (
                  <span
                    className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${
                      isLight ? 'bg-emerald-700/12 text-emerald-800' : 'bg-emerald-400/20 text-emerald-200'
                    }`}
                  >
                    Esc×2 Hazır
                  </span>
                )}
              </div>
              <p className={`truncate text-xs ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                {air.hello.deciderModel} · {air.hello.plannerModel} ·{' '}
                {air.hello.liveVoiceAvailable ? air.hello.liveModel : 'Browser STT'}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <GlassTabs<'dry' | 'live' | 'yolo'>
              aria-label="Çalışma modu"
              size="md"
              value={activeMode}
              onValueChange={(next) => {
                if (next !== 'dry' && !air.hello.allowLiveMode) return
                air.setMode(next)
              }}
              options={[
                { value: 'dry', label: 'Dry-Run' },
                { value: 'live', label: air.hello.allowLiveMode ? 'Live' : 'Live (Kilitli)' },
                { value: 'yolo', label: 'YOLO ⚡' },
              ]}
            />

            <GlassTabs<DesktopTheme>
              aria-label="Tema"
              size="sm"
              value={theme}
              onValueChange={selectTheme}
              options={DESKTOP_THEMES.map((t) => ({ value: t.id, label: t.label }))}
            />

            <GlassButton
              size="md"
              material="tinted"
              icon={<HugeiconsIcon icon={StopIcon} />}
              iconPosition="start"
              className="bg-red-600 text-white"
              onClick={() => air.triggerStop('desktop_stop')}
            >
              STOP · Esc×2
            </GlassButton>
          </div>
        </header>

        {/* Main 2-Column Architectural Bento */}
        <main className="grid flex-1 grid-cols-1 items-start gap-4 md:grid-cols-[324px_minmax(0,1fr)]">
          {/* Left Rail */}
          <div className="flex flex-col gap-4">
            <GlassCard
              blur={3}
              tint={isLight ? 0.64 : 0.36}
              optics={isLight ? undefined : ARCHITECTURAL_CARD_OPTICS}
              className="rounded-[28px] p-5"
            >
              <div className="mb-3.5 flex items-center justify-between">
                <span className={`text-[11px] font-semibold tracking-wider uppercase ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                  Telefon Eşleştirme
                </span>
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-400">
                  <span className="size-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]" />
                  {air.hello.connectedClients} bağlı
                </span>
              </div>

              <div className="mb-4 flex items-center justify-center rounded-[20px] bg-white p-3.5 shadow-[0_12px_28px_rgba(0,0,0,0.16)]">
                <img src={qrSrc} alt="Telefon ile okut" className="block size-48 rounded-md" />
              </div>

              <div className="flex flex-col gap-2.5">
                <div
                  className={`flex items-center gap-2 rounded-2xl px-3 py-2 ${
                    isLight ? 'bg-black/[0.06]' : 'bg-black/28'
                  }`}
                >
                  <span className={`min-w-0 flex-1 truncate font-mono text-[11px] ${isLight ? 'text-neutral-700' : 'text-white/75'}`}>
                    {air.hello.pairingUrl || '—'}
                  </span>
                  <GlassButton
                    size="sm"
                    tint={isLight ? 0.55 : 0.25}
                    icon={<HugeiconsIcon icon={copied ? Tick01Icon : Copy01Icon} />}
                    iconPosition="start"
                    onClick={() => void handleCopy()}
                  >
                    {copied ? 'Kopyalandı' : 'Kopyala'}
                  </GlassButton>
                </div>

                <GlassButton
                  asChild
                  size="md"
                  tint={isLight ? 0.55 : 0.26}
                  icon={<HugeiconsIcon icon={ArrowRight01Icon} />}
                  iconPosition="end"
                  className="w-full"
                >
                  <a href={mobileHref} target="_blank" rel="noopener noreferrer">
                    <HugeiconsIcon icon={SmartPhone01Icon} className="size-4" />
                    <span>Telefon Arayüzünü Aç</span>
                  </a>
                </GlassButton>
              </div>
            </GlassCard>

            <section className={`rounded-[26px] p-4 ${isLight ? 'studio-panel-light' : 'studio-panel'}`}>
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className={`text-[11px] font-semibold tracking-wider uppercase ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                  Canlı Yayın Testi {previewOn ? `· ${air.fps}fps` : ''}
                </span>
                <GlassButton
                  size="sm"
                  tint={isLight ? 0.55 : 0.25}
                  icon={<HugeiconsIcon icon={previewOn ? ViewOffIcon : ViewIcon} />}
                  iconPosition="start"
                  onClick={() => setPreviewOn((v) => !v)}
                >
                  {previewOn ? 'Kapat' : 'Önizle'}
                </GlassButton>
              </div>
              {!previewOn ? (
                <p className={`text-xs leading-relaxed ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                  Tek ekranda sonsuz ayna oluşmaması için kapalı başlar. Yayın akışını doğrulamak için açabilirsin.
                </p>
              ) : (
                <div className="overflow-hidden rounded-2xl border border-white/20 bg-black/40">
                  <canvas
                    ref={air.canvasRef}
                    className="block h-auto w-full cursor-crosshair"
                    onClick={(e) => {
                      const rect = e.currentTarget.getBoundingClientRect()
                      if (!rect.width || !rect.height) return
                      air.previewTouch(
                        Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width)),
                        Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height)),
                      )
                    }}
                  />
                </div>
              )}
            </section>
          </div>

          {/* Right Main Panel */}
          <section className={`flex flex-col gap-4 rounded-[28px] p-5 ${isLight ? 'studio-panel-light' : 'studio-panel'}`}>
            <div className="flex items-center justify-between gap-2">
              <span className={`text-[11px] font-semibold tracking-wider uppercase ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                Hibrit Motor Akışı
              </span>
              <span className="truncate text-xs font-medium">{air.statusMessage}</span>
            </div>

            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              <div className={`rounded-2xl p-3 ${isLight ? 'bg-black/[0.045]' : 'bg-white/[0.08]'}`}>
                <div className={`text-[11px] ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>Decision 2</div>
                <div className="mt-1 font-mono text-[16px] font-semibold tabular-nums">
                  {air.d2Ms !== null ? (
                    <>
                      <GlassCounter value={air.d2Ms} />ms
                    </>
                  ) : (
                    '—'
                  )}
                </div>
              </div>
              <div className={`rounded-2xl p-3 ${isLight ? 'bg-black/[0.045]' : 'bg-white/[0.08]'}`}>
                <div className={`text-[11px] ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>Cache Hit</div>
                <div className="mt-1 font-mono text-[16px] font-semibold tabular-nums">
                  {air.cachePct !== null ? (
                    <>
                      <GlassCounter value={air.cachePct} />%
                    </>
                  ) : (
                    '—'
                  )}
                </div>
              </div>
              <div className={`rounded-2xl p-3 ${isLight ? 'bg-black/[0.045]' : 'bg-white/[0.08]'}`}>
                <div className={`text-[11px] ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>Toplam Maliyet</div>
                <div className="mt-1 font-mono text-[16px] font-semibold tabular-nums">
                  ${air.totalCost.toFixed(4)}
                </div>
              </div>
              <div className={`rounded-2xl p-3 ${isLight ? 'bg-black/[0.045]' : 'bg-white/[0.08]'}`}>
                <div className={`text-[11px] ${isLight ? 'text-neutral-600' : 'text-white/65'}`}>Son Süre</div>
                <div className="mt-1 font-mono text-[16px] font-semibold tabular-nums">
                  {air.lastRunMs !== null ? `${air.lastRunMs}ms` : '—'}
                </div>
              </div>
            </div>

            {air.approval && (
              <GlassCard blur={3} tint={0.42} optics={ARCHITECTURAL_CARD_OPTICS} className="rounded-[24px] p-4 text-white">
                <div className="mb-1 flex items-center justify-between text-xs text-amber-200">
                  <span className="font-semibold">Güvenlik Onayı Gerekli · Risk 2</span>
                  <span className="font-mono tabular-nums">{air.approvalRemain}s</span>
                </div>
                <h4 className="text-[15px] font-semibold">{air.approval.title}</h4>
                <p className="mt-0.5 text-xs text-white/80">{air.approval.detail}</p>
                <div className="mt-3 flex flex-wrap items-center gap-3">
                  <div className="min-w-[220px] flex-1">
                    <GlassSlideToConfirm
                      size="sm"
                      fillClassName="bg-red-600 text-white"
                      pendingLabel="Onaylanıyor"
                      successLabel="Onaylandı"
                      onConfirm={() => air.respondApproval(true)}
                    >
                      Onaylamak için kaydır
                    </GlassSlideToConfirm>
                  </div>
                  <GlassButton size="md" tint={0.28} onClick={() => air.respondApproval(false)}>
                    İptal
                  </GlassButton>
                </div>
              </GlassCard>
            )}

            <form onSubmit={handleSubmit} className="flex items-center gap-2.5">
              <input
                type="text"
                value={cmdInput}
                onChange={(e) => setCmdInput(e.target.value)}
                placeholder="Test komutu yaz (örn: YouTube'da yeraltı 1. bölüm aç)..."
                autoComplete="off"
                className={`h-10 min-w-0 flex-1 rounded-full border px-4 text-sm outline-none transition-colors ${
                  isLight
                    ? 'border-black/12 bg-white/75 text-neutral-900 placeholder:text-neutral-500 focus:border-neutral-900/35'
                    : 'border-white/22 bg-black/26 text-white placeholder:text-white/55 focus:border-white/45'
                }`}
              />
              <GlassButton type="submit" size="md" tint={isLight ? 0.55 : 0.25}>
                Çalıştır
              </GlassButton>
            </form>

            <div className="flex flex-wrap gap-2">
              {QUICK_TESTS.map((q) => (
                <GlassButton
                  key={q.label}
                  size="sm"
                  material={q.risk ? 'tinted' : 'clear'}
                  tint={isLight ? 0.55 : 0.24}
                  className={q.risk ? 'bg-amber-600 text-white' : ''}
                  onClick={() => air.sendCommand(q.cmd, 'text')}
                >
                  {q.label}
                </GlassButton>
              ))}
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between">
                <span className={`text-xs font-medium ${isLight ? 'text-neutral-600' : 'text-white/70'}`}>
                  Adım Zaman Çizelgesi
                </span>
                {air.steps.length > 0 && (
                  <GlassButton
                    size="sm"
                    tint={isLight ? 0.52 : 0.24}
                    icon={<HugeiconsIcon icon={Delete01Icon} />}
                    iconPosition="start"
                    onClick={air.clearSteps}
                  >
                    Temizle
                  </GlassButton>
                )}
              </div>

              <div className="flex max-h-[340px] min-h-[210px] flex-col gap-1.5 overflow-y-auto pr-0.5">
                {air.steps.length === 0 ? (
                  <div
                    className={`flex h-[200px] flex-col items-center justify-center gap-1 rounded-2xl border border-dashed p-5 text-center text-sm ${
                      isLight
                        ? 'border-black/14 bg-black/[0.02] text-neutral-600'
                        : 'border-white/18 bg-white/[0.03] text-white/65'
                    }`}
                  >
                    <span>Telefonundan QR kodu okut veya yukarıdan bir komut dene.</span>
                    <span className="text-xs opacity-70">Decision 2 refleksi, Macro Plan ve adımlar burada canlı akar.</span>
                  </div>
                ) : (
                  air.steps.map((s) => (
                    <div
                      key={s.id}
                      className={`flex items-center justify-between gap-3 rounded-2xl px-3.5 py-2.5 text-[13px] ${
                        isLight ? 'bg-black/[0.045]' : 'bg-white/[0.08]'
                      }`}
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
                        <span className="truncate">{s.detail}</span>
                      </div>
                      <span className="shrink-0 font-mono text-xs tabular-nums opacity-70">
                        {s.ms ? `${s.ms}ms` : ''}
                      </span>
                    </div>
                  ))
                )}
              </div>
            </div>
          </section>
        </main>

        <footer className={`flex flex-wrap items-center justify-between gap-2 px-2 text-xs ${isLight ? 'text-neutral-700' : 'text-white/75'}`}>
          <span>Acil durdurma: Esc × 2 veya telefondan STOP</span>
          <span className="font-mono">
            {air.hello.hostname} · {air.hello.screenW}×{air.hello.screenH}
          </span>
        </footer>
      </div>
    </div>
  )
}
