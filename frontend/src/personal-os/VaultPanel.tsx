import { GlassCard, GlassSlideToConfirm } from '@/components/liquid-glass'

import type { VaultApprovalRequest, VaultCategory, VaultRefItem } from './types'

export type VaultPanelProps = {
  items: readonly VaultRefItem[]
  pendingApproval?: VaultApprovalRequest | null
  onApproveFill?: (requestId: string) => unknown
  onDismissApproval?: (requestId: string) => void
}

const CATEGORY_LABELS: Record<VaultCategory, string> = {
  login: 'Oturum Referansları',
  api_key: 'API Anahtarları',
  payment_ref: 'Fatura & Ödeme Referansları',
  identity: 'Kimlik & İletişim',
}

const CATEGORY_ORDER: readonly VaultCategory[] = ['login', 'api_key', 'payment_ref', 'identity']

export function VaultPanel({ items, pendingApproval, onApproveFill, onDismissApproval }: VaultPanelProps) {
  const grouped = CATEGORY_ORDER.map((category) => ({
    category,
    label: CATEGORY_LABELS[category],
    entries: items.filter((item) => item.category === category),
  })).filter((group) => group.entries.length > 0)

  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-2xl border border-[var(--line)] bg-[var(--chip)] px-3.5 py-2.5 text-[12px] leading-relaxed opacity-85">
        Ham parolalar hiçbir zaman modele gönderilmez. Yalnızca opak <code className="font-mono">vault://</code> referansları ve izinli alan adları kullanılır.
      </div>

      {pendingApproval && onApproveFill && (
        <div className="flex flex-col gap-3 rounded-[22px] border border-[var(--line)] bg-[var(--chip)] p-4">
          <div className="flex items-center justify-between gap-2 text-[12px] font-medium opacity-80">
            <span>Kasa Doldurma Onayı</span>
            <span className="rounded-full bg-amber-500/20 px-2 py-0.5 text-[11px] text-amber-300">
              {pendingApproval.targetDomain}
            </span>
          </div>
          <div>
            <p className="text-[14px] font-semibold">{pendingApproval.label}</p>
            <p className="mt-0.5 font-mono text-[12px] opacity-75">{pendingApproval.refUri}</p>
            <p className="mt-1 text-[12px] opacity-70">Kapsam: {pendingApproval.scope}</p>
          </div>
          <GlassSlideToConfirm
            size="md"
            fillClassName="bg-emerald-600 text-white"
            pendingLabel="Doğrulanıyor"
            successLabel="Dolduruldu"
            onConfirm={() => onApproveFill(pendingApproval.id)}
          >
            Otomatik doldurmayı onayla
          </GlassSlideToConfirm>
          {onDismissApproval && (
            <button
              type="button"
              className="sheet-button h-9 rounded-full text-[13px] font-medium"
              onClick={() => onDismissApproval(pendingApproval.id)}
            >
              Reddet
            </button>
          )}
        </div>
      )}

      {grouped.length === 0 ? (
        <div className="rounded-2xl border border-[var(--line)] px-4 py-8 text-center text-[13px] opacity-70">
          Kayıtlı kasa referansı bulunmuyor.
        </div>
      ) : (
        grouped.map((group) => (
          <section key={group.category} className="flex flex-col gap-2.5">
            <h3 className="px-1 text-[12px] font-semibold tracking-wide uppercase opacity-65">{group.label}</h3>
            {group.entries.map((entry) => (
              <GlassCard key={entry.id} className="rounded-[22px] p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[14px] font-semibold">{entry.label}</p>
                    <p className="mt-0.5 truncate font-mono text-[12px] opacity-75">{entry.refUri}</p>
                  </div>
                  <span className="shrink-0 rounded-full bg-[var(--chip)] px-2.5 py-0.5 text-[11px] font-medium opacity-80">
                    {entry.requiresTouchId ? 'Touch ID' : 'İzinli'}
                  </span>
                </div>
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                  {entry.allowedDomains.map((domain) => (
                    <span
                      key={domain}
                      className="rounded-full border border-[var(--line)] px-2 py-0.5 text-[11px] opacity-75"
                    >
                      {domain}
                    </span>
                  ))}
                  {entry.lastUsedLabel && (
                    <span className="ml-auto text-[11px] opacity-55">Son: {entry.lastUsedLabel}</span>
                  )}
                </div>
              </GlassCard>
            ))}
          </section>
        ))
      )}
    </div>
  )
}

export default VaultPanel
