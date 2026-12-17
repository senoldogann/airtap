/** The cursors over the phone's live view, as iridescent liquid-glass arrows that shed glitter: the agent's own
 * (following the server's `agent_cursor` events, `lib/cursorMotion.ts`) and, in trackpad mode, the phone's pointer.
 * Both share one canvas: many small glass pieces, one glass.
 *
 * Display only: it never sends anything. The canvas exists only while a cursor is shown or sparks are alive, and
 * its animation frame runs only while the agent's cursor is shown or sparks are alive: a resting trackpad pointer
 * keeps the last frame on screen and costs nothing. Sized in CSS pixels, so an arrow keeps its size whatever the
 * zoom.
 *
 * It lies beside `.stage`, not inside it (the live view stays the stage's only canvas), covers its positioned
 * parent, finds the live view by its box every frame and draws only inside the part of it the stage shows.
 * It sits under the bars and the composer, and glass never pictures it (`data-glass-skip`): no glass on glass. */

import { useEffect, useRef, useState } from 'react'
import { type AgentCursorEvent, type CursorMotion, hasRipple, nextMotion, type Point, positionAt } from '../lib/cursorMotion'
import { burstSparks, idleSparks, MAX_SPARKS, type Spark, sparkAlpha, stepSparks, trailSparks } from '../lib/glitter'

/** The iOS app's timings: hide 7 s after the agent's last move, 1.2 s after its run ends. */
const IDLE_HIDE_MS = 7000
const RUN_END_HIDE_MS = 1200
const FADE_MS = 260
const RIPPLE_MS = 460
const CURSOR_SCALE = 1.3
const BURST_COUNT = 26
/** The quad the arrow, its halo and its ripple draw in, CSS px from the tip. */
const QUAD_MIN: Point = { x: -46, y: -46 }
const QUAD_MAX: Point = { x: 62, y: 66 }
/** Backing-store budget: a zoomed view can be several screens wide. */
const MAX_BACKING_PIXELS = 4_000_000
const FLOATS_PER_SPARK = 6

const CURSOR_VS = `#version 300 es
in vec2 a_uv;
uniform vec2 u_res;
uniform vec2 u_tip;
uniform vec2 u_min;
uniform vec2 u_max;
out vec2 v_local;
void main() {
  v_local = mix(u_min, u_max, a_uv);
  vec2 clip = (u_tip + v_local) / u_res * 2.0 - 1.0;
  gl_Position = vec4(clip.x, -clip.y, 0.0, 1.0);
}`

