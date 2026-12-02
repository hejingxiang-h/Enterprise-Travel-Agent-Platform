export interface UserSummary {
  id: string
  displayName: string
}

export interface TenantSummary {
  id: string
  displayName: string
}

export type LoginStatus = 'unknown' | 'signed-out' | 'signed-in'
