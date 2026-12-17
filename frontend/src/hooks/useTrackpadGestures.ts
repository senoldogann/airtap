import { useEffect, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent, RefObject } from 'react'
import { type Sample, addSample, releaseVelocity, startFling, threeFingerShortcut } from '@/lib/motion'
import { type ZoomAnchor, pointOnCanvas } from '@/lib/zoom'
import type { MouseButton, PointerPhase } from './useDirectGestures'

/**
 * Trackpad mode: the phone is a laptop trackpad for the Mac's pointer, for precise targets and for
 * reaching the screen edges (hover the bottom edge for a hidden Dock).
 *
 * one finger moves the pointer (faster swipes move it further), tap = click where the pointer is
 * (quick repeat taps = double / triple click), hold then move = drag, two-finger tap = right click,
 * two-finger move = scroll (a flick keeps scrolling), pinch = zoom, three-finger swipe = Mission Control /
 * App Exposé / the next Space. The pointer is drawn on the phone at once; the Mac follows.
 */

const LONG_PRESS_MS = 380
const TAP_SLOP_PX = 7
const MULTI_TAP_MS = 360
const TWO_FINGER_TAP_MS = 320
const PINCH_START_PX = 24

export type PointerSpot = { x: number; y: number }

type Gesture = {
  kind: 'pending' | 'move' | 'hold' | 'two' | 'pinch' | 'three'
  lastX: number
  lastY: number
  startX: number
  startY: number
  startT: number
  timer: number | null
  moved: boolean
  samples: Sample[]
  pinch: { dist: number; scale: number; cx: number; cy: number; u: number; v: number } | null
}

