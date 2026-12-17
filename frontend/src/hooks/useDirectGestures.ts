import { useEffect, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent, RefObject } from 'react'
import { type Sample, addSample, releaseVelocity, startFling, threeFingerShortcut } from '@/lib/motion'
import { type ZoomAnchor, pointOnCanvas } from '@/lib/zoom'

/**
 * Direct control: the finger on the live view is the Mac's mouse.
 *
 * tap = click (quick repeat taps = double / triple click at the first tap's point),
 * hold = the button stays down (a long press); moving while held drags,
 * one-finger swipe = scroll (content follows the finger),
 * two-finger tap = right click, pinch = zoom, two-finger move = pan the zoomed view,
 * a flicked swipe keeps scrolling and slows down, three-finger swipe = Mission Control / App Exposé /
 * the next Space (see threeFingerShortcut).
 */

const LONG_PRESS_MS = 380
const TAP_SLOP_PX = 9
const MULTI_TAP_MS = 360
const MULTI_TAP_PX = 28
const TWO_FINGER_TAP_MS = 320
const TWO_FINGER_SLOP_PX = 12

export type PointerPhase = 'press' | 'drag' | 'release' | 'move'
export type MouseButton = 'left' | 'right'
export type FingerMark = { xNorm: number; yNorm: number; kind: 'tap' | 'hold' | 'menu'; id: number }

type Gesture = {
  kind: 'pending' | 'hold' | 'swipe' | 'two' | 'three'
  startX: number
  startY: number
  lastX: number
  lastY: number
  startT: number
  timer: number | null
  moved: boolean
  samples: Sample[]
  // u, v: the canvas point under the fingers when the pinch began; it stays under them.
  pinch: { dist: number; scale: number; cx: number; cy: number; u: number; v: number } | null
}

type NormPoint = { x: number; y: number; w: number; h: number }

