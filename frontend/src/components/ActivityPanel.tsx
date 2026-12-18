import type { StepItem } from '@/hooks/useAirtap'

type Control = 'ai' | 'direct' | 'trackpad'

const HINT: Record<Control, string> = {
  ai: 'Ne yapılacağını yaz ya da mikrofonu basılı tutup söyle.',
  direct: 'Dokun: tıkla · Basılı tut ve kaydır: sürükle · İki parmakla dokun: sağ tık',
  trackpad: 'Kaydır: imleç · Dokun: tıkla · İki parmakla kaydır: kaydır',
}

const STEP_TONE: Record<StepItem['status'], string> = {
  pending: 'is-waiting',
  paused: 'is-waiting',
  skipped: 'is-waiting',
  running: 'is-running',
  done: 'is-done',
  failed: 'is-failed',
  aborted: 'is-failed',
}

/**
 * What the agent is doing, under the live view in portrait: the status of the current or last run, the
 * assistant's answer, and that run's steps in the order they ran. Before any run, how to start one.
 */
export function ActivityPanel({
  control,
  run,
  runActive,
  status,
  reply,
  steps,
}: {
  control: Control
  run: number
  runActive: boolean
  status: string
  reply: string
  steps: readonly StepItem[]
}) {
  if (run === 0) {
    return (
      <section className="activity" aria-label="Ajan">
        <p className="activity-hint">{HINT[control]}</p>
      </section>
    )
  }
  return (
    <section className="activity" aria-label="Ajan">
      <div className="activity-head" role="status" aria-live="polite">
        <span className={`activity-dot ${runActive ? 'is-running' : 'is-idle'}`} aria-hidden="true" />
        <p className="activity-status">{status}</p>
      </div>
      {reply && <p className="activity-reply">{reply}</p>}
      {steps.length > 0 && (
        <ol className="activity-steps">
          {steps.map((s) => (
            <li key={s.id} className={`activity-step ${STEP_TONE[s.status]}`}>
              <span className="activity-step-mark" aria-hidden="true" />
              <span className="activity-step-text">{s.detail}</span>
              {s.ms > 0 && <span className="activity-step-ms">{s.ms} ms</span>}
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}
