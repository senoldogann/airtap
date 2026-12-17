/** The pairing token in a pasted pairing link (`…/m?token=…`) or a bare token; '' when there is none. */
export function tokenFromPairingText(text: string): string {
  const trimmed = text.trim()
  if (/^https?:\/\//i.test(trimmed)) {
    return URL.canParse(trimmed) ? (new URL(trimmed).searchParams.get('token') ?? '') : ''
  }
  return /^[A-Za-z0-9_-]{8,}$/.test(trimmed) ? trimmed : ''
}
