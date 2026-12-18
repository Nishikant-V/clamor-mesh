import { useMemo } from 'react'
import type { NetworkNodeTelemetry, TopologyLink } from '../api/network'
import { formatRssi, rssiQualityLabel } from '../utils/networkIntelligence'

interface Props {
  nodes: NetworkNodeTelemetry[]
  links: TopologyLink[]
  selectedNodeId: number | null
  onSelectNode: (nodeId: number | null) => void
}

const VIEW_WIDTH = 660
const VIEW_HEIGHT = 440
const CENTER_X = VIEW_WIDTH / 2
const CENTER_Y = VIEW_HEIGHT / 2
const RADIUS_X = 250
const RADIUS_Y = 160

interface NodePosition {
  x: number
  y: number
}

function layoutNodes(nodes: NetworkNodeTelemetry[]): Map<number, NodePosition> {
  const positions = new Map<number, NodePosition>()
  const count = nodes.length
  if (count === 0) return positions
  if (count === 1) {
    positions.set(nodes[0].node_id, { x: CENTER_X, y: CENTER_Y })
    return positions
  }
  nodes.forEach((node, index) => {
    const angle = -Math.PI / 2 + (2 * Math.PI * index) / count
    positions.set(node.node_id, {
      x: CENTER_X + RADIUS_X * Math.cos(angle),
      y: CENTER_Y + RADIUS_Y * Math.sin(angle),
    })
  })
  return positions
}

function linkLabel(link: TopologyLink): string {
  if (link.rssi == null) return 'RSSI unavailable'
  return `${formatRssi(link.rssi)} · ${rssiQualityLabel(link.quality)}`
}

function linkTooltip(link: TopologyLink): string {
  const lines = link.observations.map(
    observation =>
      `Node ${observation.from} → Node ${observation.to}: ${formatRssi(observation.rssi)} (${rssiQualityLabel(observation.quality)})`,
  )
  return lines.length > 0
    ? lines.join('\n')
    : `Node ${link.source} ↔ Node ${link.target}: ${formatRssi(link.rssi)} (${rssiQualityLabel(link.quality)})`
}

function nodeTooltip(node: NetworkNodeTelemetry): string {
  if (node.observed_only) {
    return `Node ${node.node_id}: observed in a neighbour report; no heartbeat telemetry yet`
  }
  return `Node ${node.node_id} · ${node.role_label} · ${node.online ? 'Online' : 'Offline'}`
}

export default function NetworkTopologyGraph({
  nodes,
  links,
  selectedNodeId,
  onSelectNode,
}: Props) {
  const sortedNodes = useMemo(
    () => [...nodes].sort((a, b) => a.node_id - b.node_id),
    [nodes],
  )
  const positions = useMemo(() => layoutNodes(sortedNodes), [sortedNodes])

  const renderedLinks = useMemo(() => {
    return links.flatMap(link => {
      const source = positions.get(link.source)
      const target = positions.get(link.target)
      if (!source || !target) return []
      const midX = (source.x + target.x) / 2
      const midY = (source.y + target.y) / 2
      const dx = target.x - source.x
      const dy = target.y - source.y
      const length = Math.hypot(dx, dy) || 1
      const labelX = midX + (-dy / length) * 14
      const labelY = midY + (dx / length) * 14
      return [{ link, source, target, labelX, labelY }]
    })
  }, [links, positions])

  return (
    <div className="ni-graph-wrap">
      <svg
        className="ni-graph"
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        role="img"
        aria-label="Live network topology graph showing nodes and observed neighbour links"
      >
        <g className="ni-graph-links">
          {renderedLinks.map(({ link, source, target, labelX, labelY }) => (
            <g key={`${link.source}-${link.target}`} className={`ni-graph-link-group quality-${link.quality}`}>
              <line
                className={`ni-graph-link quality-${link.quality}`}
                x1={source.x}
                y1={source.y}
                x2={target.x}
                y2={target.y}
              />
              <text
                className={`ni-graph-link-label quality-${link.quality}`}
                x={labelX}
                y={labelY}
                textAnchor="middle"
                dominantBaseline="middle"
              >
                {linkLabel(link)}
              </text>
              <title>{linkTooltip(link)}</title>
            </g>
          ))}
        </g>
        <g className="ni-graph-nodes">
          {sortedNodes.map(node => {
            const position = positions.get(node.node_id)
            if (!position) return null
            const selected = selectedNodeId === node.node_id
            const statusClass = node.observed_only
              ? 'observed'
              : node.online
                ? 'online'
                : 'offline'
            return (
              <g
                key={node.node_id}
                className={`ni-graph-node ${statusClass}${selected ? ' selected' : ''}`}
                transform={`translate(${position.x} ${position.y})`}
                role="button"
                tabIndex={0}
                aria-label={nodeTooltip(node)}
                aria-pressed={selected}
                onClick={() => onSelectNode(selected ? null : node.node_id)}
                onKeyDown={event => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    onSelectNode(selected ? null : node.node_id)
                  }
                }}
              >
                <title>{nodeTooltip(node)}</title>
                <circle className="ni-graph-node-halo" r={36} />
                <circle className="ni-graph-node-circle" r={28} />
                <text className="ni-graph-node-id" textAnchor="middle" dominantBaseline="central">
                  {node.node_id}
                </text>
                <text className="ni-graph-node-caption" textAnchor="middle" y={46}>
                  {node.observed_only ? 'Observed' : node.role_label}
                </text>
              </g>
            )
          })}
        </g>
      </svg>
    </div>
  )
}
