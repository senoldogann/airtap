// Zoom of the live view: the canvas is `scale × 100vw` wide inside a scrolling stage.

/** 10 × the phone's width: on a 393 pt iPhone about 2.3 CSS px per Mac pixel at 1710 px, enough for any text. */
export const MAX_ZOOM = 10
export const MIN_ZOOM = 1

/** A point of the Mac's screen (u, v in 0..1 of the canvas) that must sit under a client point. */
export interface ZoomAnchor {
  u: number
  v: number
  clientX: number
  clientY: number
}

export function clampZoom(scale: number): number {
  return Number(Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, scale)).toFixed(2))
}

/** Where a client point falls on the canvas, as a share of its size (not clamped: fingers may be outside). */
export function pointOnCanvas(canvas: HTMLCanvasElement, clientX: number, clientY: number): { u: number; v: number } | null {
  const r = canvas.getBoundingClientRect()
  if (!r.width || !r.height) return null
  return { u: (clientX - r.left) / r.width, v: (clientY - r.top) / r.height }
}

/** Scroll `stage` so that the anchor's canvas point lies under its client point (as far as scrolling allows). */
export function scrollToAnchor(stage: HTMLElement, canvas: HTMLCanvasElement, a: ZoomAnchor): void {
  const c = canvas.getBoundingClientRect()
  stage.scrollLeft += c.left + a.u * c.width - a.clientX
  stage.scrollTop += c.top + a.v * c.height - a.clientY
}
