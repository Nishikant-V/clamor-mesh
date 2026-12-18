export type ResponderAvailability = 'AVAILABLE' | 'ASSIGNED' | 'BUSY' | 'OFFLINE'

export interface ResponderProfile {
  id: number
  name: string
  specialisation: string
  availability: ResponderAvailability
  lat: number | null
  lon: number | null
  gps_updated_at: string | null
  created_at: string
  gps_stale: boolean
}

export type RouteCoordinate = [number, number]

export interface ResponderCandidate {
  responder_id: number
  name: string
  specialisation: string
  availability: ResponderAvailability
  lat: number
  lon: number
  gps_updated_at?: string | null
  distance_m: number
  duration_s: number
  eta_minutes: number
  score: number
  explanation: string
  route_geometry: RouteCoordinate[]
}

export interface RecommendationResponse {
  report_id: number
  required_specialisations: string[]
  candidates: ResponderCandidate[]
}

export interface ResponderAssignment {
  id: number
  report_id: number
  responder_id: number
  active: boolean
  distance_m: number
  duration_s: number
  eta_minutes: number
  score: number
  explanation: string
  route_geometry: RouteCoordinate[]
  assigned_at: string
  responder: ResponderProfile
}
