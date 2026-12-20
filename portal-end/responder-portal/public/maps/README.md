# Bundled offline map and routing data

The portal map renders a locally hosted street basemap and makes no external
tile, font, glyph, geocoding or routing requests. All files below are copied
into the production build by Vite from `public/`.

## Bengaluru offline street basemap (primary)

`bengaluru.pmtiles` is a regional cutout of the **Protomaps Basemap** vector
tile archive (PMTiles v3, MVT vector tiles, gzip-compressed). It is rendered
offline in the existing Leaflet map with `protomaps-leaflet` (light and dark
flavors). The browser fetches this single file from the local portal server
and reads tiles from it in memory, so the map works on static servers without
HTTP Range support.

- **Source archive:** `https://build.protomaps.com/20261218.pmtiles`
  (Protomaps daily build, basemap version 4.15.2, planetiler 0.10.2).
- **Underlying data:** OpenStreetMap, snapshot through OSM replication
  sequence `125037` at `2026-12-18T04:00:00Z`; Natural Earth for low-zoom
  layers.
- **Coverage:** archive header extent covers `77.44, 12.64` to `77.89, 13.18`.
  It retains the existing central Bengaluru extraction area (15.3 km radius
  polygon around MG Road Metro Station) and adds the full wider responder
  service region with detailed tiles through z15. Detailed z12-z15 tiles were
  verified at all 13 required localities: Hoskote, Sulibele, Koralur, Beguru,
  Channasandra/MVJ, Kadugodi, Nagondanahalli, Whitefield, Whitefield-Hoskote
  Road, Sarjapura, Attibele, Anekal and Hosur (52 of 52 probe tiles present
  with `roads` layer features). The archive has 2,983 tiles across zooms 0-15.
- **Size / tiles:** 39,656,469 bytes (~37.8 MiB), 2,983 vector tiles.
- **Zoom:** archive zoom range 0-15 (planet build maximum); map display allows
  zoom 9-18 and `protomaps-leaflet` overzooms z15 vector data for display zoom
  above 15 (`maxDataZoom: 15`). The default view fits the wider responder
  service region (Hoskote-Sulibele-Koralur-Beguru to Sarjapura-Attibele-Anekal-
  Hosur); the reset control returns to that region. Persisted map views use
  storage key `net0.responder.mapView.v2`.
- **Coverage notice:** the map legend labels verified detail as
  `Offline detail: full service region (z12-15)`, and a compact notice appears
  when the map centre leaves the archive extent (`77.44-77.89 E, 12.64-13.18 N`)
  or the archive/routing data cannot load. Normal framing of the responder
  service region has no coverage warning because its required localities have
  verified detailed tiles. Incident/responder/node markers, coordinates,
  clustering and controls remain usable everywhere.
- **Outside archive extent:** detailed tiles are not bundled outside
  `77.44-77.89 E, 12.64-13.18 N`; if the view is panned outside that extent,
  the notice reports the boundary and tiles may be coarse or unavailable.
- **SHA-256:** `63a6137cffb7c3137021bbb80f2647d226d40bccbbc507bac7d18d170f3441aa`

### How it was generated

Using `pmtiles` CLI v1.31.2 from the same `20261218` Protomaps snapshot:

```bash
pmtiles extract https://build.protomaps.com/20261218.pmtiles \
  public/maps/bengaluru.pmtiles \
  --bbox=77.44,12.64,77.89,13.18 --maxzoom=15
```

The `pmtiles` CLI used HTTP range requests against the remote archive. A dry
run reported 2,983 tiles; the extraction transferred about 42 MB across 37
requests and produced the ~40 MB archive in about 23 seconds. No full planet
archive is stored locally.

### Backup

The previous 15.3 km-radius archive is preserved outside `public/` at
`map-backups/bengaluru-20261218-15km-original.pmtiles` (29,773,467 bytes,
SHA-256
`aa5e921703225f9e07e06cd0b1b4ea1b952dcc25ae17d2343487ae2eab23659c`).
The previous road graph is preserved at
`map-backups/bengaluru-roads-before-expansion.graph.json` (7,861,998 bytes).
Files under `map-backups/` are not copied into the production build.

