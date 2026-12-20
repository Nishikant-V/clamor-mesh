import { useEffect, useMemo, useRef, useState } from 'react'
import Header from './components/Header'
import IncidentQueue from './components/IncidentQueue'
import IncidentMap from './components/IncidentMap'
import NavRail, { type AppView } from './components/NavRail'
import MessagesView from './views/MessagesView'
import NetworkIntelligenceView from './views/NetworkIntelligenceView'
import AgentCursor from './components/AgentCursor'
import DispatchDock from './components/DispatchDock'
import { useLivePortal } from './hooks/useLivePortal'
import { useInbox } from './hooks/useInbox'
import { useDeviceLocation } from './hooks/useDeviceLocation'
import { useDispatcherAgent } from './hooks/useDispatcherAgent'
import type { AiResponder, Incident } from './types/incident'
import { filterByResponders } from './utils/groupIncidents'
import { sendMessage } from './api/messages'
import { assignResponder, getReportAssignment, recommendResponders } from './api/responders'
import type {
  RecommendationResponse,
  ResponderAssignment as ResponderAssignmentRecord,
} from './types/responder'
import type {
  ResponderAssignmentController,
  ResponderAssignmentFlow,
} from './components/ResponderAssignment'
import {
  createOfflineDispatch,
  findNearestResponders,
  listDispatches,
  updateOfflineDispatchStatus,
} from './api/emergency'
import type {
  DispatchRecord,
  DispatchStatus,
  EmergencyFacility,
  NearestRespondersResponse,
} from './types/emergency'
import type {
  OfflineResponderController,
  OfflineResponderFlow,
} from './components/OfflineResponderDispatch'
import { latestMessageId, markConversationRead, totalUnread, unreadCountsByUser } from './utils/messageRead'
import { dispatchCode } from './utils/dispatchOrder'
import { formatArrival, orderByLocation } from './utils/streetRoute'
import { incidentCoordinates } from './utils/location'
import { useTheme } from './utils/theme'
import './App.css'

function responderFlowError(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message.trim()
  return 'Request failed. Try again.'
}

