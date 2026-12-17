import { GlassBadge, GlassSlideToConfirm, GlassStyles } from '@/components/liquid-glass'

import type { HandoffReason, HandoffRequestItem } from './types'

export type HandoffSheetProps = {
  request: HandoffRequestItem
  onComplete: (requestId: string) => unknown
  onCancel: (requestId: string) => void
}

const REASON_LABELS: Record<HandoffReason, string> = {
  cloudflare: 'Cloudflare',
  recaptcha: 'reCAPTCHA',
  two_factor: '2FA Onayı',
  manual_login: 'Oturum',
}

/**
 * iPhone Human Handoff sheet shown when an isolated browser task pauses on CAPTCHA,
 * Cloudflare, or 2FA verification. Uses a plain .sheet container (no glass-on-glass).
 */
export function HandoffSheet({ request, onComplete, onCancel }: HandoffSheetProps) {
  const badgeText = `${REASON_LABELS[request.reason]} · ${request.domain}`

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 p-3 pb-[max(14px,env(safe-area-inset-bottom))] backdrop-blur-sm sm:items-center">
      <GlassStyles />
      <div className="sheet flex w-full max-w-[420px] flex-col gap-4 rounded-[28px] p-5">
        <div className="flex items-center justify-between gap-2">
          <GlassBadge className="bg-amber-500 text-white">{badgeText}</GlassBadge>
          {typeof request.remainS === 'number' && (
            <span className="text-[12px] font-medium tabular-nums opacity-70">{request.remainS} sn</span>
          )}
        </div>

        <div className="flex flex-col gap-1.5">
          <h2 className="text-[19px] leading-snug font-semibold tracking-tight">{request.title}</h2>
          <p className="text-[14px] leading-relaxed break-words opacity-80">{request.instructions}</p>
        </div>

        <GlassSlideToConfirm
          size="md"
          fillClassName="bg-sky-600 text-white"
          pendingLabel="Devam ettiriliyor"
          successLabel="Devam ediyor"
          onConfirm={() => onComplete(request.id)}
        >
          Doğrulamayı tamamladım, devam et
        </GlassSlideToConfirm>

        <button
          type="button"
          className="sheet-button h-11 rounded-full text-[15px] font-semibold"
          onClick={() => onCancel(request.id)}
        >
          İptal
        </button>
      </div>
    </div>
  )
}

export default HandoffSheet
