import { useState } from 'react'
import { updateResponderLocation } from '../api/responders'
import type { Incident } from '../types/incident'
import type {
  RecommendationResponse,
  ResponderAssignment,
  ResponderCandidate,
  ResponderProfile,
} from '../types/responder'
import { incidentCoordinates } from '../utils/location'

export interface ResponderAssignmentFlow {
  loadingAssignment: boolean
  loadingRecommendations: boolean
  recommendationError: string | null
  recommendations: RecommendationResponse | null
  selectedResponderId: number | null
  assigning: boolean
  assignmentError: string | null
  assignment: ResponderAssignment | null
}

export interface ResponderAssignmentController {
  flow: ResponderAssignmentFlow
  responders: ResponderProfile[]
  onFind: () => void
  onSelect: (responderId: number) => void
  onAssign: () => void
  onLocationUpdated: () => void
}

const SPECIALISATION_LABELS: Record<string, string> = {
  medical_ems: 'Medical / EMS',
  fire_rescue: 'Fire / Rescue',
  law_enforcement: 'Law Enforcement',
  technical_sar: 'Technical SAR',
  humanitarian_care: 'Humanitarian Care',
  coast_guard: 'Coast Guard',
}

function specialisationLabel(value: string): string {
  return SPECIALISATION_LABELS[value] ?? value
}

function formatDistance(meters: number): string {
  if (!Number.isFinite(meters)) return 'Unknown distance'
  if (meters >= 1000) return `${(meters / 1000).toFixed(1)} km`
  return `${Math.round(meters)} m`
}

function errorText(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message.trim()
  return 'Something went wrong. Try again.'
}

function locationErrorMessage(error: GeolocationPositionError): string {
  if (error.code === error.PERMISSION_DENIED) {
    return 'Location permission was denied. Allow browser location access or update the responder GPS another way.'
  }
  if (error.code === error.TIMEOUT) {
    return 'Location request timed out. Try again when GPS signal is available.'
  }
  return 'Browser could not determine your location. Check that location services are enabled.'
}

function selectedCandidateOf(
  flow: ResponderAssignmentFlow,
): ResponderCandidate | null {
  if (!flow.recommendations) return null
  return (
    flow.recommendations.candidates.find(
      candidate => candidate.responder_id === flow.selectedResponderId,
    ) ?? null
  )
}

