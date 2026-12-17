import { GlassCard } from '@/components/liquid-glass'

import type { ScheduledJobItem } from './types'

export type SchedulerPanelProps = {
  jobs: readonly ScheduledJobItem[]
  onToggleJob?: (jobId: string, nextEnabled: boolean) => void
  onRunNow?: (jobId: string) => void
}

const STATUS_LABELS: Record<ScheduledJobItem['status'], string> = {
  active: 'Hazır',
  paused: 'Duraklatıldı',
  running: 'Çalışıyor',
  error: 'Hata',
}

export function SchedulerPanel({ jobs, onToggleJob, onRunNow }: SchedulerPanelProps) {
  if (jobs.length === 0) {
    return (
      <div className="rounded-2xl border border-[var(--line)] px-4 py-8 text-center text-[13px] opacity-70">
        Henüz zamanlanmış görev yok.
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-3">
      {jobs.map((job) => (
        <GlassCard key={job.id} className="rounded-[22px] p-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <h3 className="truncate text-[15px] font-semibold tracking-tight">{job.title}</h3>
                <span className="shrink-0 rounded-full bg-[var(--chip)] px-2 py-0.5 text-[11px] font-medium opacity-80">
                  {STATUS_LABELS[job.status]}
                </span>
              </div>
              <p className="mt-1 text-[12px] opacity-70">
                {job.cadenceLabel} · Sonraki: <span className="font-medium opacity-95">{job.nextRunLabel}</span>
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] opacity-65">
                <span className="rounded-md bg-[var(--chip)] px-2 py-0.5">Ajan: {job.agentRole}</span>
                {job.lastRunLabel && <span>Son çalışma: {job.lastRunLabel}</span>}
              </div>
            </div>

            <div className="flex shrink-0 items-center gap-2">
              {onRunNow && (
                <button
                  type="button"
                  onClick={() => onRunNow(job.id)}
                  className="sheet-button h-8 rounded-full px-3 text-[12px] font-medium"
                >
                  Şimdi
                </button>
              )}
              <button
                type="button"
                role="switch"
                aria-checked={job.enabled}
                aria-label={`${job.title} görevini ${job.enabled ? 'duraklat' : 'etkinleştir'}`}
                onClick={() => onToggleJob?.(job.id, !job.enabled)}
                className={`relative inline-flex h-7 w-12 shrink-0 cursor-pointer items-center rounded-full border border-[var(--line)] transition-colors ${
                  job.enabled ? 'bg-[var(--accent)]' : 'bg-[var(--chip)]'
                }`}
              >
                <span
                  className={`inline-block size-5 rounded-full bg-white shadow-sm transition-transform ${
                    job.enabled ? 'translate-x-6' : 'translate-x-1'
                  }`}
                />
              </button>
            </div>
          </div>
        </GlassCard>
      ))}
    </div>
  )
}

export default SchedulerPanel
