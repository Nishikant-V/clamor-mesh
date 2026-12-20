/**
 * Build the offline Bengaluru road-routing graph from the bundled PMTiles
 * archive. This is a development-time build step; the portal and backend only
 * read the generated JSON at runtime.
 *
 * Source: public/maps/bengaluru.pmtiles (Protomaps Basemap / OpenStreetMap).
 * Output:
 *   responder-portal/public/maps/bengaluru-roads.graph.json
 *   backend/data/bengaluru_roads.graph.json
 *
 * Usage (from responder-portal):
 *   node scripts/build-bengaluru-road-graph.mjs
 */
import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { PMTiles } from 'pmtiles'
import { VectorTile } from '@mapbox/vector-tile'
import Pbf from 'pbf'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PORTAL_DIR = path.resolve(HERE, '..')
const BACKEND_DATA_DIR = path.resolve(PORTAL_DIR, '../backend/data')
const SOURCE_PATH = path.join(PORTAL_DIR, 'public/maps/bengaluru.pmtiles')
const FRONTEND_OUT = path.join(PORTAL_DIR, 'public/maps/bengaluru-roads.graph.json')
const BACKEND_OUT = path.join(BACKEND_DATA_DIR, 'bengaluru_roads.graph.json')

const ZOOM = 15
const SNAP_METERS = 35
const COORD_SCALE = 1_000_000
const INCLUDED_KINDS = new Set(['major_road', 'minor_road', 'highway'])
const EXCLUDED_DETAILS = new Set([
  'footway',
  'path',
  'steps',
  'cycleway',
  'pedestrian',
  'rail',
])
const LAT_METERS = 111_000

class BufferSource {
  constructor(buffer, name) {
    this.buffer = buffer
    this.name = name
  }

  getKey() {
    return this.name
  }

  async getBytes(offset, length) {
    return {
      data: this.buffer.buffer.slice(
        this.buffer.byteOffset + offset,
        this.buffer.byteOffset + offset + length,
      ),
    }
  }
}

function lonToTileX(lon, zoom) {
  const n = 2 ** zoom
  return Math.floor(((lon + 180) / 360) * n)
}

function latToTileY(lat, zoom) {
  const n = 2 ** zoom
  const radians = (lat * Math.PI) / 180
  return Math.floor(
    ((1 - Math.log(Math.tan(radians) + 1 / Math.cos(radians)) / Math.PI) / 2) * n,
  )
}