type Options = {
  canvasRef: RefObject<HTMLCanvasElement | null>
  zoomScale: number
  zoomAt: (scale: number, anchor: ZoomAnchor) => void
  sendPointer: (phase: PointerPhase, xNorm: number, yNorm: number, button: MouseButton, clickState: number) => void
  sendScroll: (xNorm: number, yNorm: number, dxNorm: number, dyNorm: number) => void
  sendKeys: (keys: string[]) => void
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

export function useDirectGestures(options: Options) {
  const opts = useRef(options)
  useEffect(() => {
    opts.current = options
  })

  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const gesture = useRef<Gesture | null>(null)
  const lastTap = useRef({ t: 0, x: 0, y: 0, state: 0, xNorm: 0, yNorm: 0 })
  const frame = useRef({ raf: 0, drag: null as { x: number; y: number } | null, sx: 0, sy: 0, sdx: 0, sdy: 0 })
  const [mark, setMark] = useState<FingerMark | null>(null)
  const stopFling = useRef<(() => void) | null>(null)

  useEffect(() => {
    if (!mark || mark.kind === 'hold') return
    const id = window.setTimeout(() => setMark((m) => (m && m.id === mark.id ? null : m)), 380)
    return () => window.clearTimeout(id)
  }, [mark])

  useEffect(
    () => () => {
      const g = gesture.current
      if (g?.timer) window.clearTimeout(g.timer)
      if (frame.current.raf) cancelAnimationFrame(frame.current.raf)
      stopFling.current?.()
    },
    [],
  )

  const norm = (clientX: number, clientY: number): NormPoint | null => {
    const canvas = opts.current.canvasRef.current
    if (!canvas) return null
    const r = canvas.getBoundingClientRect()
    if (!r.width || !r.height) return null
    return { x: clamp((clientX - r.left) / r.width, 0, 1), y: clamp((clientY - r.top) / r.height, 0, 1), w: r.width, h: r.height }
  }

  const flush = () => {
    const f = frame.current
    f.raf = 0
    if (f.drag) {
      opts.current.sendPointer('drag', f.drag.x, f.drag.y, 'left', 1)
      f.drag = null
    }
    if (f.sdx !== 0 || f.sdy !== 0) {
      opts.current.sendScroll(f.sx, f.sy, clamp(f.sdx, -1, 1), clamp(f.sdy, -1, 1))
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

  const clearTimer = (g: Gesture) => {
    if (g.timer) window.clearTimeout(g.timer)
    g.timer = null
  }

  const beginHold = () => {
    const g = gesture.current
    if (!g || g.kind !== 'pending') return
    const p = norm(g.startX, g.startY)
    if (!p) return
    g.kind = 'hold'
    g.timer = null
    opts.current.sendPointer('press', p.x, p.y, 'left', 1)
    setMark({ xNorm: p.x, yNorm: p.y, kind: 'hold', id: performance.now() })
  }

  const endHold = (g: Gesture, clientX: number, clientY: number) => {
    flushNow()
    const p = norm(clientX, clientY) ?? norm(g.lastX, g.lastY)
    if (p) opts.current.sendPointer('release', p.x, p.y, 'left', 1)
    setMark(null)
  }

  const tap = (clientX: number, clientY: number) => {
    const p = norm(clientX, clientY)
    if (!p) return
    const now = performance.now()
    const lt = lastTap.current
    const repeat = now - lt.t < MULTI_TAP_MS && Math.hypot(clientX - lt.x, clientY - lt.y) < MULTI_TAP_PX
    // A double click must land where the first click did, whatever the finger's jitter.
    const at = repeat ? { x: lt.xNorm, y: lt.yNorm } : { x: p.x, y: p.y }
    const state = repeat ? Math.min(3, lt.state + 1) : 1
    lastTap.current = { t: now, x: clientX, y: clientY, state, xNorm: at.x, yNorm: at.y }
    opts.current.sendPointer('press', at.x, at.y, 'left', state)
    opts.current.sendPointer('release', at.x, at.y, 'left', state)
    setMark({ xNorm: at.x, yNorm: at.y, kind: 'tap', id: now })
  }

  const rightClick = (clientX: number, clientY: number) => {
    const p = norm(clientX, clientY)
    if (!p) return
    opts.current.sendPointer('press', p.x, p.y, 'right', 1)
    opts.current.sendPointer('release', p.x, p.y, 'right', 1)
    setMark({ xNorm: p.x, yNorm: p.y, kind: 'menu', id: performance.now() })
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
    // A new touch stops a running fling, as on any touch screen.
    stopFling.current?.()
    stopFling.current = null
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const count = pointers.current.size
    if (count === 1) {
      gesture.current = {
        kind: 'pending',
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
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
      clearTimer(g)
      const c = centroid()
      g.kind = 'three'
      g.startX = c.x
      g.startY = c.y
      g.lastX = c.x
      g.lastY = c.y
      return
    }
    if (count === 2 && g && g.kind !== 'hold') {
      clearTimer(g)
      if (g.kind === 'swipe') flushNow()
      const t = twoFingers()
      g.kind = 'two'
      g.moved = false
      g.lastX = t.cx
      g.lastY = t.cy
      const canvas = opts.current.canvasRef.current
      const at = canvas ? pointOnCanvas(canvas, t.cx, t.cy) : null
      g.pinch = at ? { dist: t.dist, scale: opts.current.zoomScale, cx: t.cx, cy: t.cy, u: at.u, v: at.v } : null
    }
  }

  const onPointerMove = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.has(e.pointerId)) return
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const g = gesture.current
    if (!g) return

    if (g.kind === 'three') {
      if (pointers.current.size === 3) {
        const c = centroid()
        g.lastX = c.x
        g.lastY = c.y
      }
      return
    }
    if (g.kind === 'two') {
      if (pointers.current.size !== 2 || !g.pinch) return
      const t = twoFingers()
      if (Math.abs(t.dist - g.pinch.dist) > TWO_FINGER_SLOP_PX || Math.hypot(t.cx - g.pinch.cx, t.cy - g.pinch.cy) > TWO_FINGER_SLOP_PX) {
        g.moved = true
      }
      // Zoom and pan in one: the point that was under the fingers stays under them.
      const ratio = g.pinch.dist > 10 ? t.dist / g.pinch.dist : 1
      opts.current.zoomAt(g.pinch.scale * ratio, { u: g.pinch.u, v: g.pinch.v, clientX: t.cx, clientY: t.cy })
      g.lastX = t.cx
      g.lastY = t.cy
      return
    }

    if (pointers.current.size !== 1) return
    if (g.kind === 'pending' && Math.hypot(e.clientX - g.startX, e.clientY - g.startY) > TAP_SLOP_PX) {
      clearTimer(g)
      g.kind = 'swipe'
    }
    if (g.kind === 'swipe') {
      const p = norm(e.clientX, e.clientY)
      if (p) {
        const f = frame.current
        f.sx = p.x
        f.sy = p.y
        f.sdx += (e.clientX - g.lastX) / p.w
        f.sdy += (e.clientY - g.lastY) / p.h
        g.samples = addSample(g.samples, { t: performance.now(), dx: e.clientX - g.lastX, dy: e.clientY - g.lastY })
        schedule()
      }
    } else if (g.kind === 'hold') {
      const p = norm(e.clientX, e.clientY)
      if (p) {
        frame.current.drag = { x: p.x, y: p.y }
        schedule()
        setMark((m) => (m ? { ...m, xNorm: p.x, yNorm: p.y } : m))
      }
    }
    g.lastX = e.clientX
    g.lastY = e.clientY
  }

  const onPointerUp = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.delete(e.pointerId)) return
    const g = gesture.current
    if (!g || pointers.current.size > 0) return
    gesture.current = null
    clearTimer(g)
    if (g.kind === 'three') {
      const keys = threeFingerShortcut(g.lastX - g.startX, g.lastY - g.startY)
      if (keys) opts.current.sendKeys(keys)
    } else if (g.kind === 'two') {
      if (!g.moved && g.pinch && performance.now() - g.startT < TWO_FINGER_TAP_MS) rightClick(g.pinch.cx, g.pinch.cy)
    } else if (g.kind === 'pending') {
      tap(e.clientX, e.clientY)
    } else if (g.kind === 'hold') {
      endHold(g, e.clientX, e.clientY)
    } else {
      flushNow()
      if (g.kind === 'swipe') fling(g, e.clientX, e.clientY)
    }
  }

  // A flicked swipe keeps scrolling where it ended, slowing down.
  const fling = (g: Gesture, clientX: number, clientY: number) => {
    const v = releaseVelocity(g.samples, performance.now())
    const p = norm(clientX, clientY)
    if (!v || !p) return
    stopFling.current = startFling(v, (dx, dy) => {
      const f = frame.current
      f.sx = p.x
      f.sy = p.y
      f.sdx += dx / p.w
      f.sdy += dy / p.h
      schedule()
    })
  }

  // The OS took the touch away (a system gesture, a call): never leave the Mac's button held.
  const onPointerCancel = (e: ReactPointerEvent<HTMLElement>) => {
    if (!pointers.current.delete(e.pointerId)) return
    const g = gesture.current
    if (!g || pointers.current.size > 0) return
    gesture.current = null
    clearTimer(g)
    if (g.kind === 'hold') endHold(g, g.lastX, g.lastY)
    else if (g.kind === 'swipe') flushNow()
  }

  return { mark, onPointerDown, onPointerMove, onPointerUp, onPointerCancel }
}
