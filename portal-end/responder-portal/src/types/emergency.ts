import type { RouteCoordinate } from './responder'

export type FacilityCategory = 'hospital' | 'police_station' | 'fire_station'
export type DispatchStatus = 'dispatch_initiated' | 'in_progress' | 'completed'

export interface EmergencyFacility {
  id: number
  source_ref: string
  name: string
  category: FacilityCategory
  category_label: string
  lat: number
  lon: number
  address: string
  phone: string
  website: string
  email: string
  source: string
}

export interface NearestResponderCandidate {
  facility: EmergencyFacility
  facility_id: number
  name: string
  category: FacilityCategory
  category_label: string
  lat: number
  lon: number
  address: string
  phone: string
  website: string
  email: string
  distance_m: number
  duration_s: number
  eta_minutes: number
  route_geometry: RouteCoordinate[]
}

export interface NearestRespondersResponse {
  report_id: number
  incident_category: string
  required_category: FacilityCategory
  required_category_label: string
  simulated: boolean
  candidates: NearestResponderCandidate[]
}

export interface DispatchRecord {
  id: number
  report_id: number
  facility_id: number
  responder_category: FacilityCategory
  responder_category_label: string
  status: DispatchStatus
  status_label: string
  distance_m: number
  duration_s: number
  eta_minutes: number
  route_geometry: RouteCoordinate[]
  simulated: boolean
  simulation_notice: string
  created_at: string
  updated_at: string
  facility: EmergencyFacility
}
