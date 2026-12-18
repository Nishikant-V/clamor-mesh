import type { Incident } from '../types/incident'

export type IncidentPoint = [number, number]

function parseLocationText(value: string): IncidentPoint | null {
  const text = value.trim()
  if (!text) return null
  const values = text.split(',').map(part => Number(part.trim()))
  if (values.length !== 2) return null
  const [lat, lon] = values
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null
  return [lat, lon]
}

/** Resolve the best available map coordinate for a report. */
export function incidentCoordinates(
  incident: Pick<Incident, 'lat' | 'lon' | 'location'>,
): IncidentPoint | null {
  if (
    incident.lat != null &&
    incident.lon != null &&
    Number.isFinite(incident.lat) &&
    Number.isFinite(incident.lon) &&
    Math.abs(incident.lat) <= 90 &&
    Math.abs(incident.lon) <= 180
  ) {
    return [incident.lat, incident.lon]
  }
  return parseLocationText(incident.location)
}

/** Human-readable place name, or empty when only raw coordinates were shared. */
export function incidentPlace(incident: Pick<Incident, 'placeName' | 'location' | 'lat' | 'lon'>): string {
  const named = (incident.placeName ?? '').trim()
  if (named) {
    // Legacy reports can store raw "lat,lon" in `location`; avoid showing it as a place name.
    if (parseLocationText(named) && incidentCoordinates(incident) != null) return ''
    return named
  }
  const raw = (incident.location ?? '').trim()
  if (!raw) return ''
  if (parseLocationText(raw) && incidentCoordinates(incident) != null) return ''
  return raw
}

/** True when a report has neither a named place nor usable coordinates. */
export function hasIncidentLocation(
  incident: Pick<Incident, 'placeName' | 'location' | 'lat' | 'lon'>,
): boolean {
  return incidentCoordinates(incident) != null || incidentPlace(incident) !== ''
}
