import type { PortalMessage } from '../types/message'
import { ensureUtcIso } from '../utils/serverTime'
import { authHeaders, getApiBase, notifyUnauthorized, request } from './client'

function normalizeMessage(message: PortalMessage): PortalMessage {
  return {
    ...message,
    created_at: ensureUtcIso(message.created_at) ?? message.created_at,
  }
}

export function listMessages(opts?: {
  userId?: number
  direction?: string
  replyTo?: number
  limit?: number
}): Promise<PortalMessage[]> {
  const params = new URLSearchParams()
  if (opts?.userId != null) params.set('user_id', String(opts.userId))
  if (opts?.direction) params.set('direction', opts.direction)
  if (opts?.replyTo != null) params.set('reply_to', String(opts.replyTo))
  if (opts?.limit != null) params.set('limit', String(opts.limit))
  const query = params.toString()
  return request<PortalMessage[]>(`/api/messages${query ? `?${query}` : ''}`).then(messages =>
    messages.map(normalizeMessage),
  )
}

export function sendMessage(payload: {
  user_id: number
  text: string
  sender?: string
  reply_to?: number
}): Promise<PortalMessage> {
  return request<PortalMessage>('/api/messages/send', {
    method: 'POST',
    body: JSON.stringify({
      user_id: payload.user_id,
      text: payload.text,
      sender: payload.sender ?? 'Portal',
      ...(payload.reply_to != null ? { reply_to: payload.reply_to } : {}),
    }),
  }).then(normalizeMessage)
}

export async function sendVoiceMessage(payload: {
  user_id: number
  audio: Blob
  duration_ms: number
  sender?: string
  reply_to?: number
  transport?: 'http' | 'mesh'
}): Promise<PortalMessage> {
  const params = new URLSearchParams({
    user_id: String(payload.user_id),
    direction: 'downlink',
    sender: payload.sender ?? 'Portal',
    duration_ms: String(Math.max(0, Math.round(payload.duration_ms))),
    transport: payload.transport ?? 'http',
  })
  if (payload.reply_to != null) params.set('reply_to', String(payload.reply_to))
  const base = await getApiBase()
  let response: Response
  try {
    response = await fetch(`${base}/api/messages/voice?${params}`, {
      method: 'POST',
      headers: {
        'Content-Type': payload.audio.type || 'audio/webm',
        Accept: 'application/json',
        ...authHeaders(),
      },
      body: payload.audio,
    })
  } catch {
    throw new Error('Cannot reach the portal server while uploading audio')
  }
  if (response.status === 401) notifyUnauthorized()
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: string } | null
    throw new Error(body?.detail || `Audio upload failed (${response.status})`)
  }
  return normalizeMessage(await response.json() as PortalMessage)
}

export interface PortalUser {
  user_id: number
  name: string
  phone: string
}

export function listUsers(): Promise<PortalUser[]> {
  return request('/api/users')
}
