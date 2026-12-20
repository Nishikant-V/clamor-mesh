import { useEffect, useRef, useState } from 'react'
import { sendMessage } from '../api/messages'
import { getGatewayStatus, listRecentPackets, type GatewayStatus, type PacketLogEntry } from '../api/nodes'
import { createReport } from '../api/reports'
import type { PortalLink } from '../hooks/useLivePortal'
import type { NetworkNode } from '../types/network'
import type { Theme } from '../utils/theme'
import AgentModeDock from './AgentModeDock'

type SosFeedback = {
  kind: 'loading' | 'success' | 'error'
  text: string
}

const RESPONDER_SOS_USER_ID = 65001

function pickTargetOrigin(nodes: NetworkNode[]): number {
  const validNode = (node: NetworkNode) => {
    const id = Number(node.id)
    return Number.isInteger(id) && id >= 1 && id <= 254
  }
  const online = nodes.find(node => node.status === 'ONLINE' && validNode(node))
  if (online) return Number(online.id)
  const any = nodes.find(validNode)
  return any ? Number(any.id) : 1
}

export default function Header({
  nodes,
  link = 'live',
  onSosCreated,
  agentMode = false,
  agentThought = '',
  onToggleAgentMode,
  theme = 'dark',
  onThemeChange,
}: {
  nodes: NetworkNode[]
  link?: PortalLink
  onSosCreated?: () => void
  agentMode?: boolean
  agentThought?: string
  onToggleAgentMode?: () => void
  theme?: Theme
  onThemeChange?: (theme: Theme) => void
}) {
  const onlineCount = nodes.filter(
    node => node.status === 'ONLINE'
  ).length

  const healthy = nodes.length > 0 && onlineCount === nodes.length
  const hasAny = nodes.length > 0

  const statusClass = !hasAny
    ? 'down'
    : healthy
      ? 'up'
      : 'degraded'

  const label = !hasAny
    ? 'No nodes'
    : `${onlineCount}/${nodes.length} nodes`

  const [sosLoading, setSosLoading] = useState(false)
  const [sosFeedback, setSosFeedback] = useState<SosFeedback | null>(null)
  const [gwOpen, setGwOpen] = useState(false)
  const [gwStatus, setGwStatus] = useState<GatewayStatus | null>(null)
  const [gwPackets, setGwPackets] = useState<PacketLogEntry[]>([])
  const submittingRef = useRef(false)

  useEffect(() => {
    if (!gwOpen) return
    let active = true
    const load = () => {
      void Promise.all([getGatewayStatus(), listRecentPackets(12)])
        .then(([status, packets]) => {
          if (!active) return
          setGwStatus(status)
          setGwPackets(packets)
        })
        .catch(() => {})
    }
    load()
    const timer = window.setInterval(load, 3000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [gwOpen])

  useEffect(() => {
    if (!sosFeedback || sosFeedback.kind === 'loading') return
    const timer = window.setTimeout(() => {
      setSosFeedback(null)
    }, 8000)
    return () => window.clearTimeout(timer)
  }, [sosFeedback])

  useEffect(() => {
    if (agentMode) setGwOpen(false)
  }, [agentMode])

  async function handleSosTrigger() {
    if (submittingRef.current || sosLoading) return
    submittingRef.current = true
    setSosLoading(true)
    setSosFeedback({ kind: 'loading', text: 'Sending SOS…' })

    const origin = pickTargetOrigin(nodes)
    try {
      const report = await createReport({
        user_id: RESPONDER_SOS_USER_ID,
        origin,
        path: [origin],
        category: 8,
        people: 1,
        location: 'Responder Center',
        message: 'SOS alert activated from Responder Center',
        status: 'received',
        name: 'Responder Center',
      })

      onSosCreated?.()

      let text = `SOS #${report.id} saved (${report.status ?? 'received'})`
      try {
        const downlink = await sendMessage({
          user_id: report.user_id,
          text: `SOS #${report.msg_id} activated from Responder Center.`,
          sender: 'Responder Center',
          reply_to: report.msg_id,
        })
        text =
          downlink.status === 'sent'
            ? `SOS #${report.id} sent to mesh (Node ${origin})`
            : `SOS #${report.id} saved (${report.status ?? 'received'}); mesh downlink ${downlink.status}`
      } catch (downlinkErr) {
        const reason =
          downlinkErr instanceof Error && downlinkErr.message.trim()
            ? downlinkErr.message.trim()
            : 'downlink failed'
        text = `SOS #${report.id} saved (${report.status ?? 'received'}); downlink error: ${reason}`
      }

      setSosFeedback({ kind: 'success', text })
    } catch (err) {
      const message =
        err instanceof Error && err.message.trim()
          ? err.message.trim()
          : 'Failed to send SOS'
      setSosFeedback({ kind: 'error', text: `SOS failed: ${message}` })
    } finally {
      submittingRef.current = false
      setSosLoading(false)
    }
  }

  return (
    <header className="portal-header">
      <div className="portal-brand">
        <h1>
          <span>CLAMOR</span> <span>MESH</span>
        </h1>
        <span className="portal-name">Responder Center</span>
      </div>

      <div className="header-status">
        {sosFeedback && (
          <span
            className={`sos-feedback ${sosFeedback.kind}`}
            role={sosFeedback.kind === 'error' ? 'alert' : 'status'}
            aria-live="polite"
          >
            {sosFeedback.text}
          </span>
        )}

        {link !== 'live' && (
          <span
            className={`node-status ${link === 'connecting' ? 'degraded' : 'down'
              }`}
          >
            <span className="status-dot" aria-hidden="true" />
            {link === 'connecting'
              ? 'Connecting'
              : 'Server unreachable'}
          </span>
        )}

        <button
          className={`node-status ${statusClass}`}
          type="button"
          onClick={() => setGwOpen(open => !open)}
          title="Toggle Gateway Monitor"
          aria-expanded={gwOpen}
          aria-haspopup="dialog"
        >
          <span className="status-dot" aria-hidden="true" />
          {label}
        </button>

        {onThemeChange ? (
          <div className="theme-switch" role="group" aria-label="Color theme">
            <button
              type="button"
              className={`theme-switch-option ${theme === 'light' ? 'active' : ''}`}
              aria-pressed={theme === 'light'}
              aria-label="Use light theme"
              title="Light theme"
              data-theme-option="light"
              onClick={() => onThemeChange('light')}
            >
              <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden>
                <circle cx="10" cy="10" r="3.6" stroke="currentColor" strokeWidth="1.7" />
                <path
                  d="M10 1.8v2.1M10 16.1v2.1M1.8 10h2.1M16.1 10h2.1M4.2 4.2l1.5 1.5M14.3 14.3l1.5 1.5M15.8 4.2l-1.5 1.5M5.7 14.3l-1.5 1.5"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <button
              type="button"
              className={`theme-switch-option ${theme === 'dark' ? 'active' : ''}`}
              aria-pressed={theme === 'dark'}
              aria-label="Use dark theme"
              title="Dark theme"
              data-theme-option="dark"
              onClick={() => onThemeChange('dark')}
            >
              <svg width="15" height="15" viewBox="0 0 20 20" fill="none" aria-hidden>
                <path
                  d="M16.7 12.3A7.2 7.2 0 0 1 7.7 3.3a7.3 7.3 0 1 0 9 9Z"
                  stroke="currentColor"
                  strokeWidth="1.7"
                  strokeLinejoin="round"
                />
              </svg>
            </button>
          </div>
        ) : null}

        {onToggleAgentMode ? (
          <AgentModeDock active={agentMode} thought={agentThought} onToggle={onToggleAgentMode} />
        ) : null}

        {gwOpen && (
          <div role="dialog" aria-label="Gateway Monitor" className="gateway-popover">
            <div className="gateway-head">
              <strong>Gateway #{gwStatus?.gateway_id ?? 0} Monitor</strong>
              <span className={`gateway-ble ${gwStatus?.ble_connected ? 'connected' : 'disconnected'}`}>
                BLE: {gwStatus == null ? '…' : gwStatus.ble_connected ? 'Connected' : 'Disconnected'}
              </span>
            </div>
            <div className="gateway-meta">
              Buffered packets: {gwStatus?.recent_packets ?? 0} · Online nodes: {onlineCount}/{nodes.length}
            </div>
            <div className="gateway-list">
              {gwPackets.length === 0 ? (
                <div className="gateway-empty">No packets logged yet.</div>
              ) : (
                gwPackets.map((pkt, idx) => (
                  <div key={`${pkt.ts}-${idx}`} className="gateway-row">
                    <span>{pkt.direction === 'uplink' ? 'UP' : 'DOWN'}</span>
                    <span>{pkt.type}</span>
                    <span>n{pkt.origin ?? '-'}</span>
                    <span className="gateway-row-status">{pkt.status}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        )}

        <button
          className="dispatch-send"
          type="button"
          title="Call SOS"
          disabled={sosLoading}
          aria-busy={sosLoading}
          onClick={() => void handleSosTrigger()}
        >
          {sosLoading ? 'Sending…' : 'SOS'}
        </button>
      </div>
    </header>
  )
}