type Options = {
  canvasRef: RefObject<HTMLCanvasElement | null>
  zoomScale: number
  zoomAt: (scale: number, anchor: ZoomAnchor) => void
  start: PointerSpot
  sendPointer: (phase: PointerPhase, xNorm: number, yNorm: number, button: MouseButton, clickState: number) => void
  sendScroll: (xNorm: number, yNorm: number, dxNorm: number, dyNorm: number) => void
  sendKeys: (keys: string[]) => void
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** Pointer travel for a finger move: 1:1 when slow (precise), up to 2.4x when fast. */
export function pointerGain(pxPerEvent: number): number {
  return clamp(1 + (pxPerEvent - 4) / 10, 1, 2.4)
}

export function useTrackpadGestures(options: Options) {
  const opts = useRef(options)
  useEffect(() => {
    opts.current = options
  })

  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const gesture = useRef<Gesture | null>(null)
  const cursor = useRef<PointerSpot>(options.start)
  const [spot, setSpot] = useState<PointerSpot>(options.start)
  const [holding, setHolding] = useState(false)
  const lastTap = useRef({ t: 0, state: 0 })
  const frame = useRef({ raf: 0, phase: null as PointerPhase | null, sdx: 0, sdy: 0 })
  const stopFling = useRef<(() => void) | null>(null)

  // The Mac reported where its pointer really is (on entering trackpad mode): start from there.
  useEffect(() => {
    cursor.current = options.start
    setSpot(options.start)
  }, [options.start])

  useEffect(
    () => () => {
      if (gesture.current?.timer) window.clearTimeout(gesture.current.timer)
      if (frame.current.raf) cancelAnimationFrame(frame.current.raf)
      stopFling.current?.()
    },
    [],
  )

  const rect = () => {
    const r = opts.current.canvasRef.current?.getBoundingClientRect()
    return r && r.width && r.height ? r : null
  }

  const flush = () => {
    const f = frame.current
    f.raf = 0
    const c = cursor.current
    if (f.phase) {
      opts.current.sendPointer(f.phase, c.x, c.y, 'left', 1)
      f.phase = null
    }
    if (f.sdx !== 0 || f.sdy !== 0) {
      opts.current.sendScroll(c.x, c.y, clamp(f.sdx, -1, 1), clamp(f.sdy, -1, 1))
      f.sdx = 0
      f.sdy = 0
    }
  }
  const schedule = () => {
    if (!frame.current.raf) frame.current.raf = requestAnimationFrame(flush)
  }
  const flushNow = () => {
    if (frame.current.raf) cancelAnimationFrame(frame.current.raf)
    flush()
  }

  const moveCursor = (dxPx: number, dyPx: number, phase: PointerPhase) => {
    const r = rect()
    if (!r) return
    const gain = pointerGain(Math.hypot(dxPx, dyPx))
    const next = { x: clamp(cursor.current.x + (dxPx * gain) / r.width, 0, 1), y: clamp(cursor.current.y + (dyPx * gain) / r.height, 0, 1) }
    cursor.current = next
    setSpot(next)
    frame.current.phase = phase
    schedule()
  }

  const beginHold = () => {
    const g = gesture.current
    if (!g || g.kind !== 'pending') return
    g.kind = 'hold'
    g.timer = null
    flushNow()
    const c = cursor.current
    opts.current.sendPointer('press', c.x, c.y, 'left', 1)
    setHolding(true)
  }

  const endHold = () => {
    flushNow()
    const c = cursor.current
    opts.current.sendPointer('release', c.x, c.y, 'left', 1)
    setHolding(false)
  }

  const click = (button: MouseButton) => {
    flushNow()
    const c = cursor.current
    const now = performance.now()
    const repeat = button === 'left' && now - lastTap.current.t < MULTI_TAP_MS
    const state = repeat ? Math.min(3, lastTap.current.state + 1) : 1
    lastTap.current = { t: now, state }
    opts.current.sendPointer('press', c.x, c.y, button, state)
    opts.current.sendPointer('release', c.x, c.y, button, state)
  }

  const centroid = () => {
    const pts = Array.from(pointers.current.values())
    return { x: pts.reduce((a, p) => a + p.x, 0) / pts.length, y: pts.reduce((a, p) => a + p.y, 0) / pts.length }
  }

  const twoFingers = () => {
    const [a, b] = Array.from(pointers.current.values())
    return { dist: Math.hypot(b.x - a.x, b.y - a.y), cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2 }
  }

  const onPointerDown = (e: ReactPointerEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest('[data-touch-controls]')) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    stopFling.current?.()
    stopFling.current = null
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const count = pointers.current.size
    if (count === 1) {
      gesture.current = {
        kind: 'pending',
        lastX: e.clientX,
        lastY: e.clientY,
        startX: e.clientX,
        startY: e.clientY,
        startT: performance.now(),
        timer: window.setTimeout(beginHold, LONG_PRESS_MS),
        moved: false,
        samples: [],
        pinch: null,
      }
      return
    }
    const g = gesture.current
    if (count === 3 && g && g.kind !== 'hold') {
      if (g.timer) window.clearTimeout(g.timer)
      g.timer = null
      flushNow()
      const c = centroid()
      g.kind = 'three'
      g.startX = c.x
      g.startY = c.y
      g.lastX = c.x
      g.lastY = c.y
      return
    }
    if (count === 2 && g && g.kind !== 'hold') {
      if (g.timer) window.clearTimeout(g.timer)
      g.timer = null
      flushNow()
      const t = twoFingers()
      g.kind = 'two'
      g.moved = false
      g.lastX = t.cx
      g.lastY = t.cy
      const canvas = opts.current.canvasRef.current
      const at = canvas ? pointOnCanvas(canvas, t.cx, t.cy) : null
      g.pinch = { dist: t.dist, scale: opts.current.zoomScale, cx: t.cx, cy: t.cy, u: at?.u ?? 0.5, v: at?.v ?? 0.5 }
    }
  }

  const onPointerMove = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.has(e.pointerId)) return
    const prev = pointers.current.get(e.pointerId)
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const g = gesture.current
    if (!g || !prev) return

    if (g.kind === 'three') {
      if (pointers.current.size === 3) {
        const c = centroid()
        g.lastX = c.x
        g.lastY = c.y
      }
      return
    }
    if ((g.kind === 'two' || g.kind === 'pinch') && g.pinch && pointers.current.size === 2) {
      const t = twoFingers()
      if (g.kind === 'two' && Math.abs(t.dist - g.pinch.dist) > PINCH_START_PX) g.kind = 'pinch'
      if (g.kind === 'pinch') {
        opts.current.zoomAt(g.pinch.scale * (t.dist / g.pinch.dist), { u: g.pinch.u, v: g.pinch.v, clientX: t.cx, clientY: t.cy })
        g.moved = true
      } else {
        const r = rect()
        const dy = t.cy - g.lastY
        const dx = t.cx - g.lastX
        if (r && Math.hypot(t.cx - g.pinch.cx, t.cy - g.pinch.cy) > TAP_SLOP_PX) {
          g.moved = true
          frame.current.sdx += dx / r.width
          frame.current.sdy += dy / r.height
          g.samples = addSample(g.samples, { t: performance.now(), dx, dy })
          schedule()
        }
      }
      g.lastX = t.cx
      g.lastY = t.cy
      return
    }
    if (pointers.current.size !== 1) return

    if (g.kind === 'pending' && Math.hypot(e.clientX - g.startX, e.clientY - g.startY) > TAP_SLOP_PX) {
      if (g.timer) window.clearTimeout(g.timer)
      g.timer = null
      g.kind = 'move'
    }
    if (g.kind === 'move') moveCursor(e.clientX - prev.x, e.clientY - prev.y, 'move')
    else if (g.kind === 'hold') moveCursor(e.clientX - prev.x, e.clientY - prev.y, 'drag')
  }

  const onPointerUp = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.delete(e.pointerId)) return
    const g = gesture.current
    if (!g || pointers.current.size > 0) return
    gesture.current = null
    if (g.timer) window.clearTimeout(g.timer)
    if (g.kind === 'three') {
      const keys = threeFingerShortcut(g.lastX - g.startX, g.lastY - g.startY)
      if (keys) opts.current.sendKeys(keys)
    } else if (g.kind === 'two') {
      if (!g.moved && performance.now() - g.startT < TWO_FINGER_TAP_MS) {
        click('right')
      } else {
        flushNow()
        fling(g)
      }
    } else if (g.kind === 'pending') {
      click('left')
    } else if (g.kind === 'hold') {
      endHold()
    } else {
      flushNow()
    }
  }

  // A flicked two-finger scroll keeps going under the pointer, slowing down.
  const fling = (g: Gesture) => {
    const v = releaseVelocity(g.samples, performance.now())
    const r = rect()
    if (!v || !r) return
    stopFling.current = startFling(v, (dx, dy) => {
      frame.current.sdx += dx / r.width
      frame.current.sdy += dy / r.height
      schedule()
    })
  }

  // The OS took the touch away: never leave the Mac's button held.
  const onPointerCancel = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.delete(e.pointerId)) return
    const g = gesture.current
    if (!g || pointers.current.size > 0) return
    gesture.current = null
    if (g.timer) window.clearTimeout(g.timer)
    if (g.kind === 'hold') endHold()
    else flushNow()
  }

  return { spot, holding, onPointerDown, onPointerMove, onPointerUp, onPointerCancel }
}