function tilePointToLatLon(tileX, tileY, px, py, extent, zoom) {
  const n = 2 ** zoom
  const lon = ((tileX + px / extent) / n) * 360 - 180
  const y = (tileY + py / extent) / n
  const lat = (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI
  return [lat, lon]
}

function edgeCostMeters(a, b) {
  const lonScale = LAT_METERS * Math.cos(((a[0] + b[0]) / 2) * (Math.PI / 180))
  return Math.hypot((b[0] - a[0]) * LAT_METERS, (b[1] - a[1]) * lonScale)
}

async function main() {
  const archiveBytes = await fs.readFile(SOURCE_PATH)
  const sourceSha = crypto.createHash('sha256').update(archiveBytes).digest('hex')
  const archive = new PMTiles(new BufferSource(archiveBytes, 'bengaluru.pmtiles'))
  const header = await archive.getHeader()

  const x0 = lonToTileX(header.minLon, ZOOM)
  const x1 = lonToTileX(header.maxLon, ZOOM)
  const y0 = latToTileY(header.maxLat, ZOOM)
  const y1 = latToTileY(header.minLat, ZOOM)

  const points = []
  const segments = [] // [aIndex, bIndex, oneway]
  const kindCounts = {}
  let features = 0
  let tilesRead = 0

  for (let x = x0; x <= x1; x += 1) {
    for (let y = y0; y <= y1; y += 1) {
      const tile = await archive.getZxy(ZOOM, x, y)
      if (!tile) continue
      tilesRead += 1
      const vectorTile = new VectorTile(new Pbf(tile.data))
      const layer = vectorTile.layers.roads
      if (!layer) continue
      const extent = layer.extent || 4096
      for (let index = 0; index < layer.length; index += 1) {
        const feature = layer.feature(index)
        const kind = feature.properties?.kind
        const detail = feature.properties?.kind_detail
        if (!INCLUDED_KINDS.has(kind)) continue
        if (detail && EXCLUDED_DETAILS.has(detail)) continue
        if (feature.type !== 2) continue // LineString only
        let used = false
        for (const line of feature.loadGeometry()) {
          if (line.length < 2) continue
          used = true
          const base = points.length
          for (const point of line) {
            points.push(tilePointToLatLon(x, y, point.x, point.y, extent, ZOOM))
          }
          const oneway = feature.properties?.oneway === 'yes'
          for (let j = 1; j < line.length; j += 1) {
            segments.push([base + j - 1, base + j, oneway])
          }
        }
        if (used) {
          features += 1
          kindCounts[kind] = (kindCounts[kind] || 0) + 1
        }
      }
    }
  }

  // Cluster road vertices within SNAP_METERS so tile-clipped ends, divided
  // highways and intersection stubs share one routable node.
  const cellLat = SNAP_METERS / LAT_METERS
  const grid = new Map()
  const clusters = []
  const pointToCluster = new Int32Array(points.length)
  for (let index = 0; index < points.length; index += 1) {
    const [lat, lon] = points[index]
    const lonCell = cellLat / Math.cos((lat * Math.PI) / 180)
    const gx = Math.round(lat / cellLat)
    const gy = Math.round(lon / lonCell)
    let found = -1
    for (let dx = -1; dx <= 1 && found < 0; dx += 1) {
      for (let dy = -1; dy <= 1 && found < 0; dy += 1) {
        const bucket = grid.get(`${gx + dx},${gy + dy}`)
        if (!bucket) continue
        for (const candidate of bucket) {
          const center = clusters[candidate]
          const scale = LAT_METERS * Math.cos((lat * Math.PI) / 180)
          const distance = Math.hypot(
            (lat - center[0]) * LAT_METERS,
            (lon - center[1]) * scale,
          )
          if (distance <= SNAP_METERS) {
            found = candidate
            break
          }
        }
      }
    }
    if (found < 0) {
      found = clusters.length
      clusters.push([lat, lon])
      const key = `${gx},${gy}`
      let bucket = grid.get(key)
      if (!bucket) {
        bucket = []
        grid.set(key, bucket)
      }
      bucket.push(found)
    }
    pointToCluster[index] = found
  }

  // Deduplicate directed edges, preserving one-way direction.
  const directed = new Map() // key `${u}:${v}` -> [u, v, cost]
  const addEdge = (u, v, cost) => {
    const key = `${u}:${v}`
    const existing = directed.get(key)
    if (!existing || cost < existing[2]) directed.set(key, [u, v, cost])
  }
  for (const [aIndex, bIndex, oneway] of segments) {
    const u = pointToCluster[aIndex]
    const v = pointToCluster[bIndex]
    if (u === v) continue
    const cost = edgeCostMeters(clusters[u], clusters[v])
    addEdge(u, v, cost)
    if (!oneway) addEdge(v, u, cost)
  }

  const edges = [...directed.values()].sort((left, right) =>
    left[0] !== right[0] ? left[0] - right[0] : left[1] - right[1],
  )

  // Weakly-connected component stats (matches graph connectivity for sanity).
  const adjacency = Array.from({ length: clusters.length }, () => [])
  for (const [u, v] of edges) {
    adjacency[u].push(v)
    adjacency[v].push(u)
  }
  const seen = new Uint8Array(clusters.length)
  const componentSizes = []
  for (let start = 0; start < clusters.length; start += 1) {
    if (seen[start]) continue
    let size = 0
    const stack = [start]
    seen[start] = 1
    while (stack.length) {
      const current = stack.pop()
      size += 1
      for (const next of adjacency[current]) {
        if (!seen[next]) {
          seen[next] = 1
          stack.push(next)
        }
      }
    }
    componentSizes.push(size)
  }
  componentSizes.sort((a, b) => b - a)

  const flatNodes = []
  for (const [lat, lon] of clusters) {
    flatNodes.push(Math.round(lat * COORD_SCALE), Math.round(lon * COORD_SCALE))
  }
  const flatEdges = []
  for (const [u, v] of edges) flatEdges.push(u, v)

  let minLat = Infinity
  let maxLat = -Infinity
  let minLon = Infinity
  let maxLon = -Infinity
  for (const [lat, lon] of clusters) {
    if (lat < minLat) minLat = lat
    if (lat > maxLat) maxLat = lat
    if (lon < minLon) minLon = lon
    if (lon > maxLon) maxLon = lon
  }
  const graph = {
    format: 'net0-road-graph-v1',
    source: 'public/maps/bengaluru.pmtiles',
    source_sha256: sourceSha,
    source_layer: 'roads',
    extraction: {
      zoom: ZOOM,
      kinds: [...INCLUDED_KINDS],
      excluded_kind_details: [...EXCLUDED_DETAILS],
      snap_meters: SNAP_METERS,
      note: 'Road vertices within snap_meters are merged; edges are directed and one-way aware. Edge length is derived from node coordinates by readers.',
    },
    bounds: {
      min_lat: minLat,
      min_lon: minLon,
      max_lat: maxLat,
      max_lon: maxLon,
    },
    coordinate_scale: COORD_SCALE,
    nodes: flatNodes,
    edges: flatEdges,
    stats: {
      tiles_read: tilesRead,
      features,
      kind_counts: kindCounts,
      raw_points: points.length,
      raw_segments: segments.length,
      nodes: clusters.length,
      directed_edges: edges.length,
      undirected_pairs: edges.length / 2,
      components: componentSizes.length,
      largest_component: componentSizes[0] ?? 0,
    },
  }

  const serialized = JSON.stringify(graph)
  await fs.writeFile(FRONTEND_OUT, serialized)
  await fs.mkdir(BACKEND_DATA_DIR, { recursive: true })
  await fs.writeFile(BACKEND_OUT, serialized)
  const checksum = crypto.createHash('sha256').update(serialized).digest('hex')
  console.log(
    JSON.stringify(
      {
        output_bytes: Buffer.byteLength(serialized),
        output_sha256: checksum,
        frontend: path.relative(PORTAL_DIR, FRONTEND_OUT),
        backend: path.relative(PORTAL_DIR, BACKEND_OUT),
        stats: graph.stats,
      },
      null,
      2,
    ),
  )
}

await main()
