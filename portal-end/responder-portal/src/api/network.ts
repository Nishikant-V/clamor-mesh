import { request } from './client'

export type RssiQuality = 'excellent' | 'good' | 'fair' | 'weak' | 'unavailable'

export interface NetworkNeighborTelemetry {
  id: number
  rssi: number | null
  quality: RssiQuality
}

export interface NetworkNodeTelemetry {
  node_id: number
  role: number | null
  role_label: string
  status: string
  online: boolean
  last_seen: string | null
  uptime_s: number | null
  clients: number | null
  path: number[] | null
  tx: number | null
  rx: number | null
  battery: number | null
  neighbors: NetworkNeighborTelemetry[]
  observed_only: boolean
}

export interface TopologyLinkObservation {
  from: number
  to: number
  rssi: number | null
  quality: RssiQuality
}

export interface TopologyLink {
  source: number
  target: number
  rssi: number | null
  quality: RssiQuality
  observations: TopologyLinkObservation[]
}

export interface NetworkTopology {
  nodes: NetworkNodeTelemetry[]
  links: TopologyLink[]
  generated_at: string
}

export interface NetworkEvent {
  id: number
  event_type: string
  entity_type: string
  node_id: number | null
  message: string
  details: Record<string, unknown> | null
  created_at: string
}

export interface NetworkEventsResponse {
  events: NetworkEvent[]
  total: number
  limit: number
  offset: number
}

export interface GatewayNetworkStatus {
  gateway_id: number
  ble_connected: boolean
  ble_enabled: boolean
  last_event: NetworkEvent | null
}

export interface PacketStats {
  recent_total: number
  window_capacity: number
  uplink: number
  downlink: number
  by_type: Record<string, number>
}

export interface NetworkStats {
  nodes_total: number
  nodes_online: number
  nodes_offline: number
  observed_connections: number
  gateway: GatewayNetworkStatus
  packets: PacketStats
  generated_at: string
}

export function listNetworkNodes(): Promise<NetworkNodeTelemetry[]> {
  return request('/api/network/nodes')
}

export function getNetworkTopology(): Promise<NetworkTopology> {
  return request('/api/network/topology')
}

export function getNetworkStats(): Promise<NetworkStats> {
  return request('/api/network/stats')
}

export function getNetworkEvents(limit = 50, offset = 0): Promise<NetworkEventsResponse> {
  return request(`/api/network/events?limit=${limit}&offset=${offset}`)
}
