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

/**
 * The zoom at which the canvas (`scale × viewportWidth` wide, `frameW × frameH` in pixels) is `height` tall:
 * the portrait view's "fit to height". Rounded down, so the canvas never ends a pixel too tall to fit.
 */
export function fitHeightZoom(height: number, viewportWidth: number, frameW: number, frameH: number): number {
  const exact = (height * frameW) / frameH / viewportWidth
  return clampZoom(Math.floor(exact * 100) / 100)
}

/** A box in client pixels (a DOMRect's fields). */
export interface Box {
  left: number
  top: number
  width: number
  height: number
}

/**
 * How far to scroll `view` so the canvas point (u, v) is back in the middle, once it has left the view's inner
 * band (`band` of each side kept clear, 0..0.5); zero on an axis where it is still inside the band.
 */
export function followDelta(view: Box, canvas: Box, u: number, v: number, band: number): { dx: number; dy: number } {
  const px = canvas.left + u * canvas.width
  const py = canvas.top + v * canvas.height
  const insideX = px >= view.left + band * view.width && px <= view.left + (1 - band) * view.width
  const insideY = py >= view.top + band * view.height && py <= view.top + (1 - band) * view.height
  return {
    dx: insideX ? 0 : px - (view.left + view.width / 2),
    dy: insideY ? 0 : py - (view.top + view.height / 2),
  }
}
