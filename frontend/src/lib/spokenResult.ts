/**
 * On-device spoken result formatting & Web Speech API wrapper (PLAN.md Step C.11).
 *
 * Runs strictly on the phone client when `assistant_say` events arrive so it adds
 * 0 ms to the Mac action path.
 */

export type SpeechLang = 'tr-TR' | 'en-US'

export const TTS_STORAGE_KEY = 'airtap_tts_enabled'

const MAX_SPOKEN_CHARS = 140
const MIN_SENTENCE_CUT = 24

const TURKISH_CHARS_RE = /[çğıöşüÇĞİÖŞÜ]/
const TURKISH_WORDS_RE =
  /(?:^|[^\p{L}])(açılıyor|kapatılıyor|tamamlandı|durduruldu|onaylandı|reddedildi|kaydırılıyor|aciliyor|kapatiliyor|tamamlandi|onaylandi|kaydiriliyor|iptal|hata|hazır|hazir|tıklandı|yazıldı)(?:$|[^\p{L}])/iu

export function loadTtsEnabled(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(TTS_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

export function saveTtsEnabled(enabled: boolean): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(TTS_STORAGE_KEY, enabled ? '1' : '0')
  } catch {
    // Private mode: setting lasts for this page only.
  }
}

/**
 * Strips URLs, markdown syntax, and code blocks, collapses whitespace, and
 * truncates cleanly at a sentence boundary or <= 140 characters.
 */
export function formatSpokenResult(raw: string): string {
  if (!raw) return ''

  let text = raw
    // Remove fenced code blocks completely
    .replace(/```[\s\S]*?```/g, ' ')
    // Keep readable label from markdown links [label](url)
    .replace(/\[([^\]]+)\]\((?:https?:\/\/|mailto:)[^)]+\)/gi, '$1')
    // Strip bare URLs
    .replace(/https?:\/\/[^\s)\]>]+/gi, ' ')
    // Strip inline backticks while preserving short identifier text
    .replace(/`([^`]*)`/g, '$1')
    // Strip markdown formatting markers and heading/list prefixes
    .replace(/[*_~]+/g, '')
    .replace(/(^|\n)\s{0,3}(?:#{1,6}|>|[-+])\s+/g, ' ')
    // Collapse whitespace
    .replace(/\s+/g, ' ')
    .trim()

  // Must contain at least one letter or digit to be speakable
  if (!text || !/[\p{L}\p{N}]/u.test(text)) return ''

  if (text.length <= MAX_SPOKEN_CHARS) return text

  const slice = text.slice(0, MAX_SPOKEN_CHARS)

  // Prefer cutting cleanly at the last sentence boundary inside the budget
  let bestSentenceEnd = -1
  for (let i = slice.length - 1; i >= MIN_SENTENCE_CUT - 1; i--) {
    const ch = slice[i]
    if (ch === '.' || ch === '!' || ch === '?') {
      bestSentenceEnd = i + 1
      break
    }
  }
  if (bestSentenceEnd >= MIN_SENTENCE_CUT) {
    return slice.slice(0, bestSentenceEnd).trim()
  }

  // Fall back to cutting at the last word boundary
  const lastSpace = slice.lastIndexOf(' ')
  if (lastSpace >= MIN_SENTENCE_CUT) {
    return slice.slice(0, lastSpace).replace(/[,;:\-]+$/, '').trim()
  }

  return slice.trim()
}

/**
 * Picks Turkish (`tr-TR`) when Turkish characters or common Turkish status words
 * are present, otherwise defaults to English (`en-US`).
 */
export function detectSpeechLang(text: string): SpeechLang {
  if (TURKISH_CHARS_RE.test(text) || TURKISH_WORDS_RE.test(text)) {
    return 'tr-TR'
  }
  return 'en-US'
}

/**
 * Speaks a formatted short result via on-device `window.speechSynthesis`.
 * Cancels any in-flight utterance so back-to-back replies never queue up.
 */
export function speakOnDevice(text: string, enabled: boolean): boolean {
  if (!enabled) return false
  if (typeof window === 'undefined') return false
  const synth = window.speechSynthesis
  if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return false

  const formatted = formatSpokenResult(text)
  if (!formatted) return false

  try {
    synth.cancel()
    const utterance = new SpeechSynthesisUtterance(formatted)
    utterance.lang = detectSpeechLang(formatted)
    utterance.rate = 1.05
    synth.speak(utterance)
    return true
  } catch {
    return false
  }
}

/**
 * Immediately cancels any active on-device TTS playback (called on PTT start / Stop).
 */
export function stopSpeakingOnDevice(): void {
  if (typeof window === 'undefined') return
  const synth = window.speechSynthesis
  if (!synth) return
  try {
    synth.cancel()
  } catch {
    // ignore
  }
}
