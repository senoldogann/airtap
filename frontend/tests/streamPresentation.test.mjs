import assert from 'node:assert/strict'
import { test } from 'node:test'
import { decodedVideoPresenter, jpegPresenter } from '../src/lib/streamPresentation.ts'

function displayClock() {
  let seq = 0
  const queue = new Map()
  return {
    schedule(callback) { queue.set(++seq, callback); return seq },
    cancel(id) { queue.delete(id) },
    tick() {
      const tasks = [...queue.values()]
      queue.clear()
      for (const task of tasks) task()
    },
    pending: () => queue.size,
  }
}

function frame(id) {
  return { id, closed: 0, close() { assert.equal(++this.closed, 1, 'closed twice: ' + id) } }
}

test('a lone decoded frame is immediate; a burst paints only its newest pending result and repays all credits', () => {
  const clock = displayClock(), painted = [], credits = []
  const p = decodedVideoPresenter(f => painted.push(f.id), n => credits.push(n), e => assert.fail(e), clock)
  const frames = Array.from({ length: 13 }, (_, i) => frame(i))
  p.push(frames[0])
  assert.deepEqual(painted, [0])
  clock.tick()
  frames.slice(1).forEach(f => p.push(f))
  assert.deepEqual(painted, [0, 1])
  assert.equal(credits.reduce((a, b) => a + b), 2)
  assert.equal(clock.pending(), 1)
  clock.tick()
  assert.deepEqual(painted, [0, 1, 12])
  assert.equal(credits.reduce((a, b) => a + b), frames.length)
  assert.ok(frames.every(f => f.closed === 1))
  p.close()
})

test('closing a video connection retires its trailing frame without paint or credit', () => {
  const clock = displayClock(), painted = [], credits = []
  const p = decodedVideoPresenter(f => painted.push(f.id), n => credits.push(n), e => assert.fail(e), clock)
  const frames = [frame(1), frame(2), frame(3)]
  p.push(frames[0]); p.push(frames[1]); p.close(); p.push(frames[2])
  clock.tick()
  assert.deepEqual(painted, [1]); assert.deepEqual(credits, [1])
  assert.ok(frames.every(f => f.closed === 1))
  assert.equal(clock.pending(), 0)
})

const settle = () => new Promise(resolve => setImmediate(resolve))

test('JPEG skip returns exactly its credit after paint, without decoding the superseded input', async () => {
  const decoded = [], painted = [], credits = [], clock = displayClock()
  const p = jpegPresenter(async f => { decoded.push(f.id); return f }, f => painted.push(f.id),
    n => credits.push(n), err => assert.fail(err), clock)
  const frames = [frame(1), frame(2), frame(3)]
  frames.forEach(f => p.push(f))
  await settle()
  assert.deepEqual(decoded, [1]); assert.deepEqual(credits, [])
  clock.tick(); await settle(); clock.tick()
  assert.deepEqual(painted, [1, 3]); assert.deepEqual(decoded, [1, 3]); assert.deepEqual(credits, [1, 2])
  assert.deepEqual(frames.map(f => f.closed), [1, 0, 1])
  p.close()
})

test('a failed JPEG decode releases the credit and a later valid image still paints', async () => {
  const painted = [], credits = [], errors = [], clock = displayClock()
  const p = jpegPresenter(async f => { if (!f.id) throw Error('bad JPEG'); return f },
    f => painted.push(f.id), n => credits.push(n), e => errors.push(e.message), clock)
  p.push(frame(0)); p.push(frame(1)); await settle(); clock.tick()
  assert.deepEqual(painted, [1]); assert.deepEqual(credits, [1, 1]); assert.deepEqual(errors, ['bad JPEG'])
  p.close()
})

test('an old JPEG decode resolving after close cannot repaint or ACK; a new socket works independently', async () => {
  const clock = displayClock(), painted = [], credits = []
  let resolve
  const old = jpegPresenter(() => new Promise(r => { resolve = r }), f => painted.push(f.id),
    n => credits.push('old:' + n), e => assert.fail(e), clock)
  const fresh = jpegPresenter(async f => f, f => painted.push(f.id),
    n => credits.push('new:' + n), e => assert.fail(e), clock)
  const stale = frame(1), next = frame(2)
  old.push(stale); old.close(); fresh.push(next); resolve(stale); await settle(); clock.tick()
  assert.deepEqual(painted, [2]); assert.deepEqual(credits, ['new:1']); assert.equal(stale.closed, 1)
  fresh.close()
})

test('a trailing video draw failure closes every frame and reports the socket failure, without crediting it', () => {
  const clock = displayClock(), errors = [], credits = []
  const p = decodedVideoPresenter(f => { if (f.id === 3) throw Error('canvas unavailable') },
    n => credits.push(n), e => errors.push(e.message), clock)
  const frames = [frame(1), frame(2), frame(3), frame(4)]
  frames.slice(0, 3).forEach(f => p.push(f)); clock.tick(); p.push(frames[3])
  assert.deepEqual(errors, ['canvas unavailable'])
  assert.deepEqual(credits, [1])
  assert.equal(clock.pending(), 0)
  assert.ok(frames.every(f => f.closed === 1))
})

test('closing a JPEG connection cancels a decoded bitmap waiting for paint and clears pending data', async () => {
  const clock = displayClock()
  const p = jpegPresenter(async f => f, () => assert.fail('stale paint'), () => assert.fail('stale credit'),
    e => assert.fail(e), clock)
  const ready = frame(1)
  p.push(ready); p.push(frame(2)); await settle()
  assert.equal(clock.pending(), 1)
  p.close(); p.close(); clock.tick()
  assert.equal(ready.closed, 1)
})

test('twenty 12-output bursts: 241 retired frames, 22 paints, and the newest frame on every refresh', () => {
  const clock = displayClock(), painted = [], decoded = []
  let credits = 0
  const p = decodedVideoPresenter(f => painted.push(f.id), n => { credits += n }, e => assert.fail(e), clock)
  const output = id => { const f = frame(id); decoded.push(f); p.push(f) }
  output(0); clock.tick()
  for (let burst = 0; burst < 20; burst++) {
    for (let i = 1; i <= 12; i++) output(burst * 12 + i)
    clock.tick()
    assert.equal(painted.at(-1), (burst + 1) * 12)
  }
  assert.equal(credits, 241)
  assert.equal(painted.length, 22)
  assert.ok(decoded.every(f => f.closed === 1))
  p.close()
})
