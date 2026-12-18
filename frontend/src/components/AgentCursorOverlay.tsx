/** The agent's display-only action cue, sharing one clipped canvas with the local trackpad pointer.
 * Settled pointers sleep until an event, layout change, or hide time.
 * It remains beside the stream so it never intercepts input or appears in the glass snapshot. */

import { useEffect, useRef, useState } from 'react'
import { type AgentCursorEvent, type CursorMotion, cursorSample, nextMotion, type Point } from '../lib/cursorMotion'
import { MAX_TRAIL_POINTS, PointerTrail, writeTrackpadTrail, type TrackpadPointerSource } from '../lib/trackpadFeedback'

/** The iOS app's timings: hide 7 s after the agent's last move, 1.2 s after its run ends. */
const IDLE_HIDE_MS = 7000
const RUN_END_HIDE_MS = 1200
const FADE_MS = 260
/** Backing-store budget: a zoomed view can be several screens wide. */
const MAX_BACKING_PIXELS = 4_000_000

const CURSOR_VS = `#version 300 es
in vec2 a_uv;
uniform vec2 u_res;
uniform vec2 u_tip;
out vec2 v_local;
void main() {
  v_local = mix(vec2(-29.0), vec2(29.0), a_uv);
  vec2 clip = (u_tip + v_local) / u_res * 2.0 - 1.0;
  gl_Position = vec4(clip.x, -clip.y, 0.0, 1.0);
}`

const CURSOR_FS = `#version 300 es
precision highp float;
in vec2 v_local;
uniform float u_alpha;
uniform float u_pulse;
uniform float u_own;
uniform float u_pressed;
out vec4 o;
const vec2 V[5] = vec2[5](vec2(0, 0), vec2(5, 25), vec2(11, 17), vec2(23, 12), vec2(0, 0));
float arrowDistance(vec2 p) {
  float d = dot(p - V[0], p - V[0]);
  float sign = 1.0;
  for (int i = 1; i < 5; i++) {
    vec2 e = V[i] - V[i - 1];
    vec2 w = p - V[i - 1];
    vec2 nearest = w - e * clamp(dot(w, e) / dot(e, e), 0.0, 1.0);
    d = min(d, dot(nearest, nearest));
    if (p.y >= min(V[i].y, V[i - 1].y) && p.y < max(V[i].y, V[i - 1].y) &&
        p.x < V[i - 1].x + e.x * (p.y - V[i - 1].y) / e.y) sign = -sign;
  }
  return sign * sqrt(d);
}
vec4 tint(vec3 rgb, float alpha) { return vec4(rgb * alpha, alpha); }
vec4 over(vec4 top, vec4 below) { return top + below * (1.0 - top.a); }
void main() {
  vec3 orange = vec3(1.0, 0.439, 0.149);
  vec4 pixel = vec4(0.0);
  if (u_pulse >= 0.0) {
    float distance = abs(length(v_local) - mix(6.0, 26.0, u_pulse));
    pixel = tint(orange, (1.0 - smoothstep(0.5, 1.5, distance)) * (1.0 - u_pulse) * 0.85);
  }
  float d = arrowDistance(v_local);
  float aa = max(fwidth(d), 0.5);
  pixel = over(tint(vec3(0.08), 1.0 - smoothstep(2.0 - aa, 2.0 + aa, d)), pixel);
  if (u_own > 0.5) {
    // Pale center, fine darker outline for contrast, and a short translucent orange falloff.
    float edge = 1.0 - smoothstep(0.7, 3.3, max(d, 0.0));
    pixel = over(tint(vec3(1.0, 0.47, 0.16), edge * 0.62), pixel);
    vec3 fill = mix(vec3(1.0, 0.91, 0.78), vec3(1.0, 0.63, 0.34), clamp(v_local.y / 25.0, 0.0, 1.0));
    fill = mix(fill, vec3(1.0, 0.53, 0.23), u_pressed * .35);
    pixel = over(tint(fill, 1.0 - smoothstep(-0.2 - aa, -0.2 + aa, d)), pixel);
  } else {
    pixel = over(tint(vec3(1.0), 1.0 - smoothstep(0.8 - aa, 0.8 + aa, d)), pixel);
    pixel = over(tint(orange, 1.0 - smoothstep(-0.4 - aa, -0.4 + aa, d)), pixel);
  }
  o = pixel * u_alpha;
}`

