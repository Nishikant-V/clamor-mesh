import { Fragment, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { authHeaders, getApiBase, notifyUnauthorized } from '../api/client'
import { useConversation } from '../hooks/useConversation'
import { MESSAGE_MAX } from '../types/message'
import type { PortalMessage } from '../types/message'
import { parseServerTime } from '../utils/serverTime'

interface Props {
  userId: number
  active?: boolean
  compact?: boolean
  composeText?: string | null
}

function formatTime(iso: string): string {
  const ms = parseServerTime(iso)
  if (ms == null) return ''
  return new Date(ms).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}

function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  const whole = Math.floor(seconds)
  const minutes = Math.floor(whole / 60)
  return `${minutes}:${String(whole % 60).padStart(2, '0')}`
}

function formatDayLabel(iso: string): string {
  const ms = parseServerTime(iso)
  if (ms == null) return ''
  const date = new Date(ms)
  const today = new Date()
  const yesterday = new Date(today)
  yesterday.setDate(today.getDate() - 1)
  if (date.toDateString() === today.toDateString()) return 'Today'
  if (date.toDateString() === yesterday.toDateString()) return 'Yesterday'
  return date.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
}

function dayKey(iso: string): string {
  const ms = parseServerTime(iso)
  return ms == null ? '' : new Date(ms).toDateString()
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message.trim() ? err.message.trim() : fallback
}

