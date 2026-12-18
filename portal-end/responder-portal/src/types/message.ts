export const MESSAGE_MAX = 400

export interface VoiceAttachment {
  content_type: string
  size_bytes: number
  duration_ms: number | null
}

export interface PortalMessage {
  id: number
  msg_id: number | null
  direction: 'uplink' | 'downlink' | string
  user_id: number | null
  reply_to: number
  target_node: number | null
  path: number[] | null
  sender: string
  text: string
  status: string
  created_at: string
  audio: VoiceAttachment | null
  /** Local-only delivery state for optimistic messages before the server responds. */
  clientState?: 'sending' | 'failed'
  clientError?: string
}

export interface ConversationSummary {
  userId: number
  userName?: string
  lastMessage?: PortalMessage
  messageCount: number
}
