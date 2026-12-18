import { useEffect, useState } from 'react'

export interface ProfileState {
  /** The text stored on the Mac, or null until the server answered `profile_get`. */
  text: string | null
  maxChars: number
  /** Why the last save was refused; null when it was stored. */
  error: string | null
}

interface ProfileEditorProps {
  profile: ProfileState
  onLoad: () => void
  onSave: (text: string) => void
}

/**
 * Settings section where the owner writes about themselves. The text is stored on the Mac and leads every
 * planner prompt, so the agent can fill forms from it; the note says so before anything is saved.
 */
export function ProfileEditor({ profile, onLoad, onSave }: ProfileEditorProps) {
  const [draft, setDraft] = useState<string | null>(null)
  useEffect(onLoad, [onLoad])
  // A stored save comes back cleaned (outer spaces trimmed): show the stored text, not the draft.
  useEffect(() => setDraft(null), [profile.text])
  const stored = profile.text ?? ''
  const value = draft ?? stored
  const dirty = draft !== null && draft !== stored
  const status = profile.error ?? (profile.text === null ? 'Yükleniyor…' : dirty ? 'Kaydedilmedi' : 'Kaydedildi')

  return (
    <div className="flex flex-col gap-2" data-testid="profile-editor">
      <textarea
        aria-label="Hakkımda"
        className="profile-input min-h-32 w-full resize-y rounded-[12px] p-3 text-[16px] leading-snug"
        placeholder="Adın, işin, şirketin, tercihlerin… Ajan formları buradan doldurur."
        maxLength={profile.maxChars}
        value={value}
        disabled={profile.text === null}
        onChange={(e) => setDraft(e.target.value)}
      />
      <div className="flex items-center justify-between gap-3">
        <span className={`text-[12px] ${profile.error ? 'text-[#ff453a]' : 'opacity-60'}`} data-testid="profile-status">
          {status} · {value.length}/{profile.maxChars}
        </span>
        <button
          type="button"
          className="planner-row is-selected rounded-[12px] px-4 py-2 text-[14px] font-semibold"
          disabled={!dirty}
          onClick={() => onSave(value)}
        >
          Kaydet
        </button>
      </div>
      <p className="text-[12px] leading-snug opacity-60">
        Mac'te saklanır, git'e girmez. Her görevde seçili planlayıcının modeline gönderilir; şifre ve anahtar kabul edilmez.
      </p>
    </div>
  )
}
