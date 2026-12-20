import type { Incident } from '../types/incident'
import type {
  DispatchRecord,
  NearestRespondersResponse,
  NearestResponderCandidate,
} from '../types/emergency'
import { formatClock } from '../utils/serverTime'
import { incidentCoordinates } from '../utils/location'
import ResponderAssignment, {
  type ResponderAssignmentController,
} from './ResponderAssignment'

export interface OfflineResponderFlow {
  loadingNearest: boolean
  nearestError: string | null
  nearest: NearestRespondersResponse | null
  selectedFacilityId: number | null
  loadingDispatches: boolean
  dispatchError: string | null
  creatingDispatch: boolean
  activeDispatch: DispatchRecord | null
  dispatches: DispatchRecord[]
}

export interface OfflineResponderController {
  flow: OfflineResponderFlow
  onFindNearest: () => void
  onSelectFacility: (facilityId: number) => void
  onDispatch: () => void
}

type SimulationPhase = 'idle' | 'ready' | 'dispatch_initiated' | 'in_progress' | 'completed'

const PHASE_STEPS: Array<{ id: Exclude<SimulationPhase, 'idle'>; label: string }> = [
  { id: 'ready', label: 'Ready to dispatch' },
  { id: 'dispatch_initiated', label: 'Dispatch initiated' },
  { id: 'in_progress', label: 'Simulated response in progress' },
  { id: 'completed', label: 'Completed' },
]

const PHASE_LABEL: Record<SimulationPhase, string> = {
  idle: 'Not dispatched',
  ready: 'Ready to dispatch',
  dispatch_initiated: 'Dispatch initiated',
  in_progress: 'Simulated response in progress',
  completed: 'Completed',
}

const STATUS_PHASE: Record<string, SimulationPhase> = {
  dispatch_initiated: 'dispatch_initiated',
  in_progress: 'in_progress',
  completed: 'completed',
}

function formatDistance(meters: number): string {
  if (!Number.isFinite(meters)) return 'Unknown distance'
  if (meters >= 1000) return `${(meters / 1000).toFixed(1)} km`
  return `${Math.round(meters)} m`
}

function formatEta(minutes: number): string {
  if (!Number.isFinite(minutes)) return 'Unknown ETA'
  const rounded = Math.max(1, Math.round(minutes))
  if (rounded < 60) return `${rounded} min`
  const hours = Math.floor(rounded / 60)
  const rest = rounded % 60
  return rest ? `${hours} hr ${rest} min` : `${hours} hr`
}

function phaseOf(flow: OfflineResponderFlow, selectedCandidate: NearestResponderCandidate | null): SimulationPhase {
  if (flow.activeDispatch) {
    return STATUS_PHASE[flow.activeDispatch.status] ?? 'dispatch_initiated'
  }
  return selectedCandidate ? 'ready' : 'idle'
}

