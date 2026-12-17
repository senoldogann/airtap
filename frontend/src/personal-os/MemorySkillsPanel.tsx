import { useMemo, useState } from 'react'

import { GlassBadge, GlassCard } from '@/components/liquid-glass'

import type { MemoryLayer, MemorySkillItem } from './types'

export type MemorySkillsPanelProps = {
  items: readonly MemorySkillItem[]
  onReplaySkill?: (skillId: string) => void
}

const LAYER_LABELS: Record<MemoryLayer, string> = {
  episodic: 'Olay Hafızası',
  semantic: 'Bilgi Hafızası',
  skill: 'Yerel Beceri',
}

export function MemorySkillsPanel({ items, onReplaySkill }: MemorySkillsPanelProps) {
  const [query, setQuery] = useState('')

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return items
    return items.filter(
      (item) =>
        item.title.toLowerCase().includes(q) ||
        item.summary.toLowerCase().includes(q) ||
        item.tags.some((tag) => tag.toLowerCase().includes(q)),
    )
  }, [items, query])

  return (
    <div className="flex flex-col gap-3.5">
      <label className="block">
        <span className="sr-only">Hafıza ve beceri ara</span>
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Beceri veya hafıza ara..."
          className="h-10 w-full rounded-full border border-[var(--line)] bg-[var(--chip)] px-4 text-[13px] outline-none placeholder:opacity-55 focus:border-[var(--accent)]"
        />
      </label>

      {filtered.length === 0 ? (
        <div className="rounded-2xl border border-[var(--line)] px-4 py-8 text-center text-[13px] opacity-70">
          Eşleşen hafıza kaydı veya beceri bulunamadı.
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {filtered.map((item) => {
            const badgeLabel =
              item.verified && typeof item.replaySpeedMs === 'number'
                ? `Doğrulandı · ${item.replaySpeedMs} ms`
                : item.verified
                  ? 'Doğrulandı'
                  : 'Taslak'

            return (
              <div key={item.id} className="relative pt-2">
                <GlassCard className="rounded-[22px] p-4">
                  <div className="flex items-start justify-between gap-2 pr-20">
                    <div className="min-w-0">
                      <span className="text-[11px] font-medium uppercase tracking-wide opacity-60">
                        {LAYER_LABELS[item.layer]}
                      </span>
                      <h3 className="mt-0.5 text-[14px] font-semibold tracking-tight">{item.title}</h3>
                    </div>
                  </div>
                  <p className="mt-1.5 text-[13px] leading-relaxed opacity-80">{item.summary}</p>
                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    {item.tags.map((tag) => (
                      <span key={tag} className="rounded-full bg-[var(--chip)] px-2 py-0.5 text-[11px] opacity-75">
                        #{tag}
                      </span>
                    ))}
                    <span className="ml-auto text-[11px] opacity-55">{item.updatedLabel}</span>
                    {item.layer === 'skill' && onReplaySkill && (
                      <button
                        type="button"
                        onClick={() => onReplaySkill(item.id)}
                        className="sheet-button ml-1 h-7 rounded-full px-3 text-[11px] font-semibold"
                      >
                        Çalıştır
                      </button>
                    )}
                  </div>
                </GlassCard>
                <GlassBadge
                  className={`absolute top-0 right-3 ${
                    item.verified ? 'bg-emerald-600 text-white' : 'bg-neutral-600 text-white'
                  }`}
                >
                  {badgeLabel}
                </GlassBadge>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default MemorySkillsPanel
