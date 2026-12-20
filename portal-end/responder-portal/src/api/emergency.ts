import { request } from './client'
import type {
  DispatchRecord,
  DispatchStatus,
  NearestRespondersResponse,
} from '../types/emergency'

/** Locally stored verified emergency facilities nearest to an incident, with local road routes. */
export function findNearestResponders(reportId: number): Promise<NearestRespondersResponse> {
  return request(`/api/reports/${reportId}/nearest-responders`)
}

export function listDispatches(reportId: number): Promise<DispatchRecord[]> {
  return request(`/api/reports/${reportId}/dispatches`)
}

export function createOfflineDispatch(
  reportId: number,
  facilityId: number,
): Promise<DispatchRecord> {
  return request(`/api/reports/${reportId}/dispatches`, {
    method: 'POST',
    body: JSON.stringify({ facility_id: facilityId }),
  })
}

export function updateOfflineDispatchStatus(
  dispatchId: number,
  status: DispatchStatus,
): Promise<DispatchRecord> {
  return request(`/api/dispatches/${dispatchId}`, {
    method: 'PATCH',
    body: JSON.stringify({ status }),
  })
}