export default function ChatThread({ userId, active = true, compact = false, composeText = null }: Props) {
  const { messages, loading, sending, sendingVoice, error, send, retry, sendVoice } = useConversation(
    userId,
    active,
  )
  const [draft, setDraft] = useState('')
  const [recording, setRecording] = useState(false)
  const [recordSeconds, setRecordSeconds] = useState(0)
  const [voice, setVoice] = useState<{ blob: Blob; url: string; durationMs: number } | null>(null)
  const [meshFallback, setMeshFallback] = useState(false)
  const [localError, setLocalError] = useState<string | null>(null)
  const scroller = useRef<HTMLDivElement>(null)
  const nearBottomRef = useRef(true)
  const lastUserIdRef = useRef<number | null>(null)
  const typed = useRef<string | null>(null)
  const recorder = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const recordStartedAt = useRef(0)
  const chunks = useRef<Blob[]>([])
  const cancelled = useRef(false)
  const voiceUrlRef = useRef<string | null>(null)

  useEffect(() => {
    if (!composeText) {
      if (typed.current) {
        typed.current = null
        setDraft('')
      }
      return
    }
    if (typed.current === composeText) return
    typed.current = composeText
    let index = 0
    const step = Math.max(1, Math.ceil(composeText.length / 36))
    setDraft('')
    const timer = window.setInterval(() => {
      index = Math.min(composeText.length, index + step)
      setDraft(composeText.slice(0, index))
      if (index >= composeText.length) window.clearInterval(timer)
    }, 28)
    return () => window.clearInterval(timer)
  }, [composeText])

  useEffect(() => {
    const el = scroller.current
    if (!el) return
    const userChanged = lastUserIdRef.current !== userId
    lastUserIdRef.current = userId
    if (userChanged || nearBottomRef.current) {
      el.scrollTop = el.scrollHeight
      nearBottomRef.current = true
    }
  }, [messages, userId])

  useEffect(() => {
    if (!recording) return
    const update = () => setRecordSeconds((Date.now() - recordStartedAt.current) / 1000)
    update()
    const timer = window.setInterval(update, 200)
    return () => window.clearInterval(timer)
  }, [recording])

  useEffect(() => {
    return () => {
      cancelled.current = true
      if (recorder.current?.state === 'recording') {
        try {
          recorder.current.stop()
        } catch {
          // Recorder already stopped.
        }
      }
      streamRef.current?.getTracks().forEach(track => track.stop())
      streamRef.current = null
      if (voiceUrlRef.current) URL.revokeObjectURL(voiceUrlRef.current)
    }
  }, [])

  function handleScroll() {
    const el = scroller.current
    if (!el) return
    nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const text = draft.trim()
    if (!text || text.length > MESSAGE_MAX || sending) return
    setDraft('')
    setLocalError(null)
    nearBottomRef.current = true
    try {
      await send(text)
    } catch {
      // The failed bubble stays in the thread with a Retry action.
    }
  }

  function discardVoice() {
    if (voiceUrlRef.current) {
      URL.revokeObjectURL(voiceUrlRef.current)
      voiceUrlRef.current = null
    }
    setVoice(null)
  }

  async function startRecording() {
    if (sendingVoice) return
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      setLocalError('Voice recording is not supported by this browser.')
      return
    }
    discardVoice()
    setLocalError(null)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      const preferred = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus'].find(MediaRecorder.isTypeSupported)
      // 24 kbps Opus keeps a 6-second clip around 18 KB, small enough for the
      // chunked ESP-NOW offline fallback (255 × 240 B limit) without the server
      // ever needing to reject a normal HTTP upload.
      const options = { audioBitsPerSecond: 24000, ...(preferred ? { mimeType: preferred } : {}) }
      const mediaRecorder = new MediaRecorder(stream, options)
      chunks.current = []
      cancelled.current = false
      recordStartedAt.current = Date.now()
      mediaRecorder.ondataavailable = event => {
        if (event.data.size) chunks.current.push(event.data)
      }
      mediaRecorder.onstop = () => {
        stream.getTracks().forEach(track => track.stop())
        if (streamRef.current === stream) streamRef.current = null
        const blob = new Blob(chunks.current, { type: mediaRecorder.mimeType || 'audio/webm' })
        if (!cancelled.current && blob.size) {
          const url = URL.createObjectURL(blob)
          voiceUrlRef.current = url
          setVoice({ blob, url, durationMs: Date.now() - recordStartedAt.current })
        }
        setRecording(false)
        recorder.current = null
      }
      recorder.current = mediaRecorder
      mediaRecorder.start()
      setRecording(true)
    } catch (err) {
      streamRef.current?.getTracks().forEach(track => track.stop())
      streamRef.current = null
      const denied = err instanceof DOMException && (err.name === 'NotAllowedError' || err.name === 'SecurityError')
      setLocalError(denied ? 'Microphone access was denied.' : errorMessage(err, 'Could not start recording.'))
      setRecording(false)
    }
  }

  function stopRecording() {
    if (recorder.current?.state === 'recording') recorder.current.stop()
  }

  function cancelRecording() {
    cancelled.current = true
    chunks.current = []
    if (recorder.current?.state === 'recording') recorder.current.stop()
    else setRecording(false)
  }

  function handleMicClick() {
    if (sendingVoice) return
    if (recording) {
      stopRecording()
      return
    }
    void startRecording()
  }

  async function uploadVoice() {
    if (!voice || sendingVoice) return
    setLocalError(null)
    try {
      await sendVoice(voice.blob, voice.durationMs, meshFallback ? 'mesh' : 'http')
      discardVoice()
    } catch (err) {
      // Keep the local recording available to retry.
      setLocalError(errorMessage(err, 'Failed to send voice message'))
    }
  }

  const micLabel = recording
    ? 'Stop recording'
    : voice
      ? 'Record a new voice message'
      : 'Record voice message'
  const shownError = localError || error

  let previousDay = ''

  return (
    <div className={`chat-thread ${compact ? 'compact' : ''}`}>
      <div
        className="chat-scroll"
        ref={scroller}
        role="log"
        aria-live="polite"
        aria-relevant="additions"
        aria-label="Conversation messages"
        onScroll={handleScroll}
      >
        {loading && messages.length === 0 && <p className="chat-muted">Loading messages…</p>}
        {!loading && messages.length === 0 && (
          <p className="chat-message-empty">No messages yet. Send a downlink to this user.</p>
        )}
        {messages.map(message => {
          const key = dayKey(message.created_at)
          const showDay = key !== '' && key !== previousDay
          if (showDay) previousDay = key
          return (
            <Fragment key={message.id}>
              {showDay && (
                <div className="chat-day" role="separator">
                  {formatDayLabel(message.created_at)}
                </div>
              )}
              <Bubble message={message} conversationUserId={userId} onRetry={retry} busy={sending} />
            </Fragment>
          )
        })}
      </div>
      {shownError && (
        <p className="chat-error" role="alert">
          {shownError}
        </p>
      )}
      <form className="chat-composer" onSubmit={handleSubmit}>
        {recording ? (
          <div className="voice-preview recording" role="status" aria-live="polite">
            <span className="recording-pulse" aria-hidden />
            <div className="voice-preview-copy">
              <strong>Recording voice message</strong>
              <span>{formatDuration(recordSeconds)} · Stop when finished</span>
            </div>
            <div className="voice-preview-actions">
              <button type="button" className="voice-stop-btn" onClick={stopRecording}>
                Stop
              </button>
              <button type="button" className="text-btn" onClick={cancelRecording}>
                Cancel
              </button>
            </div>
          </div>
        ) : voice ? (
          <div className="voice-preview">
            <div className="voice-preview-head">
              <strong>Voice message ready</strong>
              <span>{formatDuration(voice.durationMs / 1000)}</span>
            </div>
            <AudioPlayer
              src={voice.url}
              durationMs={voice.durationMs}
              ariaLabel="Recorded voice message preview"
            />
            <div className="voice-preview-actions">
              <button
                type="button"
                className="voice-send-btn"
                onClick={() => void uploadVoice()}
                disabled={sendingVoice}
              >
                {sendingVoice ? 'Sending…' : 'Send voice'}
              </button>
              <button type="button" className="text-btn" onClick={discardVoice} disabled={sendingVoice}>
                Discard
              </button>
            </div>
          </div>
        ) : null}

        <div className="composer-row">
          <button
            type="button"
            className={`composer-icon-btn mic-btn ${recording ? 'recording' : ''}`}
            onClick={handleMicClick}
            aria-label={micLabel}
            title={micLabel}
            disabled={sendingVoice}
          >
            <MicIcon />
          </button>
          <textarea
            data-chat-input
            value={draft}
            onChange={event => setDraft(event.target.value.slice(0, MESSAGE_MAX))}
            placeholder={voice ? 'Add a note or send your recording…' : 'Write a message…'}
            rows={1}
            maxLength={MESSAGE_MAX}
            aria-label="Message text"
            disabled={recording}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault()
                void handleSubmit(event)
              }
            }}
          />
          <button
            type="submit"
            className="composer-send-btn"
            disabled={!draft.trim() || sending || recording || draft.length > MESSAGE_MAX}
          >
            <SendIcon />
            <span>{sending ? 'Sending…' : 'Send'}</span>
          </button>
        </div>
        <div className="composer-footer">
          <span className={`char-count ${draft.length >= MESSAGE_MAX ? 'over' : ''}`}>
            {draft.length}/{MESSAGE_MAX}
          </span>
          <label
            className="voice-fallback"
            title="Send audio as compressed ESP-NOW chunks when the civilian cannot reach the portal server over HTTP"
          >
            <input
              type="checkbox"
              checked={meshFallback}
              onChange={event => setMeshFallback(event.target.checked)}
              disabled={sendingVoice || recording}
            />
            Offline mesh
          </label>
        </div>
      </form>
    </div>
  )
}