function App() {
  const { incidents, nodes, responders, loading, error, link, acknowledge, resolveReports, refresh } = useLivePortal()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selectedFilters, setSelectedFilters] = useState<AiResponder[]>([])
  const [view, setView] = useState<AppView>('home')
  const [peekUserId, setPeekUserId] = useState<number | null>(null)
  const [messagesUserId, setMessagesUserId] = useState<number | null>(null)
  const [agentMode, setAgentMode] = useState(false)
  const [agentExpandedUsers, setAgentExpandedUsers] = useState<number[]>([])
  const [agentCompose, setAgentCompose] = useState<string | null>(null)
  const [dispatchIds, setDispatchIds] = useState<string[]>([])
  const [orderNumber, setOrderNumber] = useState(1)
  const [highlightedDispatchId, setHighlightedDispatchId] = useState<string | null>(null)
  const [dispatchFocus, setDispatchFocus] = useState<{ id: string; token: number } | null>(null)
  const [dispatchEtas, setDispatchEtas] = useState<Record<string, number>>({})
  const [dispatchNotice, setDispatchNotice] = useState<string | null>(null)
  const [recommendations, setRecommendations] = useState<RecommendationResponse | null>(null)
  const [selectedResponderId, setSelectedResponderId] = useState<number | null>(null)
  const [assignment, setAssignment] = useState<ResponderAssignmentRecord | null>(null)
  const [loadingAssignment, setLoadingAssignment] = useState(false)
  const [loadingRecommendations, setLoadingRecommendations] = useState(false)
  const [recommendationError, setRecommendationError] = useState<string | null>(null)
  const [assigningResponder, setAssigningResponder] = useState(false)
  const [assignmentError, setAssignmentError] = useState<string | null>(null)
  const [nearest, setNearest] = useState<NearestRespondersResponse | null>(null)
  const [loadingNearest, setLoadingNearest] = useState(false)
  const [nearestError, setNearestError] = useState<string | null>(null)
  const [selectedFacilityId, setSelectedFacilityId] = useState<number | null>(null)
  const [dispatches, setDispatches] = useState<DispatchRecord[]>([])
  const [activeDispatch, setActiveDispatch] = useState<DispatchRecord | null>(null)
  const [loadingDispatches, setLoadingDispatches] = useState(false)
  const [creatingDispatch, setCreatingDispatch] = useState(false)
  const [dispatchError, setDispatchError] = useState<string | null>(null)
  const dispatchAdvanceRef = useRef<Set<string>>(new Set())
  const dispatchTimeoutRef = useRef<number | null>(null)
  const activeReportIdRef = useRef<number | null>(null)
  const devicePosition = useDeviceLocation()
  const { theme, setTheme } = useTheme()

  const openIncidents = useMemo(
    () => incidents.filter(incident => incident.status !== 'RESOLVED'),
    [incidents],
  )

  const selectedIncident = useMemo(
    () =>
      selectedId == null
        ? null
        : (openIncidents.find(incident => incident.id === selectedId) ?? null),
    [openIncidents, selectedId],
  )
  const selectedReportId = selectedIncident ? Number(selectedIncident.id) : null

  useEffect(() => {
    const reportId =
      selectedReportId != null && Number.isFinite(selectedReportId) ? selectedReportId : null
    activeReportIdRef.current = reportId
    setRecommendations(null)
    setSelectedResponderId(null)
    setAssignment(null)
    setLoadingRecommendations(false)
    setRecommendationError(null)
    setAssigningResponder(false)
    setAssignmentError(null)
    setLoadingAssignment(false)
    if (reportId == null) return
    let cancelled = false
    setLoadingAssignment(true)
    getReportAssignment(reportId)
      .then(result => {
        if (!cancelled && activeReportIdRef.current === reportId) setAssignment(result)
      })
      .catch(() => {
        // The panel can still offer Find Best Responder if this check fails.
      })
      .finally(() => {
        if (!cancelled) setLoadingAssignment(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedReportId])

  // Reset offline responder discovery and restore saved simulated dispatch records
  // whenever the selected report changes (or the portal is refreshed).
  useEffect(() => {
    const reportId =
      selectedReportId != null && Number.isFinite(selectedReportId) ? selectedReportId : null
    setNearest(null)
    setLoadingNearest(false)
    setNearestError(null)
    setSelectedFacilityId(null)
    setDispatches([])
    setActiveDispatch(null)
    setLoadingDispatches(false)
    setCreatingDispatch(false)
    setDispatchError(null)
    dispatchAdvanceRef.current = new Set()
    if (dispatchTimeoutRef.current != null) {
      window.clearTimeout(dispatchTimeoutRef.current)
      dispatchTimeoutRef.current = null
    }
    if (reportId == null) return
    let cancelled = false
    setLoadingDispatches(true)
    listDispatches(reportId)
      .then(rows => {
        if (cancelled) return
        const saved = Array.isArray(rows) ? rows : []
        setDispatches(saved)
        const latest = saved[0] ?? null
        if (latest && latest.report_id === reportId) {
          setActiveDispatch(latest)
          setSelectedFacilityId(latest.facility_id)
        }
      })
      .catch(err => {
        if (!cancelled) setDispatchError(responderFlowError(err))
      })
      .finally(() => {
        if (!cancelled) setLoadingDispatches(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedReportId])

  // ── Critical alert (priority 1 = most urgent) ────────────────────────────
  const [criticalAlert, setCriticalAlert] = useState(false)
  // Null until the first completed snapshot has been recorded.
  const seenIncidentIds = useRef<Set<string> | null>(null)
  const alertTimerRef = useRef<number | null>(null)
  const audioCtxRef = useRef<AudioContext | null>(null)

  // One AudioContext for the whole session. Browsers cap how many a page may
  // create, so a new context per alert eventually throws and the beep dies.
  function audioContext(): AudioContext | null {
    if (typeof window === 'undefined') return null
    if (audioCtxRef.current == null || audioCtxRef.current.state === 'closed') {
      audioCtxRef.current = new AudioContext()
    }
    return audioCtxRef.current
  }

  // A new AudioContext starts suspended until a user gesture. Unlock it on the
  // dispatcher's first click so later critical alerts are actually audible.
  useEffect(() => {
    const unlock = () => {
      const ctx = audioContext()
      if (ctx == null) return
      void ctx.resume()
      if (ctx.state === 'running') window.removeEventListener('pointerdown', unlock)
    }
    window.addEventListener('pointerdown', unlock)
    return () => window.removeEventListener('pointerdown', unlock)
  }, [])

  useEffect(() => {
    const currentIds = new Set(openIncidents.map(incident => incident.id))
    // The first completed snapshot only records what is already on screen, so
    // reports that existed before this page opened do not raise the alarm.
    if (seenIncidentIds.current == null) {
      if (loading) return
      seenIncidentIds.current = currentIds
      return
    }

    const newCritical = openIncidents.filter(
      incident => incident.priority === 1 && !seenIncidentIds.current?.has(incident.id),
    )
    seenIncidentIds.current = currentIds
    if (newCritical.length === 0) return

    setCriticalAlert(true)
    // Beep via Web Audio API — no extra packages
    try {
      const ctx = audioContext()
      if (ctx != null) {
        if (ctx.state === 'suspended') void ctx.resume()
        const osc = ctx.createOscillator()
        const gain = ctx.createGain()
        osc.connect(gain)
        gain.connect(ctx.destination)
        osc.frequency.value = 880
        gain.gain.setValueAtTime(0.3, ctx.currentTime)
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.5)
        osc.start()
        osc.stop(ctx.currentTime + 0.5)
      }
    } catch {
      // Audio unavailable; the banner still shows.
    }

    // Keep the timer in a ref: polling replaces `openIncidents` every few
    // seconds, and an effect-owned timer would be cleared before it fires.
    if (alertTimerRef.current != null) window.clearTimeout(alertTimerRef.current)
    alertTimerRef.current = window.setTimeout(() => {
      alertTimerRef.current = null
      setCriticalAlert(false)
    }, 5000)
  }, [loading, openIncidents])

  useEffect(
    () => () => {
      if (alertTimerRef.current != null) window.clearTimeout(alertTimerRef.current)
      void audioCtxRef.current?.close()
    },
    [],
  )

  const filteredIncidents = useMemo(
    () => filterByResponders(openIncidents, selectedFilters),
    [openIncidents, selectedFilters],
  )

  const seedUsers = useMemo(() => {
    const map = new Map<number, string | undefined>()
    for (const incident of openIncidents) {
      if (!map.has(incident.userId)) map.set(incident.userId, incident.userName)
    }
    return map
  }, [openIncidents])

  const inboxSeeds = useMemo(
    () => [...seedUsers.entries()].map(([userId, userName]) => ({ userId, userName })),
    [seedUsers],
  )
  const {
    conversations,
    messages: inboxMessages,
    loading: inboxLoading,
    error: inboxError,
  } = useInbox(true, inboxSeeds)
  const viewingUserId = view === 'messages' ? messagesUserId : null
  const [readEpoch, setReadEpoch] = useState(0)

  useEffect(() => {
    if (viewingUserId == null) return
    const advanced = markConversationRead(viewingUserId, latestMessageId(inboxMessages, viewingUserId))
    if (advanced) setReadEpoch(epoch => epoch + 1)
  }, [viewingUserId, inboxMessages])

  const unreadByUser = useMemo(
    () => unreadCountsByUser(inboxMessages, viewingUserId),
    [inboxMessages, viewingUserId, readEpoch],
  )
  const unreadTotal = totalUnread(unreadByUser)

  const dispatchIncidents = useMemo(() => {
    const chosen = dispatchIds.flatMap(id => {
      const incident = incidents.find(item => item.id === id)
      return incident ? [incident] : []
    })
    const located = chosen.flatMap(incident => {
      const point = incidentCoordinates(incident)
      return point ? [{ incident, lat: point[0], lon: point[1] }] : []
    })
    const missing = chosen.filter(incident => incidentCoordinates(incident) == null)
    const start = devicePosition
      ? ([Number(devicePosition[0].toFixed(4)), Number(devicePosition[1].toFixed(4))] as [number, number])
      : null
    return [...orderByLocation(start, located).map(entry => entry.incident), ...missing]
  }, [devicePosition, dispatchIds, incidents])

  const dispatchStops = useMemo(
    () =>
      dispatchIncidents.flatMap(incident => {
        const point = incidentCoordinates(incident)
        return point ? [{ id: incident.id, lat: point[0], lon: point[1] }] : []
      }),
    [dispatchIncidents],
  )

  const dispatchIdsRef = useRef(dispatchIds)
  const dispatchIncidentsRef = useRef(dispatchIncidents)
  const incidentsRef = useRef(incidents)
  dispatchIncidentsRef.current = dispatchIncidents
  incidentsRef.current = incidents
  useEffect(() => {
    dispatchIdsRef.current = dispatchIds
  }, [dispatchIds])

  useEffect(() => {
    if (!incidents.length) return
    const live = new Set(incidents.map(incident => incident.id))
    setDispatchIds(current => {
      const next = current.filter(id => live.has(id))
      return next.length === current.length ? current : next
    })
  }, [incidents])

  useEffect(() => {
    if (!dispatchNotice) return
    const timer = window.setTimeout(() => setDispatchNotice(null), 6000)
    return () => window.clearTimeout(timer)
  }, [dispatchNotice])

  function selectIncident(id: string) {
    setSelectedId(id)
    setPeekUserId(null)
    void acknowledge(id)
  }

  function acknowledgeIncident(id: string) {
    void acknowledge(id)
  }

  function changeFilters(next: AiResponder[]) {
    setSelectedFilters(next)
    setSelectedId(current => {
      if (current == null) return current
      const visible = filterByResponders(openIncidents, next)
      if (visible.some(incident => incident.id === current)) return current
      return null
    })
  }

  function openMessages(userId: number) {
    setPeekUserId(null)
    setMessagesUserId(userId)
    setView('messages')
  }

  function changeView(next: AppView) {
    setView(next)
    if (next === 'messages') {
      setPeekUserId(null)
      if (messagesUserId == null && seedUsers.size) {
        setMessagesUserId([...seedUsers.keys()][0])
      }
    }
  }

  function releaseDispatchFocus(id: string) {
    if (dispatchFocus?.id !== id) return
    setDispatchFocus(null)
    setHighlightedDispatchId(current => (current === id ? null : current))
  }

  function toggleDispatch(id: string) {
    setDispatchIds(current => {
      if (current.includes(id)) return current.filter(item => item !== id)
      return [...current, id]
    })
    if (dispatchIds.includes(id)) releaseDispatchFocus(id)
  }

  function removeFromDispatch(id: string) {
    setDispatchIds(current => current.filter(item => item !== id))
    releaseDispatchFocus(id)
  }

  function focusDispatchStop(id: string) {
    setHighlightedDispatchId(id)
    setDispatchFocus(current => ({ id, token: (current?.token ?? 0) + 1 }))
  }

  async function sendDispatch(): Promise<number[]> {
    const queued = dispatchIncidentsRef.current
    if (!queued.length) return []
    const etas = dispatchEtas
    const code = dispatchCode(orderNumber)
    const ids = queued.map(incident => incident.id)
    dispatchIdsRef.current = []
    setDispatchIds([])
    setDispatchEtas({})
    setHighlightedDispatchId(null)
    setOrderNumber(number => number + 1)
    if (selectedId && ids.includes(selectedId)) setSelectedId(null)
    const notified = await notifyDispatch(queued, etas, code)
    await resolveReports(ids)
    return notified
  }

  async function notifyDispatch(queued: Incident[], etas: Record<string, number>, code: string): Promise<number[]> {
    const seen = new Set<number>()
    const unique = queued.filter(incident => {
      if (seen.has(incident.userId)) return false
      seen.add(incident.userId)
      return true
    })
    const results = await Promise.all(
      unique.map(async incident => {
        const minutes = etas[incident.id]
        const arrival =
          minutes != null && Number.isFinite(minutes) && minutes > 0 && minutes <= 240
            ? ` Estimated arrival is about ${formatArrival(minutes)}.`
            : ' Help is on the way.'
        const text = `Dispatch #${code} sent for your ${incident.type.toLowerCase()} report.${arrival}`
        try {
          await sendMessage({
            user_id: incident.userId,
            text,
            sender: 'Portal',
            reply_to: incident.msgId,
          })
          return true
        } catch {
          return false
        }
      }),
    )
    const failed = results.filter(ok => !ok).length
    setDispatchNotice(
      failed
        ? `Dispatch sent. ${failed} ${failed === 1 ? 'notification failed' : 'notifications failed'}.`
        : 'Dispatch sent. Each person was told help is on the way.',
    )
    return unique.map(incident => incident.userId)
  }

  function notifyDispatchEtas(etas: Record<string, number>) {
    setDispatchEtas(etas)
  }

  async function findBestResponder() {
    const reportId = activeReportIdRef.current
    if (reportId == null) return
    setLoadingRecommendations(true)
    setRecommendationError(null)
    setAssignmentError(null)
    try {
      const result = await recommendResponders(reportId)
      if (activeReportIdRef.current !== reportId) return
      setRecommendations(result)
      setSelectedResponderId(result.candidates[0]?.responder_id ?? null)
    } catch (err) {
      if (activeReportIdRef.current !== reportId) return
      setRecommendations(null)
      setSelectedResponderId(null)
      setRecommendationError(responderFlowError(err))
    } finally {
      if (activeReportIdRef.current === reportId) setLoadingRecommendations(false)
    }
  }

  function selectResponder(responderId: number) {
    setSelectedResponderId(responderId)
    setAssignmentError(null)
  }

  async function assignSelectedResponder() {
    const reportId = activeReportIdRef.current
    const responderId = selectedResponderId
    if (reportId == null || responderId == null) return
    setAssigningResponder(true)
    setAssignmentError(null)
    try {
      const saved = await assignResponder(reportId, responderId)
      if (activeReportIdRef.current !== reportId) return
      setAssignment(saved)
      void refresh(true)
    } catch (err) {
      if (activeReportIdRef.current === reportId) {
        setAssignmentError(responderFlowError(err))
      }
    } finally {
      if (activeReportIdRef.current === reportId) setAssigningResponder(false)
    }
  }

  function applyDispatchRecord(updated: DispatchRecord) {
    setDispatches(current => {
      const next = [updated, ...current.filter(item => item.id !== updated.id)]
      next.sort((left, right) => right.id - left.id)
      return next
    })
    setActiveDispatch(current =>
      current == null || current.id === updated.id ? updated : current,
    )
  }

  async function transitionOfflineDispatch(
    dispatchId: number,
    status: Extract<DispatchStatus, 'in_progress' | 'completed'>,
    reportId: number,
  ) {
    if (activeReportIdRef.current !== reportId) return
    try {
      const updated = await updateOfflineDispatchStatus(dispatchId, status)
      if (activeReportIdRef.current !== updated.report_id) return
      applyDispatchRecord(updated)
    } catch (err) {
      if (activeReportIdRef.current === reportId) {
        setDispatchError(responderFlowError(err))
      }
    }
  }

  // Drive the persisted offline dispatch state machine:
  // dispatch_initiated -> in_progress (with vehicle animation) -> completed.
  useEffect(() => {
    const record = activeDispatch
    const reportId = selectedReportId
    if (!record || reportId == null || record.report_id !== reportId) return
    if (record.status === 'dispatch_initiated') {
      const key = `${record.id}:initiated`
      if (dispatchAdvanceRef.current.has(key)) return
      dispatchAdvanceRef.current.add(key)
      const timer = window.setTimeout(() => {
        void transitionOfflineDispatch(record.id, 'in_progress', reportId)
      }, 850)
      return () => window.clearTimeout(timer)
    }
    if (record.status === 'in_progress') {
      dispatchAdvanceRef.current.add(`${record.id}:in_progress`)
      if (dispatchTimeoutRef.current != null) {
        window.clearTimeout(dispatchTimeoutRef.current)
      }
      // Fallback completion if the map canvas cannot run the vehicle animation.
      dispatchTimeoutRef.current = window.setTimeout(() => {
        dispatchTimeoutRef.current = null
        void transitionOfflineDispatch(record.id, 'completed', reportId)
      }, 12000)
      return () => {
        if (dispatchTimeoutRef.current != null) {
          window.clearTimeout(dispatchTimeoutRef.current)
          dispatchTimeoutRef.current = null
        }
      }
    }
  }, [activeDispatch, selectedReportId])

  async function findOfflineResponders() {
    const reportId = activeReportIdRef.current
    if (reportId == null) return
    setLoadingNearest(true)
    setNearestError(null)
    setDispatchError(null)
    try {
      const result = await findNearestResponders(reportId)
      if (activeReportIdRef.current !== reportId) return
      setNearest(result)
      const first = result.candidates[0] ?? null
      if (first) {
        setSelectedFacilityId(current =>
          current != null && result.candidates.some(item => item.facility_id === current)
            ? current
            : first.facility_id,
        )
      }
    } catch (err) {
      if (activeReportIdRef.current !== reportId) return
      setNearest(null)
      setNearestError(responderFlowError(err))
    } finally {
      if (activeReportIdRef.current === reportId) setLoadingNearest(false)
    }
  }

  function selectOfflineFacility(facilityId: number) {
    setSelectedFacilityId(facilityId)
    setDispatchError(null)
    setActiveDispatch(current =>
      current && current.status === 'completed' && current.facility_id !== facilityId
        ? null
        : current,
    )
  }

  async function dispatchOfflineFacility() {
    const reportId = activeReportIdRef.current
    const facilityId = selectedFacilityId
    if (reportId == null || facilityId == null || creatingDispatch) return
    setCreatingDispatch(true)
    setDispatchError(null)
    try {
      const record = await createOfflineDispatch(reportId, facilityId)
      if (activeReportIdRef.current !== reportId) return
      dispatchAdvanceRef.current.delete(`${record.id}:initiated`)
      dispatchAdvanceRef.current.delete(`${record.id}:in_progress`)
      applyDispatchRecord(record)
      setSelectedFacilityId(record.facility_id)
    } catch (err) {
      if (activeReportIdRef.current === reportId) {
        setDispatchError(responderFlowError(err))
      }
    } finally {
      if (activeReportIdRef.current === reportId) setCreatingDispatch(false)
    }
  }

  function handleVehicleArrived(key: string) {
    const record = activeDispatch
    const reportId = activeReportIdRef.current
    if (!record || reportId == null || record.report_id !== reportId) return
    if (!key.startsWith(`${record.id}:`)) return
    if (record.status !== 'in_progress') return
    const completedKey = `${record.id}:completed-requested`
    if (dispatchAdvanceRef.current.has(completedKey)) return
    dispatchAdvanceRef.current.add(completedKey)
    void transitionOfflineDispatch(record.id, 'completed', reportId)
  }

  function expandAgentUser(userId: number) {
    setAgentExpandedUsers(current => (current.includes(userId) ? current : [...current, userId]))
  }

  async function sendAgentText(userId: number, text: string) {
    const incident = incidentsRef.current.find(item => item.userId === userId && item.status !== 'RESOLVED')
    await sendMessage({
      user_id: userId,
      text,
      sender: 'Net0 Agent',
      reply_to: incident?.msgId,
    })
  }

  const { thought: agentThought, cursor: agentCursor } = useDispatcherAgent({
    enabled: agentMode,
    dispatchIdsRef,
    setDispatchIds,
    incidentsRef,
    selectIncident,
    runDispatch: sendDispatch,
    openThread: openMessages,
    showHome: () => setView('home'),
    sendText: sendAgentText,
    expandUser: expandAgentUser,
    setCompose: setAgentCompose,
  })

  function toggleAgentMode() {
    setAgentMode(current => !current)
  }

  useEffect(() => {
    if (!agentMode) return
    const previousOverflow = document.documentElement.style.overflow
    document.documentElement.style.overflow = 'hidden'

    const allowToggle = (target: EventTarget | null) =>
      target instanceof Element && Boolean(target.closest('.agent-dock-toggle'))

    const blockPointer = (event: Event) => {
      if (allowToggle(event.target)) return
      event.preventDefault()
      event.stopPropagation()
    }
    const blockKeys = (event: KeyboardEvent) => {
      if (allowToggle(event.target)) return
      const scrolling = [' ', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End']
      if (scrolling.includes(event.key) || event.key === 'Tab') {
        event.preventDefault()
        event.stopPropagation()
      }
    }

    window.addEventListener('wheel', blockPointer, { capture: true, passive: false })
    window.addEventListener('touchmove', blockPointer, { capture: true, passive: false })
    window.addEventListener('keydown', blockKeys, true)
    return () => {
      document.documentElement.style.overflow = previousOverflow
      window.removeEventListener('wheel', blockPointer, true)
      window.removeEventListener('touchmove', blockPointer, true)
      window.removeEventListener('keydown', blockKeys, true)
    }
  }, [agentMode])

  const emptyMessage =
    openIncidents.length > 0
      ? 'No reports match these filters.'
      : error
        ? error
        : loading
          ? 'Connecting to the portal server…'
          : 'No reports yet. New emergencies will appear here.'

  const activeRecommendations =
    recommendations && selectedIncident && recommendations.report_id === Number(selectedIncident.id)
      ? recommendations
      : null
  const activeAssignment =
    assignment && selectedIncident && assignment.report_id === Number(selectedIncident.id)
      ? assignment
      : null
  const responderFlow: ResponderAssignmentFlow = {
    loadingAssignment,
    loadingRecommendations,
    recommendationError,
    recommendations: activeRecommendations,
    selectedResponderId,
    assigning: assigningResponder,
    assignmentError,
    assignment: activeAssignment,
  }
  const responderAssignmentController: ResponderAssignmentController = {
    flow: responderFlow,
    responders,
    onFind: () => {
      void findBestResponder()
    },
    onSelect: selectResponder,
    onAssign: () => {
      void assignSelectedResponder()
    },
    onLocationUpdated: () => {
      void refresh(true)
    },
  }
  const activeOfflineDispatch =
    activeDispatch && selectedIncident && activeDispatch.report_id === Number(selectedIncident.id)
      ? activeDispatch
      : null
  const offlineResponderFlow: OfflineResponderFlow = {
    loadingNearest,
    nearestError,
    nearest:
      nearest && selectedIncident && nearest.report_id === Number(selectedIncident.id) ? nearest : null,
    selectedFacilityId,
    loadingDispatches,
    dispatchError,
    creatingDispatch,
    activeDispatch: activeOfflineDispatch,
    dispatches,
  }
  const offlineResponderController: OfflineResponderController = {
    flow: offlineResponderFlow,
    onFindNearest: () => {
      void findOfflineResponders()
    },
    onSelectFacility: selectOfflineFacility,
    onDispatch: () => {
      void dispatchOfflineFacility()
    },
  }
  const visibleNearest = offlineResponderFlow.nearest
  const offlineFacilities: EmergencyFacility[] = []
  const seenFacilityIds = new Set<number>()
  for (const candidate of visibleNearest?.candidates ?? []) {
    if (seenFacilityIds.has(candidate.facility.id)) continue
    seenFacilityIds.add(candidate.facility.id)
    offlineFacilities.push(candidate.facility)
  }
  if (activeOfflineDispatch && !seenFacilityIds.has(activeOfflineDispatch.facility.id)) {
    seenFacilityIds.add(activeOfflineDispatch.facility.id)
    offlineFacilities.push(activeOfflineDispatch.facility)
  }
  const selectedOfflineCandidate =
    visibleNearest?.candidates.find(candidate => candidate.facility_id === selectedFacilityId) ??
    null
  const offlineRoute =
    selectedOfflineCandidate?.route_geometry ?? activeOfflineDispatch?.route_geometry ?? null
  const offlineRouteCategory =
    selectedOfflineCandidate?.category ?? activeOfflineDispatch?.responder_category ?? null
  const offlineVehicleAnimation =
    activeOfflineDispatch?.status === 'in_progress'
      ? {
          key: `${activeOfflineDispatch.id}:in_progress`,
          route: activeOfflineDispatch.route_geometry,
          category: activeOfflineDispatch.responder_category,
        }
      : null
  const offlineFitKey =
    selectedReportId != null &&
    (visibleNearest || activeOfflineDispatch || selectedFacilityId != null)
      ? [
          selectedReportId,
          visibleNearest?.candidates.map(candidate => candidate.facility_id).join(',') ?? '',
          selectedFacilityId ?? '',
          activeOfflineDispatch?.id ?? '',
        ].join('|')
      : ''
  const recommendedResponderIds = activeRecommendations
    ? activeRecommendations.candidates.map(candidate => candidate.responder_id)
    : []
  const selectedCandidate = activeRecommendations
    ? (activeRecommendations.candidates.find(
        candidate => candidate.responder_id === selectedResponderId,
      ) ?? null)
    : null
  const assignmentRoute =
    activeAssignment?.route_geometry ?? selectedCandidate?.route_geometry ?? null
  const highlightedResponderId = activeAssignment?.responder_id ?? selectedResponderId
  const mapResponders =
    activeAssignment && !responders.some(responder => responder.id === activeAssignment.responder.id)
      ? [...responders, activeAssignment.responder]
      : responders
  const responderFitKey =
    activeRecommendations || activeAssignment
      ? [
          selectedId ?? '',
          recommendedResponderIds.join(','),
          activeAssignment?.id ?? '',
          highlightedResponderId ?? '',
        ].join('|')
      : ''

  return (
    <div className={`app-shell ${agentMode ? 'agent-watching' : ''}`}>
      {criticalAlert && (
        <div className="critical-alert-banner" role="alert" aria-live="assertive">
          🚨 CRITICAL priority incident received!
          <button
            type="button"
            className="critical-alert-dismiss"
            aria-label="Dismiss alert"
            onClick={() => setCriticalAlert(false)}
          >
            ×
          </button>
        </div>
      )}
      <div className="agent-stage">
      <div className="nav-stage" inert={agentMode ? true : undefined}>
        <NavRail view={view} unreadCount={unreadTotal} onChange={changeView} />
      </div>
      <div className="dashboard">
        <Header
          nodes={nodes}
          link={link}
          onSosCreated={() => void refresh(true)}
          agentMode={agentMode}
          agentThought={agentThought}
          onToggleAgentMode={toggleAgentMode}
          theme={theme}
          onThemeChange={setTheme}
        />
        <main
          className={`dashboard-content ${view === 'messages' ? 'messages-mode' : view === 'network' ? 'network-mode' : ''}`}
          inert={agentMode ? true : undefined}
        >
          {view === 'home' ? (
            <div className={`home-layout ${dispatchIncidents.length > 0 ? 'has-dispatch' : ''}`.trim()}>
              <div className="workspace">
              <IncidentQueue
                incidents={openIncidents}
                filteredIncidents={filteredIncidents}
                selectedFilters={selectedFilters}
                onFiltersChange={changeFilters}
                selectedId={selectedId}
                onSelect={selectIncident}
                onClearSelect={() => {
                  setSelectedId(null)
                }}
                onAcknowledge={acknowledgeIncident}
                peekUserId={peekUserId}
                onPeekUser={userId => {
                  setPeekUserId(userId)
                  if (userId != null) setSelectedId(null)
                }}
                onOpenMessages={openMessages}
                notice={dispatchNotice ?? (error && openIncidents.length > 0 ? error : null)}
                emptyMessage={emptyMessage}
                agentMode={agentMode}
                agentExpandedUsers={agentExpandedUsers}
                dispatchIds={dispatchIds}
                onToggleDispatch={toggleDispatch}
                responderAssignment={responderAssignmentController}
                offlineResponder={offlineResponderController}
              />
              <IncidentMap
                theme={theme}
                incidents={filteredIncidents}
                selectedId={selectedId}
                onSelectIncident={selectIncident}
                onClearSelection={() => setSelectedId(null)}
                devicePosition={devicePosition}
                dispatchStops={dispatchStops}
                dispatchOrder={dispatchIncidents.map(incident => incident.id)}
                highlightedDispatchId={highlightedDispatchId}
                dispatchFocus={dispatchFocus}
                onDispatchEtas={notifyDispatchEtas}
                responders={mapResponders}
                recommendedResponderIds={recommendedResponderIds}
                selectedResponderId={highlightedResponderId}
                assignmentRoute={assignmentRoute}
                responderFitKey={responderFitKey}
                onSelectResponder={selectResponder}
                emergencyFacilities={offlineFacilities}
                selectedFacilityId={selectedFacilityId}
                offlineRoute={offlineRoute}
                offlineRouteCategory={offlineRouteCategory}
                vehicleAnimation={offlineVehicleAnimation}
                onVehicleArrived={handleVehicleArrived}
                offlineFitKey={offlineFitKey}
                onSelectFacility={selectOfflineFacility}
              />
              </div>
              {dispatchIncidents.length > 0 ? (
                <aside className="dispatch-rail" aria-label="Dispatch sidebar">
                  <DispatchDock
                    orderNumber={orderNumber}
                    incidents={dispatchIncidents}
                    hasDeviceFix={devicePosition != null}
                    etas={dispatchEtas}
                    onRemove={removeFromDispatch}
                    onSend={sendDispatch}
                    onHighlight={setHighlightedDispatchId}
                    onFocus={focusDispatchStop}
                  />
                </aside>
              ) : null}
            </div>
          ) : view === 'messages' ? (
            <MessagesView
              incidents={openIncidents}
              conversations={conversations}
              loading={inboxLoading}
              error={inboxError}
              unreadByUser={unreadByUser}
              selectedUserId={messagesUserId}
              onSelectUser={setMessagesUserId}
              onClearSelection={() => setMessagesUserId(null)}
              composeText={agentCompose}
            />
          ) : (
            <NetworkIntelligenceView />
          )}
        </main>
      </div>
      </div>
      {agentMode ? <div className="agent-lock" aria-hidden /> : null}
      <AgentCursor point={agentCursor} />
    </div>
  )
}

export default App
