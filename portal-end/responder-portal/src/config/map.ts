// Fallback map view shown on first load and when the dispatcher resets the map.
// Override with VITE_MAP_DEFAULT_LAT / VITE_MAP_DEFAULT_LNG / VITE_MAP_DEFAULT_ZOOM.
// The built-in fallback is the ResQMesh operating area in Bengaluru, India,
// derived from the genuine report GPS cluster in the portal database.
const FALLBACK_CENTER: [number, number] = [12.9846, 77.7621]
const FALLBACK_ZOOM = 15

export const MIN_MAP_ZOOM = 11
export const MAX_MAP_ZOOM = 19

// CARTO basemap API key. The checked-in key is the portal's existing CARTO
// raster key; deployments can override it with VITE_CARTO_API_KEY.
const FALLBACK_CARTO_KEY = 'cb1_3z1f_1_5d09fcb81bc5744792fbd5f9'
const CARTO_KEY =
  (import.meta.env.VITE_CARTO_API_KEY as string | undefined)?.trim() || FALLBACK_CARTO_KEY

// CARTO raster tiles are optional. Set VITE_CARTO_TILES_ENABLED=false to keep
// the local GeoJSON streets/markers/coordinate display without any external map
// requests. Even when enabled, the map drops tiles automatically when offline
// or when tile requests fail, so the incident dashboard keeps working.
function readTilesEnabled(): boolean {
  const raw = (import.meta.env.VITE_CARTO_TILES_ENABLED as string | undefined)?.trim().toLowerCase()
  return !['0', 'false', 'off', 'no'].includes(raw ?? '')
}

export const CARTO_TILES_ENABLED = readTilesEnabled()

export const MAP_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>'

export type MapTheme = 'light' | 'dark'

export interface MapTileStyle {
  url: string
  attribution: string
  subdomains: string
  maxZoom: number
}

// Voyager (light) and Dark Matter (dark) are CARTO's high-detail CARTO basemaps
// with street hierarchy and labels. Requests use @2x raster tiles so the map
// stays sharp on both standard and high-DPI displays; Leaflet keeps a 256px
// layout grid, so switching styles never changes the camera or tile grid.
export const MAP_TILE_STYLES: Record<MapTheme, MapTileStyle> = {
  light: {
    url: `https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}@2x.png?key=${CARTO_KEY}`,
    attribution: MAP_ATTRIBUTION,
    subdomains: 'abcd',
    maxZoom: MAX_MAP_ZOOM,
  },
  dark: {
    url: `https://{s}.basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}@2x.png?key=${CARTO_KEY}`,
    attribution: MAP_ATTRIBUTION,
    subdomains: 'abcd',
    maxZoom: MAX_MAP_ZOOM,
  },
}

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
