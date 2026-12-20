import { request } from './client'

export interface AuthMe {
  role: string
  subject: string
  user_id: number | null
}

export function getAuthMe(): Promise<AuthMe> {
  return request<AuthMe>('/api/auth/me')
}
