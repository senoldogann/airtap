import assert from 'node:assert/strict'
import { test } from 'node:test'
import vm from 'node:vm'
import { PCM_WORKLET_CODE } from '../src/lib/pcmWorklet.ts'
import { browserHold } from '../src/lib/voiceCapture.ts'

test('251 ms of PCM remains 251 ms at release, not 240 ms below the Mac’s 250 ms minimum', () => {
  let Processor
  const frames = []
  vm.runInNewContext(PCM_WORKLET_CODE, {
    sampleRate: 16_000,
    AudioWorkletProcessor: class { port = { postMessage: value => frames.push(value) } },
    registerProcessor: (_, type) => { Processor = type },
  })
  const processor = new Processor()
  const samples = 4_016
  for (let start = 0; start < samples; start += 128) {
    processor.process([[new Float32Array(Math.min(128, samples - start)).fill(0.25)]])
  }
  processor.port.onmessage({ data: 'flush' })
  processor.port.onmessage({ data: 'flush' })
  assert.equal(processor.process([[new Float32Array(128)]]), false)
  assert.deepEqual(frames.map(f => f.flushed ? 'flushed' : f.pcm.byteLength / 2),
    [640, 640, 640, 640, 640, 640, 176, 'flushed'])
})

function browser() {
  const commands = [], phases = [], errors = [], preview = []
  const rec = { start() {}, stop() {}, abort() {} }
  const hold = browserHold(rec, {
    phase: value => phases.push(value), finish: value => errors.push(value),
    preview: value => preview.push(value), level: () => assert.fail('recognizer does not expose a mic level'),
  }, text => { commands.push(text); return true })
  return { rec, hold, commands, phases, errors }
}
const result = (text, isFinal) => ({ 0: { transcript: text }, isFinal })

test('one press sends only finalized words, including when recognition ends before release', () => {
  const { rec, hold, commands } = browser()
  rec.onstart()
  rec.onresult({ results: [result('one', true), result('guess', false)] })
  rec.onresult({ results: [result('one', true), result('two', true)] })
  rec.onend()
  assert.deepEqual(commands, [])
  hold.release()
  hold.release()
  assert.deepEqual(commands, ['one two'])
})

test('interruption or a release while permission is pending cannot submit a late result', () => {
  for (const end of ['release', 'cancel']) {
    const { rec, hold, commands, errors } = browser()
    hold[end]()
    rec.onstart()
    rec.onresult({ results: [result('late', true)] })
    rec.onend()
    assert.deepEqual(commands, [])
    assert.equal(errors.length, 1)
  }
})
