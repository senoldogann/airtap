import { useEffect, useRef, useState } from 'react'

/**
 * A live keyboard for direct control: every keystroke goes to the Mac as it is typed.
 *
 * iOS Safari only opens its keyboard when a real text field is tapped, so a transparent textarea
 * covers the label. Its `beforeinput` events carry what was typed (inputType insertText,
 * deleteContentBackward, insertLineBreak…); each is sent and cancelled, so the field never changes.
 * It always holds two invisible characters, so Backspace still fires when nothing looks typed.
 * A hardware keyboard's Cmd/Ctrl combinations and named keys come through `keydown`.
 */

const SENTINEL = '​​'

// Browser KeyboardEvent.key -> daemon key name.
const NAMED_KEYS: Record<string, string> = {
  Escape: 'escape',
  Tab: 'tab',
  Enter: 'return',
  Backspace: 'delete',
  Delete: 'forwarddelete',
  ArrowLeft: 'left',
  ArrowRight: 'right',
  ArrowUp: 'up',
  ArrowDown: 'down',
  Home: 'home',
  End: 'end',
  PageUp: 'pageup',
  PageDown: 'pagedown',
}

type Props = {
  sendText: (text: string) => void
  sendKeys: (keys: string[]) => void
}

export function LiveKeyboard({ sendText, sendKeys }: Props) {
  const ref = useRef<HTMLTextAreaElement | null>(null)
  const [focused, setFocused] = useState(false)
  const send = useRef({ sendText, sendKeys })
  useEffect(() => {
    send.current = { sendText, sendKeys }
  })

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const reset = () => {
      el.value = SENTINEL
      el.setSelectionRange(SENTINEL.length, SENTINEL.length)
    }
    reset()

    const onBeforeInput = (e: InputEvent) => {
      // Composition (dead keys, CJK) is sent whole on compositionend.
      if (e.isComposing || e.inputType === 'insertCompositionText') return
      e.preventDefault()
      const t = e.inputType
      if (t === 'insertText' || t === 'insertReplacementText') {
        const data = e.data ?? e.dataTransfer?.getData('text/plain') ?? ''
        if (data) send.current.sendText(data)
      } else if (t === 'insertFromPaste' || t === 'insertFromDrop') {
        const data = e.dataTransfer?.getData('text/plain') ?? e.data ?? ''
        if (data) send.current.sendText(data)
      } else if (t === 'insertLineBreak' || t === 'insertParagraph') {
        send.current.sendKeys(['return'])
      } else if (t === 'deleteContentBackward' || t === 'deleteWordBackward' || t === 'deleteSoftLineBackward') {
        send.current.sendKeys(t === 'deleteWordBackward' ? ['alt', 'delete'] : ['delete'])
      } else if (t === 'deleteContentForward') {
        send.current.sendKeys(['forwarddelete'])
      }
    }
    const onCompositionEnd = (e: CompositionEvent) => {
      if (e.data) send.current.sendText(e.data)
      reset()
    }
    const onKeyDown = (e: KeyboardEvent) => {
      // iOS software keys arrive as keyCode 229 and are handled by beforeinput.
      if (e.isComposing || e.keyCode === 229) return
      const mods: string[] = []
      if (e.metaKey) mods.push('cmd')
      if (e.ctrlKey) mods.push('ctrl')
      if (e.altKey && (e.metaKey || e.ctrlKey)) mods.push('alt')
      const named = NAMED_KEYS[e.key]
      if (mods.length > 0 && e.key.length === 1) {
        e.preventDefault()
        send.current.sendKeys([...mods, e.key.toLowerCase()])
      } else if (named && named !== 'delete' && named !== 'return') {
        // Backspace and Return also fire beforeinput; sending them here would double them.
        e.preventDefault()
        send.current.sendKeys([...mods, ...(e.shiftKey ? ['shift'] : []), named])
      }
    }
    const onInput = () => reset()

    el.addEventListener('beforeinput', onBeforeInput)
    el.addEventListener('compositionend', onCompositionEnd)
    el.addEventListener('keydown', onKeyDown)
    el.addEventListener('input', onInput)
    return () => {
      el.removeEventListener('beforeinput', onBeforeInput)
      el.removeEventListener('compositionend', onCompositionEnd)
      el.removeEventListener('keydown', onKeyDown)
      el.removeEventListener('input', onInput)
    }
  }, [])

  return (
    <div className="relative flex h-full min-w-0 flex-1 items-center">
      <span className="pointer-events-none truncate text-[15px] opacity-55">
        {focused ? 'Yaz — her tuş anında Mac’e gider' : 'Klavye için dokun'}
      </span>
      <textarea
        ref={ref}
        aria-label="Mac klavyesi"
        rows={1}
        autoCapitalize="off"
        autoCorrect="off"
        autoComplete="off"
        spellCheck={false}
        enterKeyHint="enter"
        onFocus={() => {
          setFocused(true)
          const el = ref.current
          if (el) el.setSelectionRange(el.value.length, el.value.length)
        }}
        onBlur={() => setFocused(false)}
        className="live-keyboard absolute inset-0 resize-none bg-transparent text-[16px]"
      />
    </div>
  )
}