### Attribution and license

- Map data © OpenStreetMap contributors, licensed under the
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
  See https://www.openstreetmap.org/copyright.
- Basemap tiles/design by [Protomaps](https://protomaps.com) (BSD-3-Clause
  code); Natural Earth data is public domain.
- OSM attribution (`© OpenStreetMap contributors | Protomaps`) is always shown
  in the Leaflet attribution control. Preserve attribution and ODbL obligations
  when redistributing the archive.

## Local Bengaluru road-routing graph

`bengaluru-roads.graph.json` (duplicated at
`portal-end/backend/data/bengaluru_roads.graph.json`) is a compact road graph
extracted from the `roads` vector layer at zoom 15 of
`public/maps/bengaluru.pmtiles`. It powers both portal dispatch/responder
routing (`src/utils/streetRoute.ts`) and backend assignment routing
(`services/local_routing.py` via `services/osrm.py`). Both runtimes read only
this bundled JSON: no OSRM server, DNS lookup or external HTTP request is used
by default.

- **Format:** `net0-road-graph-v1`. `nodes` stores interleaved
  `lat * coordinate_scale` / `lon * coordinate_scale` integers
  (`coordinate_scale = 1,000,000`); `edges` stores interleaved directed node
  index pairs (one-way aware); `bounds`, `source_sha256`, `source_layer`,
  `extraction` and `stats` describe provenance.
- **Extraction:** zoom 15 `roads` layer features with kind `major_road`,
  `minor_road` or `highway`; features with kind detail `footway`, `path`,
  `steps`, `cycleway`, `pedestrian` or `rail` are excluded. Vertices within
  35 m are snapped to shared nodes.
- **Bounds:** graph nodes span approximately `12.629-13.187 N`,
  `77.431-77.893 E`, covering the expanded archive and its road connections.
  The graph records `source_sha256`
  `63a6137cffb7c3137021bbb80f2647d226d40bccbbc507bac7d18d170f3441aa`.
- **Stats:** 2,184 zoom-15 tiles read, 31,084 features (highway 203,
  major_road 10,103, minor_road 20,778), 987,523 raw points, 764,704 raw
  segments, 327,116 nodes, 765,831 directed edges, 10,774 connected components
  (largest 296,756 nodes).
- **Size / checksum:** 16,075,706 bytes; SHA-256
  `5c6c9baf868b3a6f6afb8e64c20fe79aecfe11f3e1ddec75274feaa63ff003a6`.
- **Regeneration (from `portal-end/responder-portal`):**
  `node scripts/build-bengaluru-road-graph.mjs`. The generator uses the dev
  dependencies `pmtiles`, `@mapbox/vector-tile` and `pbf`, reads
  `public/maps/bengaluru.pmtiles`, and writes both output files.
- **Runtime behavior:** routing snaps origin/destination to the road graph
  (bounded snap distance, 1.5 km default on the backend), runs directed
  Dijkstra over the local graph, and estimates duration at a 25 mph urban
  response speed. Coordinates outside the bundled coverage are rejected rather
  than routed. Verified local routes include Hoskote-Sulibele, Hoskote-
  Whitefield, Sarjapura-Attibele, Attibele-Anekal, Anekal-Hosur and
  Hoskote-Hosur. An optional external OSRM backend remains opt-in only through
  explicit backend environment configuration (`ROAD_ROUTING_BACKEND=osrm` or
  `OSRM_BASE_URL`).

### Attribution and license

- Road data derived from OpenStreetMap via Protomaps: © OpenStreetMap
  contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright and
  https://opendatacommons.org/licenses/odbl/1-0/). Preserve attribution and
  ODbL obligations when redistributing the graph.

## Notes

- The legacy Atlanta GeoJSON extract has been removed; no portal map or
  routing code fetches it.
- Incident coordinates remain development mock data unless created through the
  portal. Offline devices de-emphasize links; no alternate route is invented.
  No service worker/installable offline cache is implemented; the local portal
  server must remain reachable for the app and bundled map files.
