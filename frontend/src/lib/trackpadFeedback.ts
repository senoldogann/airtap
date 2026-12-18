import type { Point } from './cursorMotion'

export type TrackpadPointer = Point & { holding: boolean; movedAt: number | null }
export type TrackpadPointerSource = ReturnType<typeof createTrackpadPointer>

/** Phone-local prediction. Motion subscribers can paint without updating React or waiting for the Mac. */
export function createTrackpadPointer(start: Point) {
  let state: TrackpadPointer = { ...start, holding: false, movedAt: null }
  const listeners = new Set<() => void>()
  const publish = (next: TrackpadPointer) => {
    state = next
    for (const listener of listeners) listener()
  }
  return {
    read: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    anchor(point: Point) { publish({ ...point, holding: state.holding, movedAt: null }) },
    move(x: number, y: number, now: number) {
      if (x !== state.x || y !== state.y) publish({ x, y, holding: state.holding, movedAt: now })
    },
    setHolding(holding: boolean) {
      if (holding !== state.holding) publish({ ...state, holding })
    },
  }
}

interface FrameClock { request(fn: () => void): number; cancel(id: number): void }

const browserClock: FrameClock = {
  request: fn => requestAnimationFrame(fn),
  cancel: id => cancelAnimationFrame(id),
}

/** Lead with one move; stay latest-wins until the next display refresh. Edges flush in order. */
export function createTrackpadFrame(flush: () => void, clock = browserClock) {
  let pending: number | null = null
  let dirty = false
  const arm = () => {
    if (pending !== null) return
    pending = clock.request(() => {
      pending = null
      if (!dirty) return // Only an empty interval returns to leading-edge mode.
      dirty = false
      arm()
      flush()
    })
  }
  const defer = () => { dirty = true; arm() }
  const cancel = () => {
    if (pending !== null) clock.cancel(pending)
    pending = null
    dirty = false
  }
  return {
    defer,
    cancel,
    pushMove() {
      if (pending !== null) { dirty = true; return }
      arm()
      flush()
    },
    flushNow() { cancel(); flush() },
  }
}

export const TRAIL_MS = 160
export const MAX_TRAIL_POINTS = 10
const TRAIL_PX = 46

type TimedPoint = Point & { at: number }

/** Latest rendered points rather than touch samples; never grow with a gesture's duration or velocity. */
export class PointerTrail {
  readonly samples: TimedPoint[] = []
  private last: Point | null = null

  clear() {
    this.samples.length = 0
    this.last = null
  }

  record(pointer: TrackpadPointer | null, now: number, reducedMotion: boolean) {
    if (!pointer || reducedMotion || pointer.movedAt === null) {
      this.clear()
      this.last = pointer
      return
    }
    while (this.samples[0] && now - this.samples[0].at >= TRAIL_MS) this.samples.shift()
    if (this.last && (pointer.x !== this.last.x || pointer.y !== this.last.y) && now - pointer.movedAt < TRAIL_MS) {
      if (!this.samples.length) this.samples.push({ ...this.last, at: pointer.movedAt })
      this.samples.push({ x: pointer.x, y: pointer.y, at: pointer.movedAt })
      if (this.samples.length > MAX_TRAIL_POINTS) this.samples.shift()
    }
    this.last = pointer
  }
}

/** Two antialiased rail vertices per point: x, y, opacity, side. Project after clipping/zoom. */
export function writeTrackpadTrail(dst: Float32Array, samples: readonly TimedPoint[], project: (p: Point) => Point, now: number): number {
  const end = samples.at(-1)
  if (samples.length < 2 || !end || now - end.at >= TRAIL_MS) return 0
  let last = project(end)
  let length = 0
  let count = 0
  const pair = (p: Point, nx: number, ny: number, at: number, taper: number) => {
    const fade = Math.max(0, 1 - (now - at) / TRAIL_MS)
    const width = 0.25 + 0.7 * taper
    const alpha = .78 * fade * taper
    dst.set([p.x - nx * width, p.y - ny * width, alpha, -1, p.x + nx * width, p.y + ny * width, alpha, 1], count * 4)
    count += 2
  }
  for (let i = samples.length - 2; i >= 0; i--) {
    const sample = samples[i]
    const p = project(sample)
    const dx = p.x - last.x, dy = p.y - last.y
    const dist = Math.hypot(dx, dy)
    if (dist < 0.5) continue
    const nx = -dy / dist, ny = dx / dist
    if (!count) pair(last, nx, ny, end.at, 1)
    const span = Math.min(dist, TRAIL_PX - length)
    length += span
    const taper = i === 0 ? 0 : 1 - length / TRAIL_PX
    pair({ x: last.x + dx * span / dist, y: last.y + dy * span / dist }, nx, ny, sample.at, taper)
    last = p
    if (length >= TRAIL_PX) break
  }
  return count
}
