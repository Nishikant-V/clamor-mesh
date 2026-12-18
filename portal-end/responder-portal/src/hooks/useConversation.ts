import { useCallback, useEffect, useRef, useState } from 'react'
import { listMessages, retryMessage, sendMessage, sendVoiceMessage } from '../api/messages'
import type { PortalMessage } from '../types/message'

const cache = new Map<number, PortalMessage[]>()
const POLL_MS = 4000
let nextLocalId = -Date.now() * 1000

function sortAsc(messages: PortalMessage[]): PortalMessage[] {
  return [...messages].sort(
    (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime(),
  )
}

function mergeMessages(existing: PortalMessage[], incoming: PortalMessage[]): PortalMessage[] {
  const byId = new Map<number, PortalMessage>()
  for (const msg of existing) byId.set(msg.id, msg)
  for (const msg of incoming) byId.set(msg.id, msg)
  return sortAsc([...byId.values()])
}

function sameMessage(a: PortalMessage, b: PortalMessage): boolean {
  return (
    a.id === b.id &&
    a.msg_id === b.msg_id &&
    a.direction === b.direction &&
    a.status === b.status &&
    a.text === b.text &&
    a.created_at === b.created_at &&
    a.clientState === b.clientState &&
    a.clientError === b.clientError &&
    (a.audio?.size_bytes ?? null) === (b.audio?.size_bytes ?? null) &&
    (a.audio?.duration_ms ?? null) === (b.audio?.duration_ms ?? null)
  )
}

function sameMessages(a: PortalMessage[], b: PortalMessage[]): boolean {
  return a.length === b.length && a.every((message, index) => sameMessage(message, b[index]))
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message.trim() ? err.message.trim() : fallback
}

export function useConversation(userId: number | null, active: boolean) {
  const [messages, setMessages] = useState<PortalMessage[]>(() =>
    userId != null ? cache.get(userId) ?? [] : [],
  )
  const [loading, setLoading] = useState(false)
  const [sending, setSending] = useState(false)
  const [sendingVoice, setSendingVoice] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const userIdRef = useRef(userId)
  userIdRef.current = userId
  const sendingRef = useRef(false)
  const sendingVoiceRef = useRef(false)

  const commit = useCallback((id: number, updater: (current: PortalMessage[]) => PortalMessage[]) => {
    const next = updater(cache.get(id) ?? [])
    cache.set(id, next)
    if (userIdRef.current === id) setMessages(next)
  }, [])

  const refresh = useCallback(async (id: number, silent = false) => {
    if (!silent) setLoading(true)
    setError(null)
    try {
      const remote = await listMessages({ userId: id, limit: 100 })
      const cached = cache.get(id) ?? []
      // Keep optimistic/bounced local messages until their send request resolves
      // so a background poll cannot make a pending bubble disappear.
      const localOnly = cached.filter(message => message.id < 0)
      const next = sortAsc([...remote, ...localOnly])
      // Polling every few seconds should not re-render the thread when nothing
      // changed, so keep the existing array (and bubble references) on no-op.
      if (sameMessages(cached, next)) return
      cache.set(id, next)
      if (userIdRef.current === id) setMessages(next)
    } catch (err) {
      if (userIdRef.current === id) {
        setError(errorMessage(err, 'Failed to load messages'))
      }
    } finally {
      if (!silent && userIdRef.current === id) setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (userId == null || !active) return
    setMessages(cache.get(userId) ?? [])
    void refresh(userId, cache.has(userId))

    const tick = () => {
      if (document.visibilityState === 'hidden') return
      void refresh(userId, true)
    }
    const timer = window.setInterval(tick, POLL_MS)
    const onVisibility = () => {
      if (document.visibilityState === 'visible') tick()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [userId, active, refresh])

  const send = useCallback(
    async (text: string) => {
      if (userId == null || sendingRef.current) return
      const trimmed = text.trim()
      if (!trimmed) return
      sendingRef.current = true
      setSending(true)
      setError(null)
      const optimistic: PortalMessage = {
        id: nextLocalId--,
        msg_id: null,
        direction: 'downlink',
        user_id: userId,
        reply_to: 0,
        target_node: null,
        path: null,
        sender: 'Portal',
        text: trimmed,
        status: 'pending',
        created_at: new Date().toISOString(),
        audio: null,
        clientState: 'sending',
      }
      commit(userId, current => sortAsc([...current, optimistic]))
      try {
        const saved = await sendMessage({ user_id: userId, text: trimmed })
        commit(userId, current =>
          mergeMessages(
            current.filter(message => message.id !== optimistic.id),
            [saved],
          ),
        )
      } catch (err) {
        const reason = errorMessage(err, 'Failed to send')
        commit(userId, current =>
          current.map(message =>
            message.id === optimistic.id
              ? { ...message, clientState: 'failed', clientError: reason }
              : message,
          ),
        )
        if (userIdRef.current === userId) setError(reason)
        throw err
      } finally {
        sendingRef.current = false
        setSending(false)
      }
    },
    [commit, userId],
  )

  const retry = useCallback(
    async (messageId: number) => {
      if (userId == null || sendingRef.current) return
      const existing = (cache.get(userId) ?? []).find(message => message.id === messageId)
      if (!existing) return

      if (messageId < 0) {
        const trimmed = existing.text.trim()
        if (!trimmed) return
        sendingRef.current = true
        setSending(true)
        setError(null)
        commit(userId, current =>
          current.map(message =>
            message.id === messageId
              ? { ...message, clientState: 'sending', clientError: undefined }
              : message,
          ),
        )
        try {
          const saved = await sendMessage({ user_id: userId, text: trimmed })
          commit(userId, current =>
            mergeMessages(
              current.filter(message => message.id !== messageId),
              [saved],
            ),
          )
        } catch (err) {
          const reason = errorMessage(err, 'Failed to send')
          commit(userId, current =>
            current.map(message =>
              message.id === messageId
                ? { ...message, clientState: 'failed', clientError: reason }
                : message,
            ),
          )
          if (userIdRef.current === userId) setError(reason)
          throw err
        } finally {
          sendingRef.current = false
          setSending(false)
        }
        return
      }

      // Server-side delivery failure: retry the persisted message safely.
      if ((existing.status || '').toLowerCase() !== 'failed') return
      sendingRef.current = true
      setSending(true)
      setError(null)
      commit(userId, current =>
        current.map(message =>
          message.id === messageId
            ? { ...message, status: 'pending', clientState: 'sending', clientError: undefined }
            : message,
        ),
      )
      try {
        const saved = await retryMessage(messageId)
        commit(userId, current => mergeMessages(current, [saved]))
      } catch (err) {
        const reason = errorMessage(err, 'Failed to retry message')
        commit(userId, current =>
          current.map(message =>
            message.id === messageId
              ? { ...message, status: 'failed', clientState: undefined, clientError: reason }
              : message,
          ),
        )
        if (userIdRef.current === userId) setError(reason)
        throw err
      } finally {
        sendingRef.current = false
        setSending(false)
      }
    },
    [commit, userId],
  )

  const sendVoice = useCallback(
    async (audio: Blob, durationMs: number, transport: 'http' | 'mesh' = 'http') => {
      if (userId == null || !audio.size || sendingVoiceRef.current) return
      sendingVoiceRef.current = true
      setSendingVoice(true)
      setError(null)
      try {
        const saved = await sendVoiceMessage({ user_id: userId, audio, duration_ms: durationMs, transport })
        commit(userId, current => mergeMessages(current, [saved]))
      } catch (err) {
        const reason = errorMessage(err, 'Failed to send voice message')
        if (userIdRef.current === userId) setError(reason)
        throw err
      } finally {
        sendingVoiceRef.current = false
        setSendingVoice(false)
      }
    },
    [commit, userId],
  )

  return {
    messages,
    loading,
    sending,
    sendingVoice,
    error,
    send,
    retry,
    sendVoice,
    refresh: () => (userId != null ? refresh(userId) : Promise.resolve()),
  }
}