export default function OfflineResponderDispatch({
  incident,
  controller,
  responderAssignment,
}: {
  incident: Incident
  controller: OfflineResponderController
  responderAssignment?: ResponderAssignmentController
}) {
  const { flow, onFindNearest, onSelectFacility, onDispatch } = controller
  const hasGps = incidentCoordinates(incident) != null
  const candidates = flow.nearest?.candidates ?? []
  const selectedCandidate =
    candidates.find(candidate => candidate.facility_id === flow.selectedFacilityId) ?? null
  const active = flow.activeDispatch
  const phase = phaseOf(flow, selectedCandidate)
  const phaseIndex = PHASE_STEPS.findIndex(step => step.id === phase)
  const busyDispatch = active?.status === 'dispatch_initiated' || active?.status === 'in_progress'
  const canDispatch = selectedCandidate != null && !flow.creatingDispatch && !busyDispatch
  const requiredLabel = flow.nearest?.required_category_label ?? null

  return (
    <section
      className="detail-block offline-responder-dispatch unified-responder-section"
      aria-label="Responder Assignment & Dispatch"
    >
      <h4>Responder Assignment & Dispatch</h4>
      <p className="simulation-notice" role="note">
        <strong>Offline simulation only.</strong> No real hospital, police station, fire service,
        responder or vehicle is contacted or deployed.
      </p>
      <p className="field-note">
        Finds nearby verified facilities stored on this laptop and routes over the bundled local
        road graph. Category mapping: Medical → Hospital, Trapped/SAR and Fire → Fire station,
        Security → Police station. Unknown categories are rejected explicitly.
      </p>

      {!hasGps ? (
        <p className="assignment-warning" role="note">
          This report has no GPS coordinates, so offline responders cannot be routed.
        </p>
      ) : null}

      <button
        type="button"
        className="find-responder-button offline-find-button"
        onClick={onFindNearest}
        disabled={flow.loadingNearest}
      >
        {flow.loadingNearest ? 'Searching local facilities…' : 'FIND NEAREST RESPONDERS'}
      </button>

      {flow.dispatchError ? (
        <p className="assignment-error" role="alert">
          {flow.dispatchError}
        </p>
      ) : null}

      {flow.nearestError ? (
        <p className="assignment-error" role="alert">
          {flow.nearestError}
        </p>
      ) : null}

      {flow.nearest && candidates.length === 0 ? (
        <p className="assignment-empty" role="status">
          No suitable offline {flow.nearest.required_category_label.toLowerCase()} facilities were
          found with a local road route.
        </p>
      ) : null}

      {flow.nearest && candidates.length > 0 ? (
        <div className="offline-nearest-summary" role="status">
          Nearest {requiredLabel ?? flow.nearest.required_category_label} facilities for{' '}
          {flow.nearest.incident_category} incident — local road graph estimate.
        </div>
      ) : null}

      {candidates.length > 0 ? (
        <div
          className="responder-candidates offline-candidates"
          role="radiogroup"
          aria-label="Nearest offline emergency responders"
        >
          {candidates.map((candidate, index) => {
            const selected = candidate.facility_id === flow.selectedFacilityId
            return (
              <button
                key={candidate.facility_id}
                type="button"
                role="radio"
                aria-checked={selected}
                className={`responder-candidate offline-candidate ${selected ? 'selected' : ''}`}
                onClick={() => onSelectFacility(candidate.facility_id)}
              >
                <span className="candidate-rank">#{index + 1}</span>
                <span className="candidate-main">
                  <strong>{candidate.name}</strong>
                  <span className="candidate-meta">
                    <span className={`facility-chip ${candidate.category}`}>
                      {candidate.category_label}
                    </span>{' '}
                    {formatDistance(candidate.distance_m)} road · ETA {formatEta(candidate.eta_minutes)}
                  </span>
                  {candidate.address ? (
                    <span className="candidate-meta">{candidate.address}</span>
                  ) : null}
                  {candidate.phone ? (
                    <span className="candidate-meta">Dataset contact: {candidate.phone}</span>
                  ) : null}
                </span>
              </button>
            )
          })}
        </div>
      ) : null}

      {selectedCandidate ? (
        <div className="offline-dispatch-preview">
          <p className="field-note">
            Route preview on map from {selectedCandidate.name}: {formatDistance(selectedCandidate.distance_m)} ·{' '}
            ETA {formatEta(selectedCandidate.eta_minutes)} over the local road graph.
          </p>
          <button
            type="button"
            className="dispatch-offline-button"
            onClick={onDispatch}
            disabled={!canDispatch}
          >
            {flow.creatingDispatch ? 'Creating simulated dispatch…' : 'DISPATCH'}
          </button>
          <p className="simulation-footnote">
            DISPATCH records an offline simulation only — no real emergency service is notified.
          </p>
        </div>
      ) : null}

      {active ? (
        <div className={`offline-dispatch-status phase-${phase}`} role="status" aria-live="polite">
          {(phase === 'dispatch_initiated' || phase === 'in_progress' || phase === 'completed') && (
            <div className={`dispatch-confirm-animation ${phase}`} aria-hidden>
              <span className="dispatch-confirm-ring" />
              <span className="dispatch-confirm-ring delayed" />
              <span className="dispatch-confirm-check">✓</span>
            </div>
          )}
          <div className="offline-dispatch-status-head">
            <span className="offline-dispatch-kicker">Offline simulation status</span>
            <strong>{PHASE_LABEL[phase]}</strong>
          </div>
          <ol className="offline-dispatch-steps">
            {PHASE_STEPS.map((step, index) => {
              const done = phaseIndex > index
              const current = phaseIndex === index
              return (
                <li
                  key={step.id}
                  className={`${current ? 'current' : ''} ${done ? 'done' : ''}`.trim()}
                  aria-current={current ? 'step' : undefined}
                >
                  <span className="step-dot" aria-hidden>{done ? '✓' : index + 1}</span>
                  <span>{step.label}</span>
                </li>
              )
            })}
          </ol>
          <div className="offline-dispatch-record">
            <span>
              <strong>{active.facility.name}</strong> · {active.responder_category_label}
            </span>
            <span>
              {formatDistance(active.distance_m)} · ETA {formatEta(active.eta_minutes)} · Dispatch #
              {active.id}
            </span>
            <span>
              Started {formatClock(active.created_at) || 'just now'}
              {active.status === 'completed' && active.updated_at
                ? ` · Completed ${formatClock(active.updated_at)}`
                : ''}
            </span>
            {active.facility.address ? <span>{active.facility.address}</span> : null}
            {active.facility.phone ? (
              <span>Dataset contact: {active.facility.phone}</span>
            ) : null}
          </div>
          <p className="simulation-footnote">{active.simulation_notice}</p>
        </div>
      ) : (
        <p className="field-note offline-ready-note">
          Dispatch state: <strong>{PHASE_LABEL[phase]}</strong>. Select a facility route to enable
          the simulated DISPATCH action.
        </p>
      )}

      {flow.loadingDispatches ? (
        <p className="field-note">Loading saved simulated dispatches…</p>
      ) : null}

      {flow.dispatches.length > 0 ? (
        <details className="offline-dispatch-history">
          <summary>Saved simulated dispatches ({flow.dispatches.length})</summary>
          <ul>
            {flow.dispatches.map(item => (
              <li key={item.id}>
                <span>
                  #{item.id} · <strong>{item.facility.name}</strong> ({item.responder_category_label})
                </span>
                <span>
                  {item.status === 'completed'
                    ? 'Completed'
                    : item.status === 'in_progress'
                      ? 'Simulated response in progress'
                      : 'Dispatch initiated'}{' '}
                  · {formatClock(item.created_at) || 'time unavailable'}
                </span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {responderAssignment ? (
        <ResponderAssignment incident={incident} controller={responderAssignment} />
      ) : null}
    </section>
  )
}
