/** The agent cursor's motion on the phone: a pure value, its position a function of time.
 *
 * Ported from the iOS app's `AgentCursorMotion`: a Bézier flight from wherever the cursor was drawn to the
 * event's point, then (drag / draw) a walk along its path. Coordinates are normalized (0...1) over the
 * Mac's screen. Actions on the Mac never wait for this animation. */

export type AgentCursorKind = 'click' | 'double_click' | 'right_click' | 'drag' | 'draw' | 'scroll' | 'type' | 'key' | 'status'

/** The `agent_cursor` payload the server broadcasts (`AgentCursorEvent`). */
export interface AgentCursorEvent {
  kind: AgentCursorKind
  x: number | null
  y: number | null
  path: number[][]
  duration_ms: number
  label: string
  screen_w: number
  screen_h: number
  seq: number
}

export interface Point {
  x: number
  y: number
}

export interface CursorMotion {
  seq: number
  kind: AgentCursorKind
  from: Point
  to: Point
  path: Point[]
  /** performance.now() milliseconds. */
  start: number
  flightMs: number
  pathMs: number
}

const PULSE_MS = 360

export function cursorSample(motion: CursorMotion, now: number, reducedMotion: boolean): {
  point: Point; pulse: number | null; animating: boolean
} {
  const end = motionEnd(motion)
  if (reducedMotion) return { point: positionAt(motion, end), pulse: null, animating: false }
  const elapsed = now - end
  const pulses = motion.kind === 'click' || motion.kind === 'double_click' || motion.kind === 'right_click'
  return {
    point: positionAt(motion, now),
    pulse: pulses && elapsed >= 0 && elapsed < PULSE_MS ? elapsed / PULSE_MS : null,
    animating: now < end + (pulses ? PULSE_MS : 0),
  }
}

export function motionEnd(motion: CursorMotion): number {
  return motion.start + motion.flightMs + motion.pathMs
}

/** The next leg from an event, continuing from `previous`; null for a stale or position-less first event. */
export function nextMotion(
  previous: CursorMotion | null,
  event: AgentCursorEvent,
  fallbackW: number,
  fallbackH: number,
  now: number,
): CursorMotion | null {
  if (previous && event.seq !== 0 && event.seq <= previous.seq) return null
  const w = Math.max(1, event.screen_w || fallbackW)
  const h = Math.max(1, event.screen_h || fallbackH)
  const path = event.path.filter((pair) => pair.length >= 2).map((pair) => ({ x: pair[0] / w, y: pair[1] / h }))
  const target = event.x !== null && event.y !== null ? { x: event.x / w, y: event.y / h } : null
  const current = previous ? positionAt(previous, now) : null
  const to = path[0] ?? target ?? current
  if (!to) return null
  const from = current ?? to
  const distancePt = Math.hypot((to.x - from.x) * w, (to.y - from.y) * h)
  const isPathKind = event.kind === 'drag' || event.kind === 'draw'
  const flightS =
    distancePt < 1 ? 0 : Math.min(Math.max(distancePt / 2200, isPathKind ? 0.06 : 0.16), isPathKind ? 0.2 : 0.42)
  const walkS = isPathKind && path.length >= 2 ? Math.max(0.06, event.duration_ms / 1000 - flightS) : 0
  return {
    seq: event.seq,
    kind: event.kind,
    from,
    to,
    path: isPathKind ? path : [],
    start: now,
    flightMs: flightS * 1000,
    pathMs: walkS * 1000,
  }
}

function easeInOut(u: number): number {
  return u < 0.5 ? 4 * u * u * u : 1 - (-2 * u + 2) ** 3 / 2
}

export function positionAt(motion: CursorMotion, now: number): Point {
  const t = now - motion.start
  const { from, to, path } = motion
  if (t < motion.flightMs && motion.flightMs > 0) {
    const u = easeInOut(Math.max(0, t / motion.flightMs))
    const d = Math.hypot(to.x - from.x, to.y - from.y)
    const control = { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 - Math.min(d * 0.18, 0.07) }
    const a = (1 - u) * (1 - u)
    const b = 2 * (1 - u) * u
    const c = u * u
    return { x: a * from.x + b * control.x + c * to.x, y: a * from.y + b * control.y + c * to.y }
  }
  if (path.length < 2 || motion.pathMs <= 0) return path[path.length - 1] ?? to
  const f = Math.max(0, Math.min(1, (t - motion.flightMs) / motion.pathMs))
  const lengths = [0]
  for (let i = 1; i < path.length; i++) {
    lengths.push(lengths[i - 1] + Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y))
  }
  const goal = f * lengths[lengths.length - 1]
  let i = 1
  while (i < lengths.length - 1 && lengths[i] < goal) i++
  const seg = Math.max(lengths[i] - lengths[i - 1], 0.000001)
  const k = (goal - lengths[i - 1]) / seg
  return { x: path[i - 1].x + (path[i].x - path[i - 1].x) * k, y: path[i - 1].y + (path[i].y - path[i - 1].y) * k }
}

const CURSOR_KINDS: readonly AgentCursorKind[] = ['click', 'double_click', 'right_click', 'drag', 'draw', 'scroll', 'type', 'key', 'status']

function isCursorKind(value: unknown): value is AgentCursorKind {
  return typeof value === 'string' && (CURSOR_KINDS as readonly string[]).includes(value)
}

function optionalNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

/** The typed event from an `agent_cursor` payload; throws on a payload the server's model cannot produce. */
export function parseAgentCursorEvent(payload: Record<string, unknown>): AgentCursorEvent {
  const { kind, path } = payload
  if (!isCursorKind(kind)) throw new Error(`agent_cursor has an unknown kind: ${JSON.stringify(kind)}`)
  if (!Array.isArray(path)) throw new Error(`agent_cursor path is not a list: ${JSON.stringify(path)}`)
  return {
    kind,
    x: optionalNumber(payload.x),
    y: optionalNumber(payload.y),
    path: path.filter((pair): pair is number[] => Array.isArray(pair) && pair.every((v) => typeof v === 'number')),
    duration_ms: optionalNumber(payload.duration_ms) ?? 0,
    label: typeof payload.label === 'string' ? payload.label : '',
    screen_w: optionalNumber(payload.screen_w) ?? 0,
    screen_h: optionalNumber(payload.screen_h) ?? 0,
    seq: optionalNumber(payload.seq) ?? 0,
  }
}
