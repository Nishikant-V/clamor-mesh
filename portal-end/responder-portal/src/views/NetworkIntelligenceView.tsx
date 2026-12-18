import { useMemo, useState } from 'react'
import NetworkTopologyGraph from '../components/NetworkTopologyGraph'
import { useNetworkIntelligence } from '../hooks/useNetworkIntelligence'
import {
  eventDetailSummary,
  eventTone,
  eventTypeLabel,
  formatDuration,
  formatRssi,
  formatTimestamp,
  rssiQualityLabel,
} from '../utils/networkIntelligence'

const QUALITY_LEGEND = ['excellent', 'good', 'fair', 'weak', 'unavailable'] as const

function nodeStatusLabel(online: boolean, observedOnly: boolean): string {
  if (observedOnly) return 'Observed only'
  return online ? 'Online' : 'Offline'
}

function nodeStatusClass(online: boolean, observedOnly: boolean): string {
  if (observedOnly) return 'observed'
  return online ? 'online' : 'offline'
}

export default function NetworkIntelligenceView() {
  const {
    topology,
    stats,
    events,
    eventsTotal,
    loading,
    refreshing,
    error,
    stale,
    lastUpdated,
    refresh,
  } = useNetworkIntelligence()
  const [selectedNodeId, setSelectedNodeId] = useState<number | null>(null)

  const nodes = useMemo(() => topology?.nodes ?? [], [topology])
  const links = useMemo(() => topology?.links ?? [], [topology])
  const selectedNode = useMemo(
    () => nodes.find(node => node.node_id === selectedNodeId) ?? null,
    [nodes, selectedNodeId],
  )
  const gateway = stats?.gateway
  const packets = stats?.packets

  const lastUpdatedLabel = lastUpdated
    ? new Date(lastUpdated).toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      })
    : null
  const statusKind =
    stale && topology ? 'stale' : error ? 'offline' : loading ? 'connecting' : 'live'
  const statusLabel =
    statusKind === 'live'
      ? 'Live'
      : statusKind === 'stale'
        ? 'Stale'
        : statusKind === 'offline'
          ? 'API unavailable'
          : 'Connecting'

  const gatewayValue = gateway
    ? gateway.ble_connected
      ? 'Connected'
      : 'Disconnected'
    : '—'
  const gatewayHint = gateway
    ? gateway.ble_connected
      ? 'Backend is connected to Gateway-Node over Bluetooth.'
      : gateway.ble_enabled
        ? 'Gateway BLE link is not connected.'
        : 'Disconnected — BLE is disabled on the backend (ENABLE_BLE=0).'
    : 'Gateway status unavailable.'

  return (
    <div className="network-intel">
      <header className="ni-header">
        <div className="ni-header-copy">
          <h2>Network Intelligence</h2>
          <p>
            Live node health, observed ESP-NOW links, gateway BLE state, and persistent event
            history.
          </p>
        </div>
        <div className="ni-header-actions">
          <span className={`ni-live-pill ${statusKind}`} role="status">
            <span className="ni-live-dot" aria-hidden />
            {statusLabel}
          </span>
          {lastUpdatedLabel && <span className="ni-updated">Updated {lastUpdatedLabel}</span>}
          <button
            type="button"
            className="ni-refresh-btn"
            onClick={refresh}
            disabled={refreshing || loading}
          >
            {refreshing || loading ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>

      {error && topology && (
        <div className="ni-banner stale" role="status">
          Showing last known data — refresh failed: {error}
          {lastUpdatedLabel ? ` Last successful update ${lastUpdatedLabel}.` : ''}
        </div>
      )}

      {loading && !topology ? (
        <div className="ni-state-card" role="status">
          Loading network intelligence…
        </div>
      ) : error && !topology ? (
        <div className="ni-state-card error" role="alert">
          <strong>Could not load network intelligence.</strong>
          <p>{error}</p>
          <button type="button" className="ni-refresh-btn" onClick={refresh} disabled={refreshing}>
            Try again
          </button>
        </div>
      ) : (
        <>
          <section className="ni-stats-grid" aria-label="Network statistics">
            <article className="ni-stat-card">
              <span className="ni-stat-label">Total nodes</span>
              <strong className="ni-stat-value">{stats?.nodes_total ?? '—'}</strong>
              <span className="ni-stat-hint">Known from node heartbeats</span>
            </article>
            <article className="ni-stat-card online">
              <span className="ni-stat-label">Nodes online</span>
              <strong className="ni-stat-value">{stats?.nodes_online ?? '—'}</strong>
              <span className="ni-stat-hint">
                {stats ? `${stats.nodes_offline} offline` : 'Status unavailable'}
              </span>
            </article>
            <article className="ni-stat-card offline">
              <span className="ni-stat-label">Nodes offline</span>
              <strong className="ni-stat-value">{stats?.nodes_offline ?? '—'}</strong>
              <span className="ni-stat-hint">Heartbeat timeout: 35 s</span>
            </article>
            <article className="ni-stat-card">
              <span className="ni-stat-label">Observed connections</span>
              <strong className="ni-stat-value">{stats?.observed_connections ?? '—'}</strong>
              <span className="ni-stat-hint">Derived from reported neighbours</span>
            </article>
            <article className={`ni-stat-card gateway ${gateway?.ble_connected ? 'ok' : 'down'}`}>
              <span className="ni-stat-label">Gateway BLE</span>
              <strong className="ni-stat-value">{gatewayValue}</strong>
              <span className="ni-stat-hint">{gatewayHint}</span>
              {gateway?.last_event && (
                <span className="ni-stat-hint">
                  Last change: {formatTimestamp(gateway.last_event.created_at)}
                </span>
              )}
            </article>
            <article className="ni-stat-card packets">
              <span className="ni-stat-label">Recent packets</span>
              <strong className="ni-stat-value">{packets?.recent_total ?? '—'}</strong>
              <span className="ni-stat-hint">
                {packets
                  ? `${packets.uplink} uplink · ${packets.downlink} downlink in last ${packets.window_capacity} logged packets`
                  : 'Packet stats unavailable'}
              </span>
              {packets && Object.keys(packets.by_type).length > 0 && (
                <div className="ni-packet-types">
                  {Object.entries(packets.by_type).map(([type, count]) => (
                    <span key={type} className="ni-chip">
                      {type} {count}
                    </span>
                  ))}
                </div>
              )}
              <span className="ni-stat-note">
                In-memory packet activity only — not a delivery-success claim.
              </span>
            </article>
          </section>

          <div className="ni-main-grid">
            <section className="ni-panel ni-topology-panel" aria-labelledby="ni-topology-heading">
              <div className="ni-panel-heading">
                <div>
                  <h3 id="ni-topology-heading">Live topology</h3>
                  <p>
                    Connections reported in node heartbeats. Missing RSSI is shown as unavailable.
                  </p>
                </div>
                <span className="ni-chip">
                  {nodes.length} nodes · {links.length} links
                </span>
              </div>
              {nodes.length === 0 ? (
                <div className="ni-empty">
                  No nodes have reported heartbeats yet. Topology will appear once node telemetry
                  arrives.
                </div>
              ) : (
                <div className="ni-topology-body">
                  <NetworkTopologyGraph
                    nodes={nodes}
                    links={links}
                    selectedNodeId={selectedNodeId}
                    onSelectNode={setSelectedNodeId}
                  />
                  <aside className="ni-node-detail" aria-label="Selected node details">
                    {selectedNode ? (
                      <>
                        <div className="ni-detail-heading">
                          <div>
                            <h4>Node {selectedNode.node_id}</h4>
                            <span className="ni-muted">{selectedNode.role_label}</span>
                          </div>
                          <span
                            className={`ni-status-badge ${nodeStatusClass(
                              selectedNode.online,
                              selectedNode.observed_only,
                            )}`}
                          >
                            {nodeStatusLabel(selectedNode.online, selectedNode.observed_only)}
                          </span>
                        </div>
                        {selectedNode.observed_only ? (
                          <p className="ni-node-note">
                            Seen in another node&apos;s neighbour report; no heartbeat telemetry yet.
                          </p>
                        ) : (
                          <>
                            <dl className="ni-detail-list">
                              <div>
                                <dt>Last heartbeat</dt>
                                <dd>{formatTimestamp(selectedNode.last_seen)}</dd>
                              </div>
                              <div>
                                <dt>Uptime</dt>
                                <dd>{formatDuration(selectedNode.uptime_s)}</dd>
                              </div>
                              <div>
                                <dt>Clients</dt>
                                <dd>{selectedNode.clients ?? 'Unavailable'}</dd>
                              </div>
                              <div>
                                <dt>Battery</dt>
                                <dd>
                                  {selectedNode.battery == null
                                    ? 'Unavailable'
                                    : `${selectedNode.battery}%`}
                                </dd>
                              </div>
                              <div>
                                <dt>TX / RX</dt>
                                <dd>
                                  {selectedNode.tx == null || selectedNode.rx == null
                                    ? 'Unavailable'
                                    : `${selectedNode.tx} / ${selectedNode.rx}`}
                                </dd>
                              </div>
                              <div>
                                <dt>Path</dt>
                                <dd>
                                  {selectedNode.path?.length
                                    ? selectedNode.path.join(' → ')
                                    : 'Unavailable'}
                                </dd>
                              </div>
                            </dl>
                            <div className="ni-neighbors">
                              <span className="ni-neighbors-title">Reported neighbours</span>
                              {selectedNode.neighbors.length === 0 ? (
                                <span className="ni-muted">No neighbours reported</span>
                              ) : (
                                <ul>
                                  {selectedNode.neighbors.map(neighbor => (
                                    <li key={`${selectedNode.node_id}-${neighbor.id}`}>
                                      <span>Node {neighbor.id}</span>
                                      <span className={`ni-rssi quality-${neighbor.quality}`}>
                                        {formatRssi(neighbor.rssi)} ·{' '}
                                        {rssiQualityLabel(neighbor.quality)}
                                      </span>
                                    </li>
                                  ))}
                                </ul>
                              )}
                            </div>
                          </>
                        )}
                      </>
                    ) : (
                      <div className="ni-detail-placeholder">
                        <h4>Node details</h4>
                        <p className="ni-muted">
                          Select a node in the graph or list to inspect its telemetry.
                        </p>
                      </div>
                    )}
                    <div className="ni-legend" aria-label="RSSI quality legend">
                      <span className="ni-legend-title">RSSI quality</span>
                      <ul>
                        {QUALITY_LEGEND.map(quality => (
                          <li key={quality}>
                            <span className={`ni-legend-swatch quality-${quality}`} aria-hidden />
                            {rssiQualityLabel(quality)}
                          </li>
                        ))}
                      </ul>
                    </div>
                  </aside>
                </div>
              )}
            </section>

            <section className="ni-panel ni-events-panel" aria-labelledby="ni-events-heading">
              <div className="ni-panel-heading">
                <div>
                  <h3 id="ni-events-heading">Event history</h3>
                  <p>Persisted node and gateway BLE state changes.</p>
                </div>
                <span className="ni-chip">{eventsTotal} total</span>
              </div>
              {events.length === 0 ? (
                <div className="ni-empty">No network events recorded yet.</div>
              ) : (
                <ol className="ni-event-list">
                  {events.map(event => {
                    const tone = eventTone(event.event_type)
                    const detail = eventDetailSummary(event)
                    return (
                      <li key={event.id} className={`ni-event ${tone}`}>
                        <div className="ni-event-top">
                          <span className={`ni-event-badge ${tone}`}>
                            {eventTypeLabel(event.event_type)}
                          </span>
                          <time dateTime={event.created_at}>
                            {formatTimestamp(event.created_at)}
                          </time>
                        </div>
                        <p className="ni-event-message">{event.message}</p>
                        {detail && <span className="ni-event-detail">Reason: {detail}</span>}
                      </li>
                    )
                  })}
                </ol>
              )}
              {eventsTotal > events.length && (
                <p className="ni-events-foot">
                  Showing latest {events.length} of {eventsTotal} events.
                </p>
              )}
            </section>
          </div>

          <section className="ni-panel ni-nodes-panel" aria-labelledby="ni-nodes-heading">
            <div className="ni-panel-heading">
              <div>
                <h3 id="ni-nodes-heading">Node monitoring</h3>
                <p>
                  Heartbeat telemetry from each node. Missing fields are marked unavailable rather
                  than estimated.
                </p>
              </div>
              <span className="ni-chip">{nodes.length} observed</span>
            </div>
            {nodes.length === 0 ? (
              <div className="ni-empty">No node telemetry available yet.</div>
            ) : (
              <div className="ni-node-grid">
                {nodes.map(node => {
                  const selected = node.node_id === selectedNodeId
                  return (
                    <article
                      key={node.node_id}
                      className={`ni-node-card ${nodeStatusClass(
                        node.online,
                        node.observed_only,
                      )}${selected ? ' selected' : ''}`}
                    >
                      <button
                        type="button"
                        className="ni-node-select"
                        aria-pressed={selected}
                        onClick={() => setSelectedNodeId(selected ? null : node.node_id)}
                      >
                        <span className="ni-node-title">
                          <strong>Node {node.node_id}</strong>
                          <span className="ni-node-role">{node.role_label}</span>
                        </span>
                        <span
                          className={`ni-status-badge ${nodeStatusClass(
                            node.online,
                            node.observed_only,
                          )}`}
                        >
                          {nodeStatusLabel(node.online, node.observed_only)}
                        </span>
                      </button>
                      {node.observed_only ? (
                        <p className="ni-node-note">
                          Seen in another node&apos;s neighbour report; no heartbeat telemetry yet.
                        </p>
                      ) : (
                        <>
                          <dl className="ni-node-meta">
                            <div>
                              <dt>Last heartbeat</dt>
                              <dd>{formatTimestamp(node.last_seen)}</dd>
                            </div>
                            <div>
                              <dt>Uptime</dt>
                              <dd>{formatDuration(node.uptime_s)}</dd>
                            </div>
                            <div>
                              <dt>Clients</dt>
                              <dd>{node.clients ?? 'Unavailable'}</dd>
                            </div>
                            <div>
                              <dt>Battery</dt>
                              <dd>
                                {node.battery == null ? 'Unavailable' : `${node.battery}%`}
                              </dd>
                            </div>
                            <div>
                              <dt>TX / RX</dt>
                              <dd>
                                {node.tx == null || node.rx == null
                                  ? 'Unavailable'
                                  : `${node.tx} / ${node.rx}`}
                              </dd>
                            </div>
                            <div>
                              <dt>Path</dt>
                              <dd>
                                {node.path?.length ? node.path.join(' → ') : 'Unavailable'}
                              </dd>
                            </div>
                          </dl>
                          <div className="ni-neighbors">
                            <span className="ni-neighbors-title">Reported neighbours</span>
                            {node.neighbors.length === 0 ? (
                              <span className="ni-muted">No neighbours reported</span>
                            ) : (
                              <ul>
                                {node.neighbors.map(neighbor => (
                                  <li key={`${node.node_id}-${neighbor.id}`}>
                                    <span>Node {neighbor.id}</span>
                                    <span className={`ni-rssi quality-${neighbor.quality}`}>
                                      {formatRssi(neighbor.rssi)} ·{' '}
                                      {rssiQualityLabel(neighbor.quality)}
                                    </span>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        </>
                      )}
                    </article>
                  )
                })}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  )
}
