import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runSteps } from '../src/lib/activity.ts'

const step = (id, run, status = 'done') => ({ id, run, status, detail: id, ms: 0 })

test('the newest-first step list becomes the given run, in the order it ran', () => {
  // The hook prepends: plan a, b, c of run 2 is stored as c, b, a after run 1's x.
  const stored = [step('c', 2, 'pending'), step('b', 2, 'running'), step('a', 2), step('x', 1)]
  assert.deepEqual(runSteps(stored, 2).map((s) => s.id), ['a', 'b', 'c'])
  assert.deepEqual(runSteps(stored, 1).map((s) => s.id), ['x'])
})

test('before any run, and for a run with no steps, there is nothing to show', () => {
  assert.deepEqual(runSteps([], 0), [])
  assert.deepEqual(runSteps([step('x', 1)], 0), [])
  assert.deepEqual(runSteps([step('x', 1)], 2), [])
})

test('the stored list is left as it was', () => {
  const stored = [step('b', 1), step('a', 1)]
  runSteps(stored, 1)
  assert.deepEqual(stored.map((s) => s.id), ['b', 'a'])
})
