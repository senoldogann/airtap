/** One planner the Mac lists in `hello`: runnable when `reason` is null, otherwise shown greyed with it. */
export interface PlannerOption {
  id: string
  provider: string
  label: string
  detail: string
  model: string
  reason: string | null
}

/** One item, or null when it is malformed; the page is served by the same server that sends it. */
function parseOne(raw: unknown): PlannerOption | null {
  if (typeof raw !== 'object' || raw === null) return null
  const { id, provider, label, detail, model, reason } = raw as Record<string, unknown>
  if (typeof id !== 'string' || typeof provider !== 'string' || typeof label !== 'string') return null
  if (typeof detail !== 'string' || typeof model !== 'string') return null
  return { id, provider, label, detail, model, reason: typeof reason === 'string' ? reason : null }
}

/** `hello.planner_choices` (runnable) followed by `hello.planner_unavailable` (each with its reason). */
export function parsePlannerOptions(choices: unknown, unavailable: unknown): PlannerOption[] {
  const runnable = Array.isArray(choices) ? choices.map(parseOne) : []
  const missing = Array.isArray(unavailable) ? unavailable.map(parseOne) : []
  return [...runnable, ...missing].filter((o): o is PlannerOption => o !== null)
}

/** Providers in the order the Mac lists them, each once. */
export function plannerProviders(options: readonly PlannerOption[]): string[] {
  return options.reduce<string[]>((acc, o) => (acc.includes(o.provider) ? acc : [...acc, o.provider]), [])
}

/** The model part of a planner spec ("codex-cli:gpt-6.1-terra" -> "gpt-6.1-terra"). */
export function specModel(spec: string): string {
  const at = spec.indexOf(':')
  return at === -1 ? spec : spec.slice(at + 1)
}
