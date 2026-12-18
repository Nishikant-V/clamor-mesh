import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getNetworkEvents,
  getNetworkStats,
  getNetworkTopology,
  type NetworkEvent,
  type NetworkStats,
  type NetworkTopology,
} from '../api/network'

const POLL_MS = 4000
const EVENT_LIMIT = 50

function explain(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message.trim()
  return 'Cannot reach the portal server on this laptop.'
}

export function useNetworkIntelligence() {
  const [topology, setTopology] = useState<NetworkTopology | null>(null)
  const [stats, setStats] = useState<NetworkStats | null>(null)
  const [events, setEvents] = useState<NetworkEvent[]>([])
  const [eventsTotal, setEventsTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [lastUpdated, setLastUpdated] = useState<number | null>(null)
  const seq = useRef(0)
  const hasData = useRef(false)

  const refresh = useCallback(async (silent = false) => {
    const token = ++seq.current
    if (!silent) {
      if (hasData.current) setRefreshing(true)
      else setLoading(true)
    }
    try {
      const [nextTopology, nextStats, nextEvents] = await Promise.all([
        getNetworkTopology(),
        getNetworkStats(),
        getNetworkEvents(EVENT_LIMIT),
      ])
      if (token !== seq.current) return
      setTopology(nextTopology)
      setStats(nextStats)
      setEvents(nextEvents.events)
      setEventsTotal(nextEvents.total)
      hasData.current = true
      setError(null)
      setStale(false)
      setLastUpdated(Date.now())
    } catch (err) {
      if (token !== seq.current) return
      setError(explain(err))
      setStale(true)
    } finally {
      if (token === seq.current) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [])

  useEffect(() => {
    // Initial loading state is already true; avoid a redundant sync state update.
    void refresh(true)
    const tick = () => {
      if (document.visibilityState === 'hidden') return
      void refresh(true)
    }
    const timer = window.setInterval(tick, POLL_MS)
    const onVisibility = () => {
      if (document.visibilityState === 'visible') tick()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
      seq.current += 1
    }
  }, [refresh])

  return {
    topology,
    stats,
    events,
    eventsTotal,
    loading,
    refreshing,
    error,
    stale,
    lastUpdated,
    refresh: () => void refresh(false),
  }
}
