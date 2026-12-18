import { useState } from 'react'
import { HugeiconsIcon } from '@hugeicons/react'
import { Tick02Icon } from '@hugeicons/core-free-icons'
import { type PlannerOption, plannerProviders, specModel } from '@/lib/planners'

interface PlannerPickerProps {
  options: readonly PlannerOption[]
  current: string | null
  fastSpec: string
  smartSpec: string
  deciderModel: string
  voiceModel: string
  onPick: (choiceId: string) => void
}

/**
 * Settings section that shows every planner the Mac knows: a provider row, that provider's models
 * (the ones this Mac cannot run are greyed with the reason) and the models running now.
 */
export function PlannerPicker({ options, current, fastSpec, smartSpec, deciderModel, voiceModel, onPick }: PlannerPickerProps) {
  const providers = plannerProviders(options)
  const currentProvider = options.find((o) => o.id === current)?.provider ?? null
  const [shown, setShown] = useState<string | null>(null)
  const provider = shown ?? currentProvider ?? providers[0] ?? null
  const models = options.filter((o) => o.provider === provider)

  return (
    <div className="flex flex-col gap-2" data-testid="planner-picker">
      {providers.length > 0 && (
        <div
          role="tablist"
          aria-label="Sağlayıcı"
          className="segmented grid"
          style={{ gridTemplateColumns: `repeat(${providers.length}, minmax(0, 1fr))` }}
        >
          {providers.map((p) => (
            <button
              key={p}
              type="button"
              role="tab"
              aria-selected={p === provider}
              onClick={() => setShown(p)}
              className={`h-9 truncate px-1 text-[13px] font-semibold ${p === provider ? 'is-active' : ''}`}
            >
              {p}
            </button>
          ))}
        </div>
      )}

      <div role="radiogroup" aria-label="Model" className="flex flex-col gap-1">
        {models.map((o) => {
          const selected = o.id === current
          return (
            <button
              key={o.id}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={o.reason !== null}
              onClick={() => onPick(o.id)}
              className={`planner-row flex items-center justify-between gap-3 rounded-xl px-3 py-2.5 text-left ${
                selected ? 'is-selected' : ''
              }`}
            >
              <span className="flex min-w-0 flex-col">
                <span className="truncate text-[14px] font-semibold">{o.label}</span>
                <span className="text-[12px] leading-snug opacity-60">{o.reason ?? o.detail}</span>
                <span className="truncate text-[11.5px] opacity-45">{o.model}</span>
              </span>
              {selected && <HugeiconsIcon icon={Tick02Icon} className="size-5 shrink-0" strokeWidth={2.2} />}
            </button>
          )
        })}
      </div>

      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-[12px]">
        {current === null && fastSpec !== '' && (
          <>
            <dt className="opacity-55">Sabit</dt>
            <dd className="truncate">Komut satırından seçildi</dd>
          </>
        )}
        <dt className="opacity-55">Hızlı plan</dt>
        <dd className="truncate">{specModel(fastSpec)}</dd>
        <dt className="opacity-55">Zor adımlar</dt>
        <dd className="truncate">{specModel(smartSpec)}</dd>
        <dt className="opacity-55">Onay kararı</dt>
        <dd className="truncate">{deciderModel}</dd>
        <dt className="opacity-55">Ses</dt>
        <dd className="truncate">{voiceModel}</dd>
      </dl>
    </div>
  )
}
