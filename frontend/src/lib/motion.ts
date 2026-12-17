// Finger motion helpers shared by direct and trackpad modes: fling (scroll inertia) and three-finger swipes.

export type Sample = { t: number; dx: number; dy: number }

const VELOCITY_WINDOW_MS = 90
/** Below this a release is a stop, not a flick (px per ms). */
const FLING_MIN_SPEED = 0.45
/** Per 60 Hz frame, as RustDesk's mobile client decays its fling (0.97); a bit quicker to stop. */
const FLING_DECAY = 0.95
const FLING_STOP_SPEED = 0.03
const SWIPE_MIN_PX = 40

/** Keeps the samples of the last velocity window, newest last. */
export function addSample(samples: readonly Sample[], s: Sample): Sample[] {
  return [...samples.filter((p) => s.t - p.t <= VELOCITY_WINDOW_MS), s]
}

/** The finger's speed at release (px/ms), or null when it was not a flick. */
export function releaseVelocity(samples: readonly Sample[], now: number): { vx: number; vy: number } | null {
  const recent = samples.filter((p) => now - p.t <= VELOCITY_WINDOW_MS)
  if (recent.length < 2) return null
  const span = Math.max(16, now - recent[0].t)
  const vx = recent.slice(1).reduce((a, p) => a + p.dx, 0) / span
  const vy = recent.slice(1).reduce((a, p) => a + p.dy, 0) / span
  return Math.hypot(vx, vy) >= FLING_MIN_SPEED ? { vx, vy } : null
}

/**
 * Continues a flicked scroll: calls `step(dx, dy)` in px each animation frame with a decaying speed.
 * Returns a function that stops it (a new touch stops a fling, as on any touch screen).
 */
export function startFling(v: { vx: number; vy: number }, step: (dx: number, dy: number) => void): () => void {
  let { vx, vy } = v
  let last = performance.now()
  let raf = requestAnimationFrame(function tick(now: number) {
    const dt = Math.min(48, now - last)
    last = now
    const decay = FLING_DECAY ** (dt / 16.7)
    vx *= decay
    vy *= decay
    if (Math.hypot(vx, vy) < FLING_STOP_SPEED) return
    step(vx * dt, vy * dt)
    raf = requestAnimationFrame(tick)
  })
  return () => cancelAnimationFrame(raf)
}

/**
 * The macOS shortcut for a three-finger swipe (Screens 5 maps them the same way): up = Mission Control,
 * down = App Exposé, left / right = the next / previous Space (the content moves with the fingers).
 */
export function threeFingerShortcut(dx: number, dy: number): string[] | null {
  if (Math.hypot(dx, dy) < SWIPE_MIN_PX) return null
  if (Math.abs(dy) >= Math.abs(dx)) return dy < 0 ? ['ctrl', 'up'] : ['ctrl', 'down']
  return dx < 0 ? ['ctrl', 'right'] : ['ctrl', 'left']
}