type DeliveryInfo = { label: string; tone: 'pending' | 'sent' | 'delivered' | 'failed' }

function deliveryInfo(message: PortalMessage): DeliveryInfo | null {
  if (message.clientState === 'sending') return { label: 'Sending…', tone: 'pending' }
  if (message.clientState === 'failed') return { label: 'Failed', tone: 'failed' }
  const status = (message.status || '').toLowerCase()
  if (!status) return null
  if (status === 'pending') return { label: 'Pending', tone: 'pending' }
  if (status === 'sent') return { label: 'Sent', tone: 'sent' }
  if (status === 'delivered' || status === 'received') return { label: 'Delivered', tone: 'delivered' }
  if (status === 'failed' || status === 'error') return { label: 'Failed', tone: 'failed' }
  return { label: status.charAt(0).toUpperCase() + status.slice(1), tone: 'pending' }
}

function Bubble({
  message,
  conversationUserId,
  onRetry,
  busy,
}: {
  message: PortalMessage
  conversationUserId: number
  onRetry: (localId: number) => Promise<void>
  busy: boolean
}) {
  const outgoing = message.direction === 'downlink'
  const failed = message.clientState === 'failed'
  const sending = message.clientState === 'sending'
  const info = outgoing ? deliveryInfo(message) : null
  return (
    <div
      className={`chat-bubble ${outgoing ? 'out' : 'in'} ${failed ? 'failed' : ''} ${sending ? 'sending' : ''}`}
      data-message-id={message.id}
    >
      {message.audio && message.audio.size_bytes > 0 ? (
        <VoicePlayer
          messageId={message.id}
          userId={message.user_id ?? conversationUserId}
          durationMs={message.audio.duration_ms}
        />
      ) : (
        <p>{message.text}</p>
      )}
      <div className="bubble-meta">
        <span>
          {outgoing ? message.sender || 'Portal' : message.sender || 'Civilian'}
          {message.created_at ? ` · ${formatTime(message.created_at)}` : ''}
        </span>
        {info && (
          <span className={`bubble-status ${info.tone}`}>
            <span className="bubble-status-glyph" aria-hidden>
              {info.tone === 'delivered' ? '✓' : info.tone === 'failed' ? '!' : '•'}
            </span>
            {info.label}
          </span>
        )}
      </div>
      {failed && (
        <div className="bubble-failed-actions">
          <span title={message.clientError}>{message.clientError || 'Not delivered'}</span>
          <button
            type="button"
            onClick={() => {
              void onRetry(message.id).catch(() => {})
            }}
            disabled={busy}
          >
            Retry
          </button>
        </div>
      )}
    </div>
  )
}

function MicIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 18 18" fill="none" aria-hidden>
      <rect x="6" y="2.2" width="6" height="8.6" rx="3" stroke="currentColor" strokeWidth="1.5" />
      <path d="M3.8 8.6a5.2 5.2 0 0 0 10.4 0M9 13.8v2M6.4 15.8h5.2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

function SendIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden>
      <path d="M2.2 8 13.8 2.3 11.4 13.7 8.1 9.6 2.2 8Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
      <path d="M8.1 9.6 13.8 2.3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

function PlayIcon({ paused }: { paused: boolean }) {
  return paused ? (
    <svg width="13" height="13" viewBox="0 0 14 14" fill="currentColor" aria-hidden>
      <path d="M4 2.2v9.6a.6.6 0 0 0 .9.5l7-4.8a.6.6 0 0 0 0-1l-7-4.8a.6.6 0 0 0-.9.5Z" />
    </svg>
  ) : (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden>
      <rect x="2" y="2" width="3" height="8" rx=".7" />
      <rect x="7" y="2" width="3" height="8" rx=".7" />
    </svg>
  )
}

function AudioPlayer({
  src,
  durationMs,
  ariaLabel,
}: {
  src: string
  durationMs?: number | null
  ariaLabel: string
}) {
  const audioRef = useRef<HTMLAudioElement>(null)
  const metaDuration = durationMs != null && durationMs > 0 ? durationMs / 1000 : 0
  const [playing, setPlaying] = useState(false)
  const [current, setCurrent] = useState(0)
  const [duration, setDuration] = useState(metaDuration)
  const [unavailable, setUnavailable] = useState(false)

  useEffect(() => {
    const audio = audioRef.current
    setPlaying(false)
    setCurrent(0)
    setDuration(metaDuration)
    setUnavailable(false)
    if (audio) {
      audio.pause()
      audio.currentTime = 0
      audio.load()
    }
  }, [src, metaDuration])

  if (unavailable) {
    return (
      <div className="voice-player unavailable" role="status">
        Audio unavailable
      </div>
    )
  }

  const total = duration || metaDuration

  function toggle() {
    const audio = audioRef.current
    if (!audio) return
    if (audio.paused) {
      if (audio.ended || (total > 0 && audio.currentTime >= total - 0.05)) {
        audio.currentTime = 0
        setCurrent(0)
      }
      void audio.play().catch(() => setPlaying(false))
    } else {
      audio.pause()
    }
  }

  return (
    <div className={`voice-player ${playing ? 'playing' : ''}`}>
      <audio
        ref={audioRef}
        src={src}
        preload="metadata"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => {
          setPlaying(false)
          setCurrent(0)
        }}
        onTimeUpdate={event => setCurrent(event.currentTarget.currentTime)}
        onLoadedMetadata={event => {
          const next = event.currentTarget.duration
          if (Number.isFinite(next) && next > 0) setDuration(next)
        }}
        onError={() => setUnavailable(true)}
      />
      <button
        type="button"
        className="voice-play-btn"
        onClick={toggle}
        aria-label={playing ? `Pause ${ariaLabel}` : `Play ${ariaLabel}`}
      >
        <PlayIcon paused={!playing} />
      </button>
      <div className="voice-player-main">
        <input
          type="range"
          min="0"
          max={total > 0 ? total : 1}
          step="0.05"
          value={Math.min(current, total > 0 ? total : 1)}
          onChange={event => {
            const next = Number(event.target.value)
            setCurrent(next)
            if (audioRef.current) audioRef.current.currentTime = next
          }}
          aria-label={`${ariaLabel} progress`}
          aria-valuetext={`${formatDuration(current)} of ${formatDuration(total)}`}
        />
        <div className="voice-player-meta">
          <span>{formatDuration(current)}</span>
          <span>{formatDuration(total)}</span>
        </div>
      </div>
    </div>
  )
}