const TRAIL_VS = `#version 300 es
layout(location = 0) in vec4 a_sample;
uniform vec2 u_res;
out vec2 v_tint;
void main() {
  vec2 clip = a_sample.xy / u_res * 2.0 - 1.0;
  gl_Position = vec4(clip.x, -clip.y, 0.0, 1.0);
  v_tint = a_sample.zw;
}`

const TRAIL_FS = `#version 300 es
precision highp float;
in vec2 v_tint;
out vec4 o;
void main() {
  float alpha = v_tint.x * (1.0 - smoothstep(0.14, 1.0, abs(v_tint.y)));
  o = vec4(vec3(1.0, 0.66, 0.36) * alpha, alpha);
}`

interface CursorFrame {
  tip: Point
  alpha: number
  pulse: number | null
  own: boolean
  pressed: boolean
}

interface Box {
  x: number
  y: number
  w: number
  h: number
}

interface Renderer {
  draw(cursors: CursorFrame[], clip: Box, trail: Float32Array, vertices: number): void
  dispose(): void
}

function compile(gl: WebGL2RenderingContext, type: number, source: string): WebGLShader {
  const shader = gl.createShader(type)
  if (!shader) throw new Error('WebGL2 could not create a shader for the agent cursor')
  gl.shaderSource(shader, source)
  gl.compileShader(shader)
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    throw new Error(`The agent cursor shader did not compile: ${gl.getShaderInfoLog(shader) ?? ''}`)
  }
  return shader
}

function link(gl: WebGL2RenderingContext, vs: string, fs: string): WebGLProgram {
  const program = gl.createProgram()
  const vertex = compile(gl, gl.VERTEX_SHADER, vs)
  const fragment = compile(gl, gl.FRAGMENT_SHADER, fs)
  gl.attachShader(program, vertex)
  gl.attachShader(program, fragment)
  gl.deleteShader(vertex)
  gl.deleteShader(fragment)
  gl.linkProgram(program)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    throw new Error(`The agent cursor shader did not link: ${gl.getProgramInfoLog(program) ?? ''}`)
  }
  return program
}

function uniform(gl: WebGL2RenderingContext, program: WebGLProgram, name: string): WebGLUniformLocation {
  const location = gl.getUniformLocation(program, name)
  if (!location) throw new Error(`The agent cursor shader has no uniform ${name}`)
  return location
}