const CURSOR_FS = `#version 300 es
precision highp float;
in vec2 v_local;
uniform float u_time;
uniform float u_alpha;
uniform float u_ripple;
uniform float u_scale;
uniform float u_pressed;
out vec4 o;
const vec2 V[7] = vec2[7](vec2(0.0, 0.0), vec2(0.0, 20.5), vec2(4.9, 16.0), vec2(8.3, 23.6),
                          vec2(11.6, 22.1), vec2(8.3, 14.7), vec2(14.6, 14.7));
float sdPolygon(vec2 p) {
  float d = dot(p - V[0], p - V[0]);
  float s = 1.0;
  int j = 6;
  for (int i = 0; i < 7; i++) {
    vec2 e = V[j] - V[i];
    vec2 w = p - V[i];
    vec2 b = w - e * clamp(dot(w, e) / dot(e, e), 0.0, 1.0);
    d = min(d, dot(b, b));
    bvec3 c = bvec3(p.y >= V[i].y, p.y < V[j].y, e.x * w.y > e.y * w.x);
    if (all(c) || all(not(c))) s = -s;
    j = i;
  }
  return s * sqrt(d);
}
float sdArrow(vec2 p) { return sdPolygon(p) - 1.5; }
float bevel(float d) { float h = clamp(-d / 3.4, 0.0, 1.0); return 1.0 - (1.0 - h) * (1.0 - h); }
float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fbm(vec2 p) {
  float s = 0.0;
  float a = 0.5;
  for (int i = 0; i < 3; i++) { s += a * noise(p); p *= 2.03; a *= 0.5; }
  return s;
}
vec3 rainbow(float t) { return 0.5 + 0.5 * cos(6.28318 * (t + vec3(0.0, 0.33, 0.67))); }
vec4 over(vec4 top, vec4 under) { return top + under * (1.0 - top.a); }
void main() {
  vec2 p = v_local / u_scale;
  float d = sdArrow(p);
  float w = max(fwidth(d), 0.4);
  vec4 col = vec4(0.0);
  if (u_ripple >= 0.0) {
    float x = (length(v_local) - (6.0 + 32.0 * u_ripple)) / 2.4;
    float ring = exp(-x * x) * pow(1.0 - u_ripple, 1.5) * 0.9;
    vec3 rc = mix(rainbow(atan(v_local.y, v_local.x) / 6.28318 + u_time * 0.4), vec3(1.0), 0.25);
    col = over(vec4(rc * ring, ring), col);
  }
  float glow = exp(-max(d, 0.0) / 5.0) * smoothstep(-w, w, d) * 0.28;
  vec3 gc = mix(rainbow(atan(p.y - 12.0, p.x - 6.0) / 6.28318 + u_time * 0.3), vec3(1.0), 0.35);
  col = over(vec4(gc * glow, glow), col);
  float shadow = (1.0 - smoothstep(-1.0, 4.5, sdArrow(p - vec2(1.0, 2.2)))) * 0.22;
  col = over(vec4(0.0, 0.0, 0.0, shadow), col);
  float contour = smoothstep(-w, w, d) * (1.0 - smoothstep(0.4, 1.6, d)) * 0.35;
  col = over(vec4(0.0, 0.0, 0.0, contour), col);
  float inside = 1.0 - smoothstep(-w, w, d);
  if (inside > 0.0) {
    float e = 0.4;
    float hx = bevel(sdArrow(p + vec2(e, 0.0))) - bevel(sdArrow(p - vec2(e, 0.0)));
    float hy = bevel(sdArrow(p + vec2(0.0, e))) - bevel(sdArrow(p - vec2(0.0, e)));
    vec3 n = normalize(vec3(-hx / (2.0 * e) * 2.2, -hy / (2.0 * e) * 2.2, 1.0));
    float edge = 1.0 - bevel(d);
    // Oil-slick film: a slowly flowing marble (domain-warped noise) picks the colour; the glass between its
    // veins stays clear, and the colour gathers toward the rim, as on a soap bubble.
    vec2 q = p * 0.11;
    vec2 warp = vec2(fbm(q + vec2(0.0, u_time * 0.12)), fbm(q + vec2(5.2, 1.3) - u_time * 0.1));
    float marble = fbm(q * 1.6 + warp * 2.2 + u_time * 0.05);
    vec3 film = min(rainbow(marble * 2.2 + (1.0 - n.z) * 0.5 - u_time * 0.08) * 1.15, 1.0);
    float vein = smoothstep(0.3, 0.62, marble);
    float tint = clamp(vein * 0.8 + edge * edge * 0.7 + u_pressed * 0.35, 0.0, 1.0);
    float glassA = (0.06 + 0.78 * tint) * inside;
    col = over(vec4(film * glassA, glassA), col);
    // A white rim just inside the edge, brightest where it faces the light, and a soft specular sheen.
    float r = (d + 0.9) / 0.75;
    vec2 toLight = normalize(vec2(-0.6, -0.8));
    float lit = 0.55 + 0.45 * clamp(dot(normalize(n.xy + vec2(1e-5)), toLight), -1.0, 1.0);
    vec3 L = normalize(vec3(toLight, 0.6));
    float spec = pow(max(reflect(-L, n).z, 0.0), 24.0) * 0.8;
    float shine = clamp(exp(-r * r) * lit + spec, 0.0, 1.0) * inside;
    col = over(vec4(vec3(shine), shine), col);
  }
  o = col * u_alpha;
}`

const SPARK_VS = `#version 300 es
in vec2 a_pos;
in float a_size;
in float a_hue;
in float a_alpha;
in float a_spin;
uniform vec2 u_res;
uniform float u_dpr;
out float v_hue;
out float v_alpha;
out float v_spin;
out float v_star;
void main() {
  vec2 clip = a_pos / u_res * 2.0 - 1.0;
  gl_Position = vec4(clip.x, -clip.y, 0.0, 1.0);
  gl_PointSize = a_size * u_dpr;
  v_hue = a_hue;
  v_alpha = a_alpha;
  v_spin = a_spin;
  v_star = a_size > 6.0 ? 1.0 : 0.0;
}`