export default function ResponderAssignment({
  incident,
  controller,
}: {
  incident: Incident
  controller: ResponderAssignmentController
}) {
  const { flow, responders, onFind, onSelect, onAssign, onLocationUpdated } = controller
  const hasReportGps = incidentCoordinates(incident) != null
  const [chosenLocationResponderId, setChosenLocationResponderId] = useState<number | null>(null)
  const [locating, setLocating] = useState(false)
  const [locationMessage, setLocationMessage] = useState<string | null>(null)
  const [locationError, setLocationError] = useState(false)

  // Fall back to the first registered responder without syncing state in an effect.
  const locationResponderId =
    chosenLocationResponderId != null &&
    responders.some(item => item.id === chosenLocationResponderId)
      ? chosenLocationResponderId
      : (responders[0]?.id ?? null)

  const selectedCandidate = selectedCandidateOf(flow)
  const candidates = flow.recommendations?.candidates ?? []

  function shareLocation() {
    if (locationResponderId == null) {
      setLocationError(true)
      setLocationMessage('Select a responder before sharing a location.')
      return
    }
    if (!navigator.geolocation) {
      setLocationError(true)
      setLocationMessage('This browser does not support geolocation.')
      return
    }
    const responderId = locationResponderId
    const responderName = responders.find(item => item.id === responderId)?.name ?? 'Responder'
    setLocating(true)
    setLocationError(false)
    setLocationMessage('Requesting one-time browser location…')
    navigator.geolocation.getCurrentPosition(
      position => {
        const lat = position.coords.latitude
        const lon = position.coords.longitude
        void updateResponderLocation(responderId, { lat, lon })
          .then(() => {
            setLocationError(false)
            setLocationMessage(
              `GPS saved for ${responderName} (${lat.toFixed(5)}, ${lon.toFixed(5)}).`,
            )
            onLocationUpdated()
          })
          .catch(error => {
            setLocationError(true)
            setLocationMessage(errorText(error))
          })
          .finally(() => setLocating(false))
      },
      error => {
        setLocationError(true)
        setLocationMessage(locationErrorMessage(error))
        setLocating(false)
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 },
    )
  }

  return (
    <section
      className="detail-block responder-assignment"
      aria-label="Smart responder assignment"
    >
      <h4>Responder assignment</h4>

      {flow.assignment ? (
        <div className="assignment-confirmation" role="status">
          <span className="assignment-confirmation-kicker">Responder assigned</span>
          <strong>{flow.assignment.responder.name}</strong>
          <span className="assignment-confirmation-meta">
            {specialisationLabel(flow.assignment.responder.specialisation)} ·{' '}
            {flow.assignment.responder.availability} · ETA {flow.assignment.eta_minutes} min ·{' '}
            {formatDistance(flow.assignment.distance_m)}
          </span>
          <span className="assignment-confirmation-meta">
            Report #{flow.assignment.report_id} · score {flow.assignment.score.toFixed(1)} ·
            road route saved
          </span>
        </div>
      ) : (
        <>
          {flow.loadingAssignment ? (
            <p className="field-note">Checking for an existing assignment…</p>
          ) : null}

          {!hasReportGps ? (
            <p className="assignment-warning" role="note">
              This report has no GPS coordinates, so a road route cannot be calculated.
            </p>
          ) : null}

          <button
            type="button"
            className="find-responder-button"
            onClick={onFind}
            disabled={!hasReportGps || flow.loadingRecommendations}
          >
            {flow.loadingRecommendations ? 'Finding best responders…' : 'Find Best Responder'}
          </button>

          {flow.recommendationError ? (
            <p className="assignment-error" role="alert">
              {flow.recommendationError}
            </p>
          ) : null}

          {flow.recommendations && candidates.length === 0 ? (
            <p className="assignment-empty" role="status">
              No available responders with a current GPS fix were found.
            </p>
          ) : null}

          {candidates.length > 0 ? (
            <div
              className="responder-candidates"
              role="radiogroup"
              aria-label="Recommended responders"
            >
              {candidates.map((candidate, index) => {
                const selected = candidate.responder_id === flow.selectedResponderId
                return (
                  <button
                    key={candidate.responder_id}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    className={`responder-candidate ${selected ? 'selected' : ''}`}
                    onClick={() => onSelect(candidate.responder_id)}
                  >
                    <span className="candidate-rank">#{index + 1}</span>
                    <span className="candidate-main">
                      <strong>{candidate.name}</strong>
                      <span className="candidate-meta">
                        {specialisationLabel(candidate.specialisation)} ·{' '}
                        {candidate.availability}
                      </span>
                      <span className="candidate-meta">
                        {formatDistance(candidate.distance_m)} road · ETA{' '}
                        {candidate.eta_minutes} min · score {candidate.score.toFixed(1)}
                      </span>
                      <span className="candidate-why">{candidate.explanation}</span>
                    </span>
                  </button>
                )
              })}
            </div>
          ) : null}

          {selectedCandidate ? (
            <div className="assignment-preview">
              <p className="field-note">
                Actual OSRM road route previewed on the map: {selectedCandidate.eta_minutes}{' '}
                min · {formatDistance(selectedCandidate.distance_m)}.
              </p>
              {flow.assignmentError ? (
                <p className="assignment-error" role="alert">
                  {flow.assignmentError}
                </p>
              ) : null}
              <button
                type="button"
                className="assign-responder-button"
                onClick={onAssign}
                disabled={flow.assigning}
              >
                {flow.assigning
                  ? 'Assigning responder…'
                  : `Assign ${selectedCandidate.name}`}
              </button>
            </div>
          ) : null}
        </>
      )}

      <details className="responder-gps-panel">
        <summary>Responder GPS location</summary>
        <p className="field-note">
          One-time browser location only. No continuous background tracking.
        </p>
        <div className="responder-gps-controls">
          <select
            aria-label="Responder to update"
            value={locationResponderId ?? ''}
            onChange={event => {
              const value = Number(event.target.value)
              setChosenLocationResponderId(Number.isFinite(value) ? value : null)
            }}
            disabled={!responders.length}
          >
            {responders.length === 0 ? (
              <option value="">No responders registered</option>
            ) : (
              responders.map(responder => (
                <option key={responder.id} value={responder.id}>
                  {responder.name} ({responder.availability})
                </option>
              ))
            )}
          </select>
          <button
            type="button"
            onClick={shareLocation}
            disabled={locating || locationResponderId == null}
          >
            {locating ? 'Locating…' : 'Use my location'}
          </button>
        </div>
        {locationMessage ? (
          <p
            className={`responder-gps-message ${locationError ? 'error' : ''}`}
            role={locationError ? 'alert' : 'status'}
          >
            {locationMessage}
          </p>
        ) : null}
      </details>
    </section>
  )
}
