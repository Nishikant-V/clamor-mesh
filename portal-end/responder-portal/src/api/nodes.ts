import { request } from './client'

export interface ApiNode {
  node_id: number
  role?: number | null
  status?: string | null
  path?: number[] | null
  last_seen?: string | null
}

export interface GatewayStatus {
  gateway_id: number
  ble_connected: boolean
  recent_packets: number
}

export interface PacketLogEntry {
  ts: string
  direction: string
  type: string
  msg_id: number | null
  origin: number | null
  status: string
}

export function listNodes(): Promise<ApiNode[]> {
  return request('/api/nodes')
}

export function getGatewayStatus(): Promise<GatewayStatus> {
  return request('/api/nodes/gateway')
}

export function listRecentPackets(limit = 12): Promise<PacketLogEntry[]> {
  return request(`/api/nodes/packets?limit=${limit}`)
}