const SPARK_FS = `#version 300 es
precision mediump float;
in float v_hue;
in float v_alpha;
in float v_spin;
in float v_star;
out vec4 o;
vec3 rainbow(float t) { return 0.5 + 0.5 * cos(6.28318 * (t + vec3(0.0, 0.33, 0.67))); }
// Inigo Quilez's five-point star distance (MIT): outer radius r, inner-point factor rf.
float sdStar5(vec2 p, float r, float rf) {
  const vec2 k1 = vec2(0.809016994375, -0.587785252292);
  const vec2 k2 = vec2(-k1.x, k1.y);
  p.x = abs(p.x);
  p -= 2.0 * max(dot(k1, p), 0.0) * k1;
  p -= 2.0 * max(dot(k2, p), 0.0) * k2;
  p.x = abs(p.x);
  p.y -= r;
  vec2 ba = rf * vec2(-k1.y, k1.x) - vec2(0.0, 1.0);
  float h = clamp(dot(p, ba) / dot(ba, ba), 0.0, r);
  return length(p - ba * h) * sign(p.y * ba.x - p.x * ba.y);
}
void main() {
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float c = cos(v_spin);
  float s = sin(v_spin);
  p = mat2(c, -s, s, c) * p;
  float r = length(p);
  float dist = v_star > 0.5 ? sdStar5(p, 0.62, 0.45) - 0.03 : r - 0.32;
  float shape = 1.0 - smoothstep(-0.06, 0.05, dist);
  float halo = exp(-r * r * 7.0) * 0.2;
  float a = clamp(shape + halo, 0.0, 1.0) * v_alpha;
  vec3 pastel = min(mix(rainbow(v_hue), vec3(1.0), 0.35) * 1.25, 1.0);
  vec3 col = mix(pastel, vec3(1.0), exp(-r * r * 22.0) * 0.85);
  o = vec4(col * a, a);
}`

interface CursorFrame {
  tip: Point
  alpha: number
  /** 0...1 through a click's ripple, -1 for none. */
  ripple: number
  time: number
  /** 1 while the trackpad pointer holds the button down: a smaller, deeper-tinted arrow. */
  pressed: number
}

/** A rectangle in the overlay's CSS pixels. */
interface Box {
  x: number
  y: number
  w: number
  h: number
}

interface Renderer {
  draw: (cursors: readonly CursorFrame[], sparks: readonly Spark[], time: number, clip: Box) => void
  dispose: () => void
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
  gl.attachShader(program, compile(gl, gl.VERTEX_SHADER, vs))
  gl.attachShader(program, compile(gl, gl.FRAGMENT_SHADER, fs))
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

/** The WebGL adapter: one quad for the arrow, one point per spark. */
function createRenderer(canvas: HTMLCanvasElement): Renderer {
  const gl = canvas.getContext('webgl2', {
    alpha: true,
    premultipliedAlpha: true,
    antialias: false,
    depth: false,
    stencil: false,
  })
  if (!gl) throw new Error('WebGL2 is not available')
  const cursorProgram = link(gl, CURSOR_VS, CURSOR_FS)
  const sparkProgram = link(gl, SPARK_VS, SPARK_FS)
  const cu = {
    res: uniform(gl, cursorProgram, 'u_res'),
    tip: uniform(gl, cursorProgram, 'u_tip'),
    min: uniform(gl, cursorProgram, 'u_min'),
    max: uniform(gl, cursorProgram, 'u_max'),
    time: uniform(gl, cursorProgram, 'u_time'),
    alpha: uniform(gl, cursorProgram, 'u_alpha'),
    ripple: uniform(gl, cursorProgram, 'u_ripple'),
    scale: uniform(gl, cursorProgram, 'u_scale'),
    pressed: uniform(gl, cursorProgram, 'u_pressed'),
  }
  const su = { res: uniform(gl, sparkProgram, 'u_res'), dpr: uniform(gl, sparkProgram, 'u_dpr') }

  const quadVao = gl.createVertexArray()
  gl.bindVertexArray(quadVao)
  const quad = gl.createBuffer()
  gl.bindBuffer(gl.ARRAY_BUFFER, quad)
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW)
  const uv = gl.getAttribLocation(cursorProgram, 'a_uv')
  gl.enableVertexAttribArray(uv)
  gl.vertexAttribPointer(uv, 2, gl.FLOAT, false, 0, 0)

