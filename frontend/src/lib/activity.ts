import type { StepItem } from '../hooks/useAirtap'

/** The steps of one run in the order they ran; the hook keeps every run's steps newest first. */
export function runSteps(steps: readonly StepItem[], run: number): StepItem[] {
  return steps.filter((s) => s.run === run).reverse()
}
