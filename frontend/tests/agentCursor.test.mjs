import assert from 'node:assert/strict'
import { test } from 'node:test'
import { nextMotion, cursorSample } from '../src/lib/cursorMotion.ts'

const event = {
  kind: 'click', x: 250, y: 400, path: [], duration_ms: 0,
  label: '', screen_w: 1000, screen_h: 1000, seq: 1,
}

test('show the click at the exact screen point with a single bounded pulse', () => {
  const click = nextMotion(null, { ...event, kind: 'double_click' }, 1000, 1000, 0)
  assert.deepEqual(cursorSample(click, 0, false), { point: { x: .25, y: .4 }, pulse: 0, animating: true })
  assert.equal(cursorSample(click, 180, false).pulse, .5)
  assert.deepEqual(cursorSample(click, 360, false), { point: { x: .25, y: .4 }, pulse: null, animating: false })
  assert.equal(cursorSample(click, 7000, false).animating, false)
})

test('reduced motion goes straight to the drag end, without a pulse or animation timer', () => {
  const prior = nextMotion(null, event, 1000, 1000, 0)
  const drag = nextMotion(prior, { ...event, kind: 'drag', seq: 2, duration_ms: 500, path: [[300, 400], [800, 900]] }, 1000, 1000, 100)
  assert.deepEqual(cursorSample(drag, 100, true), { point: { x: .8, y: .9 }, pulse: null, animating: false })
  assert.equal(cursorSample(drag, 200, false).animating, true)
  assert.deepEqual(cursorSample(drag, 600, false), { point: { x: .8, y: .9 }, pulse: null, animating: false })
  assert.equal(nextMotion(drag, event, 1000, 1000, 650), null, 'old sequences cannot rewind the cursor')
})

test('non-click actions do not pulse and settle at the actual target', () => {
  const first = nextMotion(null, event, 1000, 1000, 0)
  const second = nextMotion(first, { ...event, kind: 'scroll', x: 750, seq: 2 }, 1000, 1000, 100)
  assert.deepEqual(cursorSample(second, 100, false), { point: { x: .25, y: .4 }, pulse: null, animating: true })
  assert.deepEqual(cursorSample(second, 520, false), { point: { x: .75, y: .4 }, pulse: null, animating: false })
})
