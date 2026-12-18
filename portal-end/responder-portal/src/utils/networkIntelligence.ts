import type { NetworkEvent, RssiQuality } from '../api/network'
import { formatClock, parseServerTime } from './serverTime'

export const RSSI_QUALITY_LABELS: Record<RssiQuality, string> = {
  excellent: 'Excellent',
  good: 'Good',
  fair: 'Fair',
  weak: 'Weak',
  unavailable: 'Unavailable',
}

export function rssiQualityLabel(quality: string | null | undefined): string {
  if (quality && quality in RSSI_QUALITY_LABELS) {
    return RSSI_QUALITY_LABELS[quality as RssiQuality]
  }
  return 'Unavailable'
}

export function formatRssi(rssi: number | null | undefined): string {
  if (rssi == null || !Number.isFinite(rssi)) return 'Unavailable'
  return `${rssi} dBm`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return 'Unavailable'
  const total = Math.max(0, Math.floor(seconds))
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${minutes}m`
  if (minutes > 0) return `${minutes}m ${secs}s`
  return `${secs}s`
}

export function formatRelativeTime(value: string | null | undefined): string {
  const ms = parseServerTime(value)
  if (ms == null) return 'Unavailable'
  const deltaSeconds = Math.max(0, Math.round((Date.now() - ms) / 1000))
  if (deltaSeconds < 5) return 'just now'
  if (deltaSeconds < 60) return `${deltaSeconds}s ago`
  if (deltaSeconds < 3600) return `${Math.floor(deltaSeconds / 60)}m ago`
  if (deltaSeconds < 86400) return `${Math.floor(deltaSeconds / 3600)}h ago`
  return `${Math.floor(deltaSeconds / 86400)}d ago`
}

export function formatTimestamp(value: string | null | undefined): string {
  const clock = formatClock(value)
  if (!clock) return 'Unavailable'
  return `${clock} (${formatRelativeTime(value)})`
}

export function eventTypeLabel(eventType: string): string {
  switch (eventType) {
    case 'node_online':
      return 'Node online'
    case 'node_offline':
      return 'Node offline'
    case 'node_reconnected':
      return 'Node reconnected'
    case 'gateway_ble_connected':
      return 'Gateway BLE connected'
    case 'gateway_ble_disconnected':
      return 'Gateway BLE disconnected'
    default:
      return eventType
        .split('_')
        .filter(Boolean)
        .map(word => word[0].toUpperCase() + word.slice(1))
        .join(' ')
  }
}

export function eventTone(eventType: string): 'success' | 'danger' | 'warning' | 'info' {
  if (eventType === 'node_offline' || eventType === 'gateway_ble_disconnected') return 'danger'
  if (eventType === 'node_reconnected') return 'warning'
  if (eventType === 'gateway_ble_connected') return 'info'
  return 'success'
}

export function eventDetailSummary(event: NetworkEvent): string | null {
  const details = event.details
  if (!details) return null
  if (typeof details.reason === 'string') {
    return details.reason.replace(/_/g, ' ')
  }
  return null
}
