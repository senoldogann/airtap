import { useEffect, useRef } from 'react'
import { Mic01Icon } from '@hugeicons/core-free-icons'
import { HugeiconsIcon } from '@hugeicons/react'

import type { CapturePhase } from '../lib/voiceCapture'

/** One gesture owns the mic until it releases or is cancelled. Losing capture never submits. */
export function VoiceButton({ phase, partial, disabled, onPress, onRelease, onCancel }: {
  phase: CapturePhase
  partial: string
  disabled: boolean
  onPress: () => void
  onRelease: () => void
  onCancel: () => void
}) {
  const owner = useRef<number | ' ' | 'Enter' | 'assistive' | null>(null)
  const cancel = useRef(onCancel)
  cancel.current = onCancel
  const finish = (action: () => void) => {
    if (owner.current === null) return
    owner.current = null
    action()
  }
  useEffect(() => {
    const discard = () => {
      if (owner.current !== null) {
        owner.current = null
        cancel.current()
      }
    }
    const hidden = () => { if (document.hidden) discard() }
    window.addEventListener('blur', discard)
    document.addEventListener('visibilitychange', hidden)
    return () => {
      window.removeEventListener('blur', discard)
      document.removeEventListener('visibilitychange', hidden)
      discard()
    }
  }, [])
  useEffect(() => {
    if (phase === 'idle') owner.current = null
  }, [phase])
  const active = owner.current !== null && phase !== 'idle'
  const toggleLabel = owner.current === 'assistive' && active
  return (
    <button
      type="button"
      aria-label={toggleLabel ? 'Konuşmayı bitir ve gönder' : active ? 'Bırakınca gönderilir' : 'Basılı tut ve konuş'}
      aria-pressed={active}
      aria-describedby="voice-hint"
      disabled={disabled || (phase === 'finishing' && owner.current === null)}
      className="mic-button"
      data-phase={phase}
      onPointerDown={(e) => {
        if (e.button !== 0 || !e.isPrimary || owner.current !== null) return
        e.preventDefault()
        e.currentTarget.setPointerCapture(e.pointerId)
        owner.current = e.pointerId
        onPress()
      }}
      onPointerUp={e => { if (e.pointerId === owner.current) finish(onRelease) }}
      onPointerCancel={e => { if (e.pointerId === owner.current) finish(onCancel) }}
      onLostPointerCapture={e => { if (e.pointerId === owner.current) finish(onCancel) }}
      onKeyDown={e => {
        if (e.key === 'Escape' && owner.current !== null) {
          e.preventDefault()
          finish(onCancel)
        } else if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault()
          if (!e.repeat && owner.current === null) {
            owner.current = e.key
            onPress()
          }
        }
      }}
      onKeyUp={e => {
        if (e.key !== ' ' && e.key !== 'Enter') return
        e.preventDefault()
        if (owner.current === e.key) finish(onRelease)
      }}
      onClick={e => {
        // VoiceOver activation can produce a click without any preceding pointer or key.
        if (e.detail !== 0 || ('pointerType' in e.nativeEvent && e.nativeEvent.pointerType)) return
        if (owner.current === 'assistive') finish(onRelease)
        else if (owner.current === null && phase === 'idle') {
          owner.current = 'assistive'
          onPress()
        }
      }}
      onBlur={() => { if (typeof owner.current === 'string') finish(onCancel) }}
      onContextMenu={e => e.preventDefault()}
    >
      {phase === 'listening' ? (
        <span key={partial} className="voice-meter" data-transcript={partial ? '' : undefined} aria-hidden="true"><i /><i /><i /></span>
      ) : <HugeiconsIcon icon={Mic01Icon} className="size-5" strokeWidth={2} />}
    </button>
  )
}

/** Announce phase transitions, not every partial word or measured audio sample. */
export function VoiceFeedback({ phase, error }: { phase: CapturePhase; error: string }) {
  const message = phase === 'starting' ? 'Mikrofon açılıyor…'
    : phase === 'listening' ? 'Dinleniyor'
    : phase === 'finishing' ? 'Sesli komut hazırlanıyor…' : error
  return <>
    <span id="voice-hint" className="sr-only">Sesli komut ajana gider. Boşluk tuşunu basılı tutup konuş; iptal için Esc.</span>
    <div className="voice-feedback" data-phase={phase} role="status" aria-atomic="true">{message}</div>
  </>
}
