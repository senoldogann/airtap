/** The glitter the agent cursor sheds: pure values in the overlay's CSS pixels.
 *
 * A moving cursor leaves sparks along its path, a click throws a ring of them; each spark drifts,
 * slows, sinks a little and fades out with a twinkle. Every function returns new values. */

import type { Point } from './cursorMotion'

export interface Spark {
  x: number
  y: number
  vx: number
  vy: number
  /** Seconds lived and to live. */
  age: number
  life: number
  /** Sprite size, CSS px: up to 6 a round dot, above it a five-point star. */
  size: number
  /** 0...1 around the rainbow. */
  hue: number
  spin: number
  seed: number
}

/** Upper bound of sparks alive at once (the newest are kept). */
export const MAX_SPARKS = 320
/** Where sparks leave the arrow: the middle of its body, from the tip, in CSS px. */
export const BODY_OFFSET: Point = { x: 6, y: 13 }

const SPARK_SPACING_PX = 3.5
const MAX_TRAIL_PER_FRAME = 10
const DRAG_PER_S = 2.4
const GRAVITY_PX_S2 = 90

function spark(at: Point, speed: number, angle: number, hue: number, random: () => number): Spark {
  return {
    x: at.x,
    y: at.y,
    vx: Math.cos(angle) * speed,
    vy: Math.sin(angle) * speed,
    age: 0,
    life: 0.7 + random() * 0.8,
    size: random() < 0.6 ? 2 + random() * 2.5 : 7 + random() * 5,
    hue,
    spin: random() * Math.PI,
    seed: random() * 100,
  }
}

/** Sparks along the stretch the cursor's body moved this frame, one per few pixels. */
export function trailSparks(from: Point, to: Point, hueBase: number, random: () => number): Spark[] {
  const dx = to.x - from.x
  const dy = to.y - from.y
  const count = Math.min(MAX_TRAIL_PER_FRAME, Math.floor(Math.hypot(dx, dy) / SPARK_SPACING_PX))
  return Array.from({ length: count }, (_, i) => {
    const k = (i + random()) / count
    const at = {
      x: from.x + dx * k + BODY_OFFSET.x + (random() - 0.5) * 7,
      y: from.y + dy * k + BODY_OFFSET.y + (random() - 0.5) * 7,
    }
    return spark(at, 8 + random() * 26, random() * Math.PI * 2, (hueBase + random()) % 1, random)
  })
}

/** A ring of sparks thrown out from a click. */
export function burstSparks(at: Point, count: number, hueBase: number, random: () => number): Spark[] {
  return Array.from({ length: count }, (_, i) => {
    const angle = (i / count) * Math.PI * 2 + random() * 0.4
    return spark(at, 50 + random() * 90, angle, (hueBase + i / count) % 1, random)
  })
}

/** The sparks `dt` seconds later, the dead ones gone. */
export function stepSparks(sparks: readonly Spark[], dt: number): Spark[] {
  const drag = Math.exp(-DRAG_PER_S * dt)
  return sparks
    .map((s) => ({
      ...s,
      x: s.x + s.vx * dt,
      y: s.y + s.vy * dt,
      vx: s.vx * drag,
      vy: s.vy * drag + GRAVITY_PX_S2 * dt,
      age: s.age + dt,
      spin: s.spin + dt * 2,
    }))
    .filter((s) => s.age < s.life)
}

/** Opacity at `time` seconds: a quick pop in, a twinkle, a fade out. */
export function sparkAlpha(s: Spark, time: number): number {
  const u = s.age / s.life
  const envelope = Math.min(1, u * 8) * (1 - u) ** 0.8
  return envelope * (0.82 + 0.18 * Math.sin(time * 22 + s.seed))
}

/** Body point for idle glitter: somewhere on the arrow, CSS px from the tip. */
const ARROW_SPAN: Point = { x: 15, y: 24 }
const IDLE_SPARKS_PER_S = 18

/** The slow trickle a resting cursor sheds over `dt` seconds (none on most frames). */
export function idleSparks(tip: Point, scale: number, dt: number, hueBase: number, random: () => number): Spark[] {
  const count = Math.floor(IDLE_SPARKS_PER_S * dt + random())
  return Array.from({ length: count }, () => {
    const at = { x: tip.x + random() * ARROW_SPAN.x * scale, y: tip.y + random() * ARROW_SPAN.y * scale }
    return spark(at, 4 + random() * 14, random() * Math.PI * 2, (hueBase + random()) % 1, random)
  })
}
