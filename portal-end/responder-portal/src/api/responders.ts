import { request } from './client'
import type {
  RecommendationResponse,
  ResponderAssignment,
  ResponderProfile,
} from '../types/responder'

export function listResponders(): Promise<ResponderProfile[]> {
  return request('/api/responders')
}

export function updateResponderLocation(
  responderId: number,
  location: { lat: number; lon: number },
): Promise<ResponderProfile> {
  return request(`/api/responders/${responderId}/location`, {
    method: 'POST',
    body: JSON.stringify(location),
  })
}

export function recommendResponders(reportId: number): Promise<RecommendationResponse> {
  return request(`/api/reports/${reportId}/responders/recommend`, {
    method: 'POST',
  })
}

export function getReportAssignment(reportId: number): Promise<ResponderAssignment | null> {
  return request(`/api/reports/${reportId}/assignment`)
}

export function assignResponder(
  reportId: number,
  responderId: number,
): Promise<ResponderAssignment> {
  return request(`/api/reports/${reportId}/assignments`, {
    method: 'POST',
    body: JSON.stringify({ responder_id: responderId }),
  })
}
