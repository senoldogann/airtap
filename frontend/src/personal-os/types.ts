export type PersonalOSTab = 'scheduler' | 'vault' | 'memory' | 'agents'

export type ScheduledJobStatus = 'active' | 'paused' | 'running' | 'error'

export interface ScheduledJobItem {
  id: string
  title: string
  cadenceLabel: string
  nextRunLabel: string
  lastRunLabel?: string
  enabled: boolean
  status: ScheduledJobStatus
  agentRole: string
}

export type VaultCategory = 'login' | 'api_key' | 'payment_ref' | 'identity'

export interface VaultRefItem {
  id: string
  /** Opaque reference URI only (e.g. vault://github/token). Never raw secret values. */
  refUri: `vault://${string}`
  label: string
  category: VaultCategory
  allowedDomains: string[]
  requiresTouchId: boolean
  lastUsedLabel?: string
}

export interface VaultApprovalRequest {
  id: string
  refUri: `vault://${string}`
  label: string
  targetDomain: string
  scope: string
}

export type HandoffReason = 'cloudflare' | 'recaptcha' | 'two_factor' | 'manual_login'

export interface HandoffRequestItem {
  id: string
  domain: string
  reason: HandoffReason
  title: string
  instructions: string
  remainS?: number
}

export type MemoryLayer = 'episodic' | 'semantic' | 'skill'

export interface MemorySkillItem {
  id: string
  title: string
  summary: string
  layer: MemoryLayer
  verified: boolean
  /** Typical local deterministic replay speed in milliseconds (e.g. 18). */
  replaySpeedMs?: number
  tags: string[]
  updatedLabel: string
}

export type AgentLane = 'zero_model' | 'fast' | 'reasoning' | 'vision'

export interface AgentStatusItem {
  role: string
  displayName: string
  responsibility: string
  lane: AgentLane
  effectiveModel: string
  byomOverride?: string | null
  requiresVerifier: boolean
  activeTasks: number
}
