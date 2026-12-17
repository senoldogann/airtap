import { useState } from 'react'

import { GlassButton, GlassCard, GlassStyles, GlassTabs, type GlassTabOption } from '@/components/liquid-glass'

import { MemorySkillsPanel } from './MemorySkillsPanel'
import { SchedulerPanel } from './SchedulerPanel'
import { VaultPanel } from './VaultPanel'
import type {
  AgentLane,
  AgentStatusItem,
  MemorySkillItem,
  PersonalOSTab,
  ScheduledJobItem,
  VaultApprovalRequest,
  VaultRefItem,
} from './types'

export type PersonalOSDrawerProps = {
  open: boolean
  onClose: () => void
  initialTab?: PersonalOSTab
  jobs: readonly ScheduledJobItem[]
  vaultItems: readonly VaultRefItem[]
  pendingVaultApproval?: VaultApprovalRequest | null
  memorySkills: readonly MemorySkillItem[]
  agents: readonly AgentStatusItem[]
  onToggleJob?: (jobId: string, nextEnabled: boolean) => void
  onRunJobNow?: (jobId: string) => void
  onApproveVaultFill?: (requestId: string) => unknown
  onDismissVaultApproval?: (requestId: string) => void
  onReplaySkill?: (skillId: string) => void
}

const TAB_OPTIONS: readonly GlassTabOption<PersonalOSTab>[] = [
  { value: 'scheduler', label: 'Zamanlayıcı' },
  { value: 'vault', label: 'Kasa' },
  { value: 'memory', label: 'Hafıza' },
  { value: 'agents', label: 'Ajanlar' },
]

const LANE_LABELS: Record<AgentLane, string> = {
  zero_model: 'Sıfır Model',
  fast: 'Hızlı',
  reasoning: 'Muhakeme',
  vision: 'Görsel',
}

export function PersonalOSDrawer({
  open,
  onClose,
  initialTab = 'scheduler',
  jobs,
  vaultItems,
  pendingVaultApproval,
  memorySkills,
  agents,
  onToggleJob,
  onRunJobNow,
  onApproveVaultFill,
  onDismissVaultApproval,
  onReplaySkill,
}: PersonalOSDrawerProps) {
  const [activeTab, setActiveTab] = useState<PersonalOSTab>(initialTab)

  if (!open) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Airtap Kişisel OS"
      className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 p-2.5 pb-[max(12px,env(safe-area-inset-bottom))] backdrop-blur-sm sm:items-center sm:p-4"
    >
      <GlassStyles />
      <div className="sheet flex max-h-[86dvh] w-full max-w-[540px] flex-col gap-3.5 overflow-hidden rounded-[28px] p-4 sm:p-5">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-[18px] font-semibold tracking-tight">Kişisel OS</h2>
            <p className="text-[12px] opacity-65">Zamanlayıcı, Kasa, Hafıza ve BYOM Ajanları</p>
          </div>
          <GlassButton size="sm" aria-label="Kişisel OS çekmecesini kapat" onClick={onClose}>
            Kapat
          </GlassButton>
        </div>

        <div className="overflow-x-auto pb-0.5">
          <GlassTabs<PersonalOSTab>
            aria-label="Kişisel OS bölümleri"
            size="sm"
            value={activeTab}
            onValueChange={setActiveTab}
            options={TAB_OPTIONS}
            className="w-full justify-between"
          />
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
          {activeTab === 'scheduler' && (
            <SchedulerPanel jobs={jobs} onToggleJob={onToggleJob} onRunNow={onRunJobNow} />
          )}

          {activeTab === 'vault' && (
            <VaultPanel
              items={vaultItems}
              pendingApproval={pendingVaultApproval}
              onApproveFill={onApproveVaultFill}
              onDismissApproval={onDismissVaultApproval}
            />
          )}

          {activeTab === 'memory' && (
            <MemorySkillsPanel items={memorySkills} onReplaySkill={onReplaySkill} />
          )}

          {activeTab === 'agents' && (
            <div className="flex flex-col gap-2.5">
              {agents.map((agent) => (
                <GlassCard key={agent.role} className="rounded-[22px] p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h3 className="text-[14px] font-semibold tracking-tight">{agent.displayName}</h3>
                      <p className="mt-0.5 text-[12px] leading-relaxed opacity-75">{agent.responsibility}</p>
                    </div>
                    <span className="shrink-0 rounded-full bg-[var(--chip)] px-2.5 py-0.5 text-[11px] font-medium">
                      {LANE_LABELS[agent.lane]}
                    </span>
                  </div>
                  <div className="mt-2.5 flex flex-wrap items-center gap-2 text-[11px] opacity-70">
                    <span className="rounded-md bg-[var(--chip)] px-2 py-0.5 font-mono">
                      {agent.byomOverride ? `BYOM: ${agent.byomOverride}` : agent.effectiveModel}
                    </span>
                    {agent.requiresVerifier && (
                      <span className="rounded-md border border-[var(--line)] px-2 py-0.5">Doğrulayıcı Zorunlu</span>
                    )}
                    {agent.activeTasks > 0 && (
                      <span className="ml-auto font-medium text-[var(--accent)]">{agent.activeTasks} aktif</span>
                    )}
                  </div>
                </GlassCard>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export default PersonalOSDrawer