  const sparkVao = gl.createVertexArray()
  gl.bindVertexArray(sparkVao)
  const sparkBuffer = gl.createBuffer()
  gl.bindBuffer(gl.ARRAY_BUFFER, sparkBuffer)
  gl.bufferData(gl.ARRAY_BUFFER, MAX_SPARKS * FLOATS_PER_SPARK * 4, gl.DYNAMIC_DRAW)
  const stride = FLOATS_PER_SPARK * 4
  const attributes: [string, number, number][] = [
    ['a_pos', 2, 0],
    ['a_size', 1, 2],
    ['a_hue', 1, 3],
    ['a_alpha', 1, 4],
    ['a_spin', 1, 5],
  ]
  for (const [name, size, offset] of attributes) {
    const location = gl.getAttribLocation(sparkProgram, name)
    gl.enableVertexAttribArray(location)
    gl.vertexAttribPointer(location, size, gl.FLOAT, false, stride, offset * 4)
  }
  gl.bindVertexArray(null)
  const sparkData = new Float32Array(MAX_SPARKS * FLOATS_PER_SPARK)

  gl.enable(gl.BLEND)
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)

  return {
    draw(cursors, sparks, time, clip) {
      const cssW = canvas.clientWidth
      const cssH = canvas.clientHeight
      const dpr = Math.min(window.devicePixelRatio || 1, 3, Math.sqrt(MAX_BACKING_PIXELS / Math.max(1, cssW * cssH)))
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
      const sx = w / Math.max(1, cssW)
      const sy = h / Math.max(1, cssH)
      gl.enable(gl.SCISSOR_TEST)
      gl.scissor(
        Math.round(clip.x * sx),
        Math.round(h - (clip.y + clip.h) * sy),
        Math.max(0, Math.round(clip.w * sx)),
        Math.max(0, Math.round(clip.h * sy)),
      )

      const count = Math.min(sparks.length, MAX_SPARKS)
      if (count > 0) {
        sparks.slice(-count).forEach((s, i) => {
          sparkData.set([s.x, s.y, s.size, s.hue, sparkAlpha(s, time), s.spin], i * FLOATS_PER_SPARK)
        })
        gl.useProgram(sparkProgram)
        gl.uniform2f(su.res, cssW, cssH)
        gl.uniform1f(su.dpr, w / Math.max(1, cssW))
        gl.bindVertexArray(sparkVao)
        gl.bindBuffer(gl.ARRAY_BUFFER, sparkBuffer)
        gl.bufferSubData(gl.ARRAY_BUFFER, 0, sparkData.subarray(0, count * FLOATS_PER_SPARK))
        gl.drawArrays(gl.POINTS, 0, count)
      }
      gl.useProgram(cursorProgram)
      gl.uniform2f(cu.res, cssW, cssH)
      gl.uniform2f(cu.min, QUAD_MIN.x, QUAD_MIN.y)
      gl.uniform2f(cu.max, QUAD_MAX.x, QUAD_MAX.y)
      gl.bindVertexArray(quadVao)
      for (const cursor of cursors) {
        if (cursor.alpha <= 0) continue
        gl.uniform2f(cu.tip, cursor.tip.x, cursor.tip.y)
        gl.uniform1f(cu.time, cursor.time)
        gl.uniform1f(cu.alpha, cursor.alpha)
        gl.uniform1f(cu.ripple, cursor.ripple)
        gl.uniform1f(cu.scale, CURSOR_SCALE * (1 - 0.1 * cursor.pressed))
        gl.uniform1f(cu.pressed, cursor.pressed)
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
      }
      gl.bindVertexArray(null)
    },
    dispose() {
      gl.deleteProgram(cursorProgram)
      gl.deleteProgram(sparkProgram)
      gl.deleteBuffer(quad)
      gl.deleteBuffer(sparkBuffer)
      gl.deleteVertexArray(quadVao)
      gl.deleteVertexArray(sparkVao)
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

/** 0...1 through the click ripple that starts when the cursor lands, -1 outside it. */
function rippleAt(motion: CursorMotion, now: number): number {
  if (!hasRipple(motion)) return -1
  const u = (now - motion.start - motion.flightMs) / RIPPLE_MS
  return u >= 0 && u <= 1 ? u : -1
}

/** The phone's own pointer in trackpad mode, normalized over the Mac's screen. */
export interface TrackpadPointer {
  x: number
  y: number
  holding: boolean
}

interface AgentCursorGlassProps {
  event: AgentCursorEvent | null
  runActive: boolean
  /** The Mac's screen size from `hello`, for events that carry none. */
  screenW: number
  screenH: number
  /** The live view's canvas and the stage that scrolls it when zoomed. */
  streamRef: { current: HTMLCanvasElement | null }
  stageRef: { current: HTMLElement | null }
  pointer: TrackpadPointer | null
}

export function AgentCursorGlass({ event, runActive, screenW, screenH, streamRef, stageRef, pointer }: AgentCursorGlassProps) {
  const [live, setLive] = useState(false)
  const [failed, setFailed] = useState(false)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const motionRef = useRef<CursorMotion | null>(null)
  const shownAtRef = useRef(0)
  const hideAtRef = useRef(0)
  const screenRef = useRef({ w: screenW, h: screenH })
  screenRef.current = { w: screenW, h: screenH }
  const pointerRef = useRef<TrackpadPointer | null>(pointer)
  pointerRef.current = pointer
  /** Starts the animation frame again if it sleeps; set while the canvas is live. */
  const wakeRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    if (!event) return
    const now = performance.now()
    const next = nextMotion(motionRef.current, event, screenRef.current.w, screenRef.current.h, now)
    if (!next) return
    if (!motionRef.current) shownAtRef.current = now
    motionRef.current = next
    hideAtRef.current = now + IDLE_HIDE_MS
    setLive(true)
    wakeRef.current?.()
  }, [event])

  useEffect(() => {
    if (!runActive) hideAtRef.current = Math.min(hideAtRef.current, performance.now() + RUN_END_HIDE_MS)
  }, [runActive])

  const shown = pointer !== null
  const px = pointer?.x
  const py = pointer?.y
  const holding = pointer?.holding
  useEffect(() => {
    if (shown) setLive(true)
    wakeRef.current?.()
  }, [shown, px, py, holding])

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
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    let sparks: Spark[] = []
    let previousTip: Point | null = null
    let previousPointerTip: Point | null = null
    let burstSeq = -1
    let last = performance.now()
    let raf = 0
    let running = false
    const frame = (now: number) => {
      const dt = Math.min(0.05, Math.max(0, (now - last) / 1000))
      last = now
      const time = now / 1000
      const motion = motionRef.current
      const stream = streamRef.current
      const stage = stageRef.current
      if (!stream || !stage) throw new Error('A glass cursor is shown without the live view it draws over')
      const overlay = canvas.getBoundingClientRect()
      const view = boxIn(stream.getBoundingClientRect(), overlay)
      const clip = intersect(view, boxIn(stage.getBoundingClientRect(), overlay))
      const alpha = motion
        ? clamp01((now - shownAtRef.current) / FADE_MS) * clamp01((hideAtRef.current + FADE_MS - now) / FADE_MS)
        : 0
      const pos = motion ? positionAt(motion, now) : null
      const tip = pos ? { x: view.x + pos.x * view.w, y: view.y + pos.y * view.h } : null
      const own = pointerRef.current
      const pointerTip = own ? { x: view.x + own.x * view.w, y: view.y + own.y * view.h } : null
      const hue = (time * 0.25) % 1
      let born: Spark[] = []
      if (!reducedMotion && tip && alpha > 0.5) {
        if (previousTip) born = trailSparks(previousTip, tip, hue, Math.random)
        born = born.concat(idleSparks(tip, CURSOR_SCALE, dt, hue, Math.random))
        if (motion && hasRipple(motion) && motion.seq !== burstSeq && rippleAt(motion, now) >= 0) {
          burstSeq = motion.seq
          born = born.concat(burstSparks(tip, BURST_COUNT, hue, Math.random))
        }
      }
      if (!reducedMotion && pointerTip && previousPointerTip) {
        born = born.concat(trailSparks(previousPointerTip, pointerTip, hue, Math.random))
      }
      previousTip = tip
      previousPointerTip = pointerTip
      sparks = stepSparks(sparks, dt).concat(born).slice(-MAX_SPARKS)
      const cursors: CursorFrame[] = []
      if (own && pointerTip) cursors.push({ tip: pointerTip, alpha: 1, ripple: -1, time, pressed: own.holding ? 1 : 0 })
      if (motion && tip) cursors.push({ tip, alpha, ripple: rippleAt(motion, now), time, pressed: 0 })
      renderer.draw(cursors, sparks, time, clip)
      const agentShown = motion !== null && (alpha > 0 || now <= hideAtRef.current)
      if (agentShown || sparks.length > 0) {
        raf = requestAnimationFrame(frame)
        return
      }
      motionRef.current = null
      running = false
      if (!own) setLive(false)
    }
    const wake = () => {
      if (running) return
      running = true
      last = performance.now()
      raf = requestAnimationFrame(frame)
    }
    wakeRef.current = wake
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
      cancelAnimationFrame(raf)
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
