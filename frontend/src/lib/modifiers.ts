// Sticky modifier keys on the phone's key bar, as Screens 5 and RustDesk have them: one tap arms a
// modifier for the next key, a quick second tap locks it until tapped again.

export type Modifier = 'ctrl' | 'alt' | 'shift' | 'cmd'
export type ModLevel = 'off' | 'once' | 'lock'
export type ModState = Readonly<Record<Modifier, ModLevel>>

/** In the order macOS shows them: ⌃ ⌥ ⇧ ⌘. */
export const MODIFIERS: ReadonlyArray<{ mod: Modifier; label: string }> = [
  { mod: 'ctrl', label: '⌃' },
  { mod: 'alt', label: '⌥' },
  { mod: 'shift', label: '⇧' },
  { mod: 'cmd', label: '⌘' },
]

export const NO_MODIFIERS: ModState = { ctrl: 'off', alt: 'off', shift: 'off', cmd: 'off' }

/** off → once; once → lock on a quick second tap, else off; lock → off. */
export function tapModifier(state: ModState, mod: Modifier, quickRepeat: boolean): ModState {
  const level = state[mod]
  const next: ModLevel = level === 'off' ? 'once' : level === 'once' && quickRepeat ? 'lock' : 'off'
  return { ...state, [mod]: next }
}

export function anyModifier(state: ModState): boolean {
  return MODIFIERS.some(({ mod }) => state[mod] !== 'off')
}

/** The keys with every active modifier in front (once each, whatever the keys already hold). */
export function withModifiers(state: ModState, keys: readonly string[]): string[] {
  const active = MODIFIERS.map(({ mod }) => mod).filter((mod) => state[mod] !== 'off' && !keys.includes(mod))
  return [...active, ...keys]
}

/** After a key went out: one-shot modifiers drop, locked ones stay. */
export function afterKey(state: ModState): ModState {
  const next = { ...state }
  for (const { mod } of MODIFIERS) if (next[mod] === 'once') next[mod] = 'off'
  return next
}

/** A typed character as a daemon key name, for sending it with modifiers (⌘ then "t" = ⌘T). */
export function charKey(ch: string): string {
  return ch === ' ' ? 'space' : ch.toLowerCase()
}
