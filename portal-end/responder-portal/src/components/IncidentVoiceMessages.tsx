import { useEffect, useState } from 'react'
import { listMessages } from '../api/messages'
import type { PortalMessage } from '../types/message'
import { formatClock } from '../utils/relativeTime'
import { VoicePlayer } from './ChatThread'

const POLL_MS = 4000

function sortOldestFirst(messages: PortalMessage[]): PortalMessage[] {
  return [...messages].sort(
    (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime(),
  )
}

function errorMessage(err: unknown): string {
  return err instanceof Error && err.message.trim() ? err.message.trim() : 'Could not load voice messages.'
}

export default function IncidentVoiceMessages({
  userId,
  incidentMsgId,
}: {
  userId: number
  incidentMsgId: number
}) {
  const [messages, setMessages] = useState<PortalMessage[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false

    async function load(initial: boolean) {
      if (initial) setLoading(true)
      try {
        // Scope to both the incident's person and its SOS msg_id so recordings
        // attached to another incident/person can never appear here.
        const rows = await listMessages({ userId, replyTo: incidentMsgId, limit: 100 })
        if (cancelled) return
        setMessages(
          sortOldestFirst(
            rows.filter(message => Boolean(message.audio && message.audio.size_bytes > 0)),
          ),
        )
        setError(null)
      } catch (err) {
        if (!cancelled) setError(errorMessage(err))
      } finally {
        if (!cancelled && initial) setLoading(false)
      }
    }

    void load(true)
    const tick = () => {
      if (document.visibilityState === 'hidden') return
      void load(false)
    }
    const timer = window.setInterval(tick, POLL_MS)
    const onVisibility = () => {
      if (document.visibilityState === 'visible') tick()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      cancelled = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [userId, incidentMsgId])

  return (
    <section className="detail-block incident-voice-block" aria-label="Voice messages for this report">
      <h4>Voice messages for this report</h4>
      {loading && messages.length === 0 ? (
        <p className="field-note">Loading voice messages…</p>
      ) : null}
      {error ? (
        <p className="field-note incident-voice-error" role="alert">
          Voice messages unavailable: {error}
        </p>
      ) : null}
      {!loading && messages.length === 0 && !error ? (
        <p className="field-note">No voice messages attached to this report yet.</p>
      ) : null}
      {messages.map(message => (
        <div key={message.id} className="incident-voice-row">
          <div className="incident-voice-meta">
            <strong>{message.sender?.trim() || 'Civilian'}</strong>
            {message.created_at ? <span>{formatClock(message.created_at)}</span> : null}
          </div>
          <VoicePlayer
            messageId={message.id}
            userId={message.user_id ?? userId}
            durationMs={message.audio?.duration_ms ?? null}
          />
        </div>
      ))}
    </section>
  )
}