/** The arrow and optional trail share a clipped overlay, separate from the live view. */
function createRenderer(canvas: HTMLCanvasElement): Renderer {
  const gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false })
  if (!gl) throw new Error('WebGL2 is not available')
  const program = link(gl, CURSOR_VS, CURSOR_FS)
  const u = {
    res: uniform(gl, program, 'u_res'),
    tip: uniform(gl, program, 'u_tip'),
    alpha: uniform(gl, program, 'u_alpha'),
    pulse: uniform(gl, program, 'u_pulse'),
    own: uniform(gl, program, 'u_own'),
    pressed: uniform(gl, program, 'u_pressed'),
  }
  const vao = gl.createVertexArray()
  const quad = gl.createBuffer()
  gl.bindVertexArray(vao)
  gl.bindBuffer(gl.ARRAY_BUFFER, quad)
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW)
  const uv = gl.getAttribLocation(program, 'a_uv')
  gl.enableVertexAttribArray(uv)
  gl.vertexAttribPointer(uv, 2, gl.FLOAT, false, 0, 0)
  const trailProgram = link(gl, TRAIL_VS, TRAIL_FS)
  const trailRes = uniform(gl, trailProgram, 'u_res')
  const trailVao = gl.createVertexArray()
  const trailBuffer = gl.createBuffer()
  gl.bindVertexArray(trailVao)
  gl.bindBuffer(gl.ARRAY_BUFFER, trailBuffer)
  gl.bufferData(gl.ARRAY_BUFFER, MAX_TRAIL_POINTS * 2 * 4 * Float32Array.BYTES_PER_ELEMENT, gl.DYNAMIC_DRAW)
  gl.enableVertexAttribArray(0)
  gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0)
  gl.useProgram(program)
  gl.enable(gl.BLEND)
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)

  return {
    draw(cursors, clip, trail, vertices) {
      const cssW = canvas.clientWidth
      const cssH = canvas.clientHeight
      if (cssW <= 0 || cssH <= 0) return
      const dpr = Math.min(window.devicePixelRatio || 1, 3, Math.sqrt(MAX_BACKING_PIXELS / (cssW * cssH)))
      const w = Math.max(1, Math.round(cssW * dpr))
      const h = Math.max(1, Math.round(cssH * dpr))
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w
        canvas.height = h
      }
      gl.viewport(0, 0, w, h)
      gl.disable(gl.SCISSOR_TEST)
      gl.clearColor(0, 0, 0, 0)
      gl.clear(gl.COLOR_BUFFER_BIT)
      const sx = w / cssW
      const sy = h / cssH
      gl.enable(gl.SCISSOR_TEST)
      gl.scissor(
        Math.round(clip.x * sx),
        Math.round(h - (clip.y + clip.h) * sy),
        Math.max(0, Math.round(clip.w * sx)),
        Math.max(0, Math.round(clip.h * sy)),
      )
      if (vertices >= 4) {
        gl.useProgram(trailProgram)
        gl.bindVertexArray(trailVao)
        gl.bindBuffer(gl.ARRAY_BUFFER, trailBuffer)
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, trail, 0, vertices * 4)
        gl.uniform2f(trailRes, cssW, cssH)
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, vertices)
      }
      gl.useProgram(program)
      gl.bindVertexArray(vao)
      gl.uniform2f(u.res, cssW, cssH)
      for (const cursor of cursors) {
        if (cursor.alpha <= 0) continue
        gl.uniform2f(u.tip, cursor.tip.x, cursor.tip.y)
        gl.uniform1f(u.alpha, cursor.alpha)
        gl.uniform1f(u.pulse, cursor.pulse ?? -1)
        gl.uniform1f(u.own, Number(cursor.own))
        gl.uniform1f(u.pressed, Number(cursor.pressed))
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
      }
    },
    dispose() {
      gl.deleteProgram(trailProgram)
      gl.deleteBuffer(trailBuffer)
      gl.deleteVertexArray(trailVao)
      gl.deleteProgram(program)
      gl.deleteBuffer(quad)
      gl.deleteVertexArray(vao)
      gl.getExtension('WEBGL_lose_context')?.loseContext()
    },
  }
}

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v))
}

/** `inner` in the coordinates of `outer`'s top-left corner. */
function boxIn(inner: DOMRect, outer: DOMRect): Box {
  return { x: inner.left - outer.left, y: inner.top - outer.top, w: inner.width, h: inner.height }
}

function intersect(a: Box, b: Box): Box {
  const x = Math.max(a.x, b.x)
  const y = Math.max(a.y, b.y)
  return { x, y, w: Math.max(0, Math.min(a.x + a.w, b.x + b.w) - x), h: Math.max(0, Math.min(a.y + a.h, b.y + b.h) - y) }
}

interface AgentCursorOverlayProps {
  event: AgentCursorEvent | null
  runActive: boolean
  /** The Mac's screen size from `hello`, for events that carry none. */
  screenW: number
  screenH: number
  /** The live view's canvas and the stage that scrolls it when zoomed. */
  streamRef: { current: HTMLCanvasElement | null }
  stageRef: { current: HTMLElement | null }
  pointer: TrackpadPointerSource | null
}

