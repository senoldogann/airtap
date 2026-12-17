import { GlassSlideToConfirm, GlassStyles } from '@/components/liquid-glass'

export type ApprovalSheetProps = {
  title: string
  detail: string
  remainS: number
  onRespond: (approved: boolean) => void
}

/**
 * Risk-2 approval: slide to confirm, tap to cancel. Loaded on its own so the glass engine it
 * needs stays out of the phone's first load.
 */
export default function ApprovalSheet({ title, detail, remainS, onRespond }: ApprovalSheetProps) {
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/45 p-3 pb-[max(14px,env(safe-area-inset-bottom))] backdrop-blur-sm sm:items-center">
      <GlassStyles />
      <div className="sheet flex w-full max-w-[420px] flex-col gap-4 p-5">
        <div className="flex items-center justify-between text-[12px] font-medium opacity-70">
          <span>Onay gerekiyor</span>
          <span className="tabular-nums">{remainS} sn</span>
        </div>
        <h2 className="text-[20px] leading-snug font-semibold tracking-tight">{title}</h2>
        <p className="text-[14px] leading-relaxed break-words opacity-80">{detail}</p>
        <GlassSlideToConfirm
          size="md"
          fillClassName="bg-red-600 text-white"
          pendingLabel="Onaylanıyor"
          successLabel="Onaylandı"
          onConfirm={() => onRespond(true)}
        >
          Onaylamak için kaydır
        </GlassSlideToConfirm>
        <button type="button" className="sheet-button h-11 text-[15px] font-semibold" onClick={() => onRespond(false)}>
          İptal
        </button>
      </div>
    </div>
  )
}