export function VoicePlayer({
  messageId,
  userId,
  durationMs,
}: {
  messageId: number
  userId?: number | null
  durationMs: number | null
}) {
  const requestKey = `${messageId}:${userId ?? ''}`
  const [result, setResult] = useState<{ key: string; src: string | null; failed: boolean } | null>(null)
  useEffect(() => {
    let active = true
    let objectUrl: string | null = null
    const controller = new AbortController()
    const key = `${messageId}:${userId ?? ''}`
    const query = userId != null ? `?user_id=${encodeURIComponent(String(userId))}` : ''
    const path = `/api/messages/${messageId}/audio${query}`
    async function loadAudio() {
      let base = ''
      try {
        base = await getApiBase()
      } catch {
        base = ''
      }
      if (!active) return
      try {
        const response = await fetch(`${base}${path}`, {
          headers: { ...authHeaders(), Accept: 'audio/*' },
          cache: 'no-store',
          signal: controller.signal,
        })
        if (response.status === 401) notifyUnauthorized()
        if (!response.ok) throw new Error(`Audio request failed (${response.status})`)
        const blob = await response.blob()
        if (!active) return
        objectUrl = URL.createObjectURL(blob)
        setResult({ key, src: objectUrl, failed: false })
      } catch {
        if (active && !controller.signal.aborted) setResult({ key, src: null, failed: true })
      }
    }
    void loadAudio()
    return () => {
      active = false
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [messageId, userId])
  const failed = result?.key === requestKey && result.failed
  const src = result?.key === requestKey ? result.src : null
  if (failed) {
    return (
      <div className="voice-player unavailable" role="status">
        Audio unavailable
      </div>
    )
  }
  if (!src) {
    return (
      <div className="voice-player loading" role="status">
        Loading audio…
      </div>
    )
  }
  return <AudioPlayer src={src} durationMs={durationMs} ariaLabel="Voice message" />
}
