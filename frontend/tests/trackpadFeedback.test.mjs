import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createTrackpadFrame, createTrackpadPointer, PointerTrail, writeTrackpadTrail } from '../src/lib/trackpadFeedback.ts'

function clock() {
  let seq = 0
  const queue = new Map()
  return {
    request(callback) { queue.set(++seq, callback); return seq },
    cancel(id) { queue.delete(id) },
    refresh() {
      const queued = [...queue.values()]
      queue.clear()
      for (const callback of queued) callback()
    },
    count: () => queue.size,
  }
}

test('first hover is sent immediately; a burst sends only the newest point at refresh', () => {
  const display = clock(), sent = []
  let pending = null
  const flush = () => { if (pending !== null) sent.push(pending); pending = null }
  const frame = createTrackpadFrame(flush, display)
  const move = x => { pending = x; frame.pushMove() }
  move(1); move(2); move(3)
  assert.deepEqual(sent, [1])
  assert.equal(display.count(), 1)
  display.refresh()
  assert.deepEqual(sent, [1, 3])
  display.refresh() // An empty interval ends the last burst.
  move(4)
  assert.deepEqual(sent, [1, 3, 4], 'a new gesture is not delayed by a display refresh')
  display.refresh()
  assert.deepEqual(sent, [1, 3, 4], 'the first move is not duplicated')
})

test('queued drag and scroll flush before button edges, with no dangling send', () => {
  const display = clock(), sent = []
  let pending = []
  const frame = createTrackpadFrame(() => { sent.push(...pending); pending = [] }, display)
  sent.push('press')
  pending = ['drag-first']; frame.pushMove()
  pending = ['drag-last', 'scroll']; frame.defer()
  frame.flushNow()
  sent.push('release')
  display.refresh()
  assert.deepEqual(sent, ['press', 'drag-first', 'drag-last', 'scroll', 'release'])
  assert.equal(display.count(), 0)
})

test('the imperative pointer publishes new positions and button state without replaying unchanged moves', () => {
  const store = createTrackpadPointer({x: .5, y: .5})
  const events = []
  const stop = store.subscribe(() => events.push(store.read()))
  store.move(.6, .5, 5)
  store.move(.6, .5, 6)
  store.setHolding(true)
  stop()
  store.anchor({x: .4, y: .3})
  assert.deepEqual(events, [
    {x: .6, y: .5, holding: false, movedAt: 5},
    {x: .6, y: .5, holding: true, movedAt: 5},
  ])
  assert.equal(store.read().movedAt, null)
})

test('trail is thin and bounded, expires at 160 ms, and can be dropped on Reduce Motion', () => {
  const ribbon = new PointerTrail()
  const buffer = new Float32Array(20 * 2 * 4)
  const identity = p => p
  ribbon.record({x: 0, y: 0, holding: false, movedAt: null}, 0, false)
  const step = (x, t, reduced = false) => ribbon.record({x, y: 0, holding: false, movedAt: t}, t, reduced)
  for (let i = 1; i <= 30; i++) step(i * 6, i)
  const count = writeTrackpadTrail(buffer, ribbon.samples, identity, 35)
  assert.ok(count >= 4 && count <= 20, 'at most 10 samples, 2 vertices each')
  assert.ok(Math.min(...Array.from({length: count}, (_, i) => buffer[i*4])) >= 130, 'at most 50 CSS px behind the tip')
  assert.ok(Math.abs(buffer[count*4-3]) <= 1, 'the stroke is no more than 2 CSS px wide')
  assert.ok(buffer[2] >= buffer[(count-1)*4+2], 'the tail is no more opaque than its head')
  assert.equal(writeTrackpadTrail(buffer, ribbon.samples, identity, 190), 0)
  step(190, 195, true)
  assert.equal(ribbon.samples.length, 0)
})

test('continuous 240 events over 60 refreshes do not produce a second full-rate stream', () => {
  const display = clock(), sent = []
  let pending = null
  const frame = createTrackpadFrame(() => { if (pending !== null) sent.push(pending); pending = null }, display)
  for (let paint = 0; paint < 60; paint++) {
    for (let sample = 1; sample <= 4; sample++) {
      pending = paint * 4 + sample
      frame.pushMove()
    }
    display.refresh()
  }
  display.refresh()
  assert.equal(sent.length, 61, 'one leading update plus one latest value per refresh')
  assert.equal(sent[0], 1)
  assert.equal(sent.at(-1), 240)
  assert.equal(display.count(), 0, 'idle stops scheduling')
})
