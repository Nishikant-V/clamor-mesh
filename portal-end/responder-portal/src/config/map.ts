// Offline-first basemap configuration for the portal map.
//
// Street tiles come from a locally bundled Protomaps vector PMTiles archive
// (public/maps/bengaluru.pmtiles) rendered by protomaps-leaflet on a canvas
// Leaflet GridLayer. No external tile, font or glyph servers are contacted.
// The archive covers 77.44-77.89 E, 12.64-13.18 N with detailed z12-15 tiles
// for central Bengaluru and the full responder service region; see
// public/maps/README.md for provenance and verification.

// Full responder service region shown by the default map viewport:
//   - North/East: Hoskote, Sulibele, Koralur, Beguru
//   - Whitefield: Channasandra (MVJ College), Kadugodi, Nagondanahalli,
//     Whitefield, Whitefield-Hoskote Road, Channasandra Main Road
//   - South: Sarjapura, Attibele, Anekal, Hosur
// plus surrounding villages and connecting roads. The bundled archive has
// verified z12-15 detail across this service region (see OFFLINE_MAP_BOUNDS
// and the coverage note below).
export const PORTAL_REGION_BOUNDS: [[number, number], [number, number]] = [
  [12.674, 77.66],
  [13.146, 77.86],
]

// Fallback/default camera for the full service region. On first load the map
// fits PORTAL_REGION_BOUNDS to the actual map viewport instead of relying on
// this fixed centre/zoom; these values remain the pre-fit fallback and support
// optional VITE_MAP_DEFAULT_* overrides.
export const OFFLINE_MAP_CENTER: [number, number] = [12.91, 77.76]
const FALLBACK_CENTER: [number, number] = OFFLINE_MAP_CENTER
const FALLBACK_ZOOM = 10.5

// Low enough to fit the complete service region on narrow/mobile screens;
// high enough to inspect street-level detail (the z15 archive is overzoomed
// above maxDataZoom).
export const MIN_MAP_ZOOM = 9
export const MAX_MAP_ZOOM = 18

// Public path (relative to BASE_URL) of the bundled vector basemap.
export const OFFLINE_MAP_FILE = 'maps/bengaluru.pmtiles'
// Source archive zooms are 0..15; protomaps-leaflet overzooms vector tiles for
// display zooms above 15 (maxDataZoom = 15).
export const OFFLINE_MAP_MAX_DATA_ZOOM = 15
// The bundled archive's extent verified from its PMTiles header. It covers
// central Bengaluru and the whole responder service region with detailed
// z12-15 tiles: Hoskote, Sulibele, Koralur, Beguru, the Whitefield/
// Channasandra corridor, Sarjapura, Attibele, Anekal and Hosur.
export const OFFLINE_MAP_BOUNDS: [[number, number], [number, number]] = [
  [12.64, 77.44],
  [13.18, 77.89],
]
export const OFFLINE_MAP_EXTENT_LABEL =
  `${OFFLINE_MAP_BOUNDS[0][1]}-${OFFLINE_MAP_BOUNDS[1][1]} E, ${OFFLINE_MAP_BOUNDS[0][0]}-${OFFLINE_MAP_BOUNDS[1][0]} N`

// Short, honest UI text/tooltip for the bundled archive's verified detail.
export const OFFLINE_MAP_COVERAGE_LABEL = 'Offline detail: full service region (z12-15)'
export const OFFLINE_MAP_COVERAGE_NOTE =
  `Verified detailed offline tiles (zooms 12-15) cover central Bengaluru and the full responder service region (Hoskote, Sulibele, Koralur, Beguru, Whitefield/Channasandra, Sarjapura, Attibele, Anekal and Hosur) within the archive extent (${OFFLINE_MAP_EXTENT_LABEL}). Outside that extent, tiles may be coarse or unavailable.`

export const MAP_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors | <a href="https://protomaps.com" target="_blank" rel="noopener noreferrer">Protomaps</a>'

export type MapTheme = 'light' | 'dark'

function readEnvNumber(value: string | undefined): number | null {
  const trimmed = value?.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

function readDefaultCenter(): [number, number] {
  const lat = readEnvNumber(import.meta.env.VITE_MAP_DEFAULT_LAT as string | undefined)
  const lng = readEnvNumber(import.meta.env.VITE_MAP_DEFAULT_LNG as string | undefined)
  if (lat != null && lng != null && Math.abs(lat) <= 90 && Math.abs(lng) <= 180) {
    return [lat, lng]
  }
  return [...FALLBACK_CENTER]
}

function readDefaultZoom(): number {
  const zoom = readEnvNumber(import.meta.env.VITE_MAP_DEFAULT_ZOOM as string | undefined)
  if (zoom == null) return FALLBACK_ZOOM
  return Math.max(MIN_MAP_ZOOM, Math.min(MAX_MAP_ZOOM, zoom))
}

export const DEFAULT_MAP_CENTER: [number, number] = readDefaultCenter()
export const DEFAULT_MAP_ZOOM = readDefaultZoom()

/** True when a map point is inside the bundled offline basemap archive's verified extent. */
export function isWithinOfflineMapCoverage(lat: number, lng: number): boolean {
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return false
  return (
    lat >= OFFLINE_MAP_BOUNDS[0][0] &&
    lat <= OFFLINE_MAP_BOUNDS[1][0] &&
    lng >= OFFLINE_MAP_BOUNDS[0][1] &&
    lng <= OFFLINE_MAP_BOUNDS[1][1]
  )
}