export function AgentCursorOverlay({ event, runActive, screenW, screenH, streamRef, stageRef, pointer }: AgentCursorOverlayProps) {
  const [live, setLive] = useState(false)
  const [failed, setFailed] = useState(false)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const motionRef = useRef<CursorMotion | null>(null)
  const hideAtRef = useRef(0)
  const screenRef = useRef({ w: screenW, h: screenH })
  screenRef.current = { w: screenW, h: screenH }
  const pointerRef = useRef(pointer)
  const trailRef = useRef(new PointerTrail())
  /** Starts the animation frame again if it sleeps; set while the canvas is live. */
  const wakeRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    if (!event) return
    const now = performance.now()
    const next = nextMotion(motionRef.current, event, screenRef.current.w, screenRef.current.h, now)
    if (!next) return
    motionRef.current = next
    hideAtRef.current = now + IDLE_HIDE_MS
    setLive(true)
    wakeRef.current?.()
  }, [event])

  useEffect(() => {
    if (!runActive && motionRef.current) {
      hideAtRef.current = Math.min(hideAtRef.current, performance.now() + RUN_END_HIDE_MS)
      wakeRef.current?.()
    }
  }, [runActive])

  useEffect(() => {
    pointerRef.current = pointer
    trailRef.current.clear()
    if (pointer) setLive(true)
    wakeRef.current?.()
    return pointer?.subscribe(() => wakeRef.current?.())
  }, [pointer])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!live || failed || !canvas) return
    let renderer: Renderer
    try {
      renderer = createRenderer(canvas)
    } catch (error) {
      // A decorative cursor must not take the page down with it: the agent keeps working without it.
      console.error('The agent cursor cannot draw, so it is hidden', error)
      setFailed(true)
      return
    }
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
    let raf: number | null = null
    let hideTimer: number | null = null
    const trailVertices = new Float32Array(MAX_TRAIL_POINTS * 2 * 4)

    function wake() {
      if (hideTimer !== null) window.clearTimeout(hideTimer)
      hideTimer = null
      if (raf === null) raf = requestAnimationFrame(frame)
    }

    function frame(now: number) {
      raf = null
      const stream = streamRef.current
      const stage = stageRef.current
      if (!stream || !stage || !canvas) return
      const overlay = canvas.getBoundingClientRect()
      const view = boxIn(stream.getBoundingClientRect(), overlay)
      const clip = intersect(view, boxIn(stage.getBoundingClientRect(), overlay))
      const end = hideAtRef.current + (reduceMotion.matches ? 0 : FADE_MS)
      const motion = now < end ? motionRef.current : null
      const sample = motion ? cursorSample(motion, now, reduceMotion.matches) : null
      const alpha = reduceMotion.matches ? 1 : clamp01((end - now) / FADE_MS)
      const tipAt = (p: Point) => ({ x: view.x + p.x * view.w, y: view.y + p.y * view.h })
      const own = pointerRef.current?.read() ?? null
      const trail = trailRef.current
      trail.record(own, now, reduceMotion.matches)
      const vertices = writeTrackpadTrail(trailVertices, trail.samples, tipAt, now)
      const cursors: CursorFrame[] = []
      if (own) cursors.push({ tip: tipAt(own), alpha: 1, pulse: null, own: true, pressed: own.holding })
      if (sample) cursors.push({ tip: tipAt(sample.point), alpha, pulse: sample.pulse, own: false, pressed: false })
      renderer.draw(cursors, clip, trailVertices, vertices)
      if (!motion) {
        motionRef.current = null
        if (!own) setLive(false)
        else if (vertices >= 4) wake()
        return
      }
      if (vertices >= 4 || sample?.animating || (now >= hideAtRef.current && !reduceMotion.matches)) wake()
      else hideTimer = window.setTimeout(wake, Math.max(0, hideAtRef.current - now))
    }

    wakeRef.current = wake
    reduceMotion.addEventListener('change', wake)
    // A resting cursor keeps its last frame, drawn for the old size and place: when the keyboard opens or
    // closes, the phone turns or the zoomed stage scrolls, draw again, or the frame is stretched and misplaced.
    const relayout = new ResizeObserver(wake)
    relayout.observe(canvas)
    const stream = streamRef.current
    const stage = stageRef.current
    if (stream) relayout.observe(stream)
    if (stage) relayout.observe(stage)
    stage?.addEventListener('scroll', wake, { passive: true })
    window.visualViewport?.addEventListener('resize', wake)
    window.visualViewport?.addEventListener('scroll', wake)
    wake()
    return () => {
      wakeRef.current = null
      relayout.disconnect()
      stage?.removeEventListener('scroll', wake)
      window.visualViewport?.removeEventListener('resize', wake)
      window.visualViewport?.removeEventListener('scroll', wake)
      reduceMotion.removeEventListener('change', wake)
      if (raf !== null) cancelAnimationFrame(raf)
      if (hideTimer !== null) window.clearTimeout(hideTimer)
      renderer.dispose()
    }
  }, [live, failed, streamRef, stageRef])

  if (!live || failed) return null
  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      data-glass-skip=""
      className="agent-cursor pointer-events-none absolute inset-0 z-20 size-full"
    />
  )
}
