# Terrain Relief Overlays (Contour Lines & Hillshade)

> Purpose: Specify independent Contour Lines and Hillshade map overlays generated from Mapzen Terrarium elevation tiles across the editor, shared playback, and MP4 exports.
> Audience: contributors, reviewers.
> Last reviewed: 2026-12-02.

- Problem Statement
- Solution
- User Stories
- Implementation Decisions
- Testing Decisions
- Out of Scope

Status: Implemented (2D/3D Contour Lines and Hillshade overlays). Delivered: `show_contour_lines` and `show_hillshade` fields in `RenderSpecV2` with legacy `topo-relief` normalization (`show_hillshade` defaults to `true` when omitted), independent Inspector toggles in the editor, on-the-fly Terrarium contour generation via `maplibre-contour` and native MapLibre hillshade layers with automatic light/dark palette adaptation and z-order below routes and Marked Trails, deduplicated Mapzen Terrain Tiles attribution across Editor, ShareView, and MP4 exports, worker anti-SSRF proxy Terrarium allowlist and graceful fallback on upstream errors, plus telemetry schema, API render manifest/hash, worker proxy, and web unit tests. Deferred to a separate specification: 3D Terrain overhaul (camera pitch caps, automatic 3D hillshade, and `deck.gl` route draping over 3D terrain mesh).

## Problem Statement

Today, terrain relief on the map is tied to a single map style preset (`topo-relief`), which hardcodes a Hillshade layer and leaves Contour Lines unavailable everywhere. Users on `liberty`, `positron`, `bright`, `dark`, or `satellite-hybrid` cannot toggle shaded relief or topographic contour lines to show mountain steepness and elevation context in their trip films.

## Solution

Add two independent, boolean map overlays to the render specification: **Contour Lines** and **Hillshade**. Both reuse the existing public AWS Mapzen Terrarium elevation tiles (`s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png`) with zero new backend infrastructure, zero S3 storage, and zero build pipelines. Contour Lines are generated on the fly in MapLibre via `maplibre-contour` (Web Worker + custom protocol), while Hillshade uses MapLibre's native `hillshade` layer over the Terrarium `raster-dem` source. Both overlays work identically in the Editor, ShareView, and MP4 exports (local and server-side Playwright worker).

## User Stories

1. As a trip author, I want to toggle Contour Lines on any map style, so that mountain steepness and altitude are readable in my trip film without switching basemaps.
2. As a trip author, I want to toggle Hillshade independently from Contour Lines and from the `topo-relief` preset, so that I can combine shaded relief with `liberty`, `positron`, or `bright`, or use Contour Lines alone on `dark` or `satellite-hybrid`.
3. As a viewer of a shared trip or exported MP4, I want Contour Lines and Hillshade to match the editor preview and stay below my route and Marked Trails, so that the track remains the visual focus.
4. As a trip author with existing `topo-relief` projects, I want my saved films to keep Hillshade enabled by default without manual migration, while still allowing me to turn it off.

## Implementation Decisions

### 1. Data Source & Zero-Cost Architecture

- **Elevation source**: Reuse `TERRARIUM_DEM_TILE_URL` (`https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png`, `encoding: "terrarium"`, `tileSize: 256`, `maxzoom: 15`). Geofabrik `.osm.pbf` extracts do not carry DEM or contour data and are not modified.
- **Contour Lines engine**: Use `maplibre-contour` to decode Terrarium tiles and emit vector contour tiles on the fly inside the browser / Playwright renderer via MapLibre `addProtocol`.
- **No S3 / Fargate pipeline**: No pre-baked contour PMTiles or scheduled builds are introduced.

### 2. Render Specification & Backwards Compatibility

- Add two boolean fields to `RenderSpecV2` (`spec_json`, API schemas, and render manifest):
  - `show_contour_lines: bool` (default `false`)
  - `show_hillshade: bool` (default `false` for all styles except legacy `topo-relief`)
- **Legacy `topo-relief` compatibility**:
  - When loading a saved project with `map_style: "topo-relief"` that omits `show_hillshade`, normalize `show_hillshade` to `true`.
  - When the user selects `topo-relief` in the editor, turn `show_hillshade` on by default; the user may still toggle it off explicitly.
- Both overlays work on every `MapStylePreset` in both 2D and 3D modes.

### 3. UI Controls, Intervals & Styling

- **Simple on/off toggles**: Expose two boolean switches in the editor Inspector (`Contour Lines`, `Hillshade`) with no density, colour, or opacity sliders.
- **Zoom-dependent intervals & `minzoom`**:
  - Contour lines appear only from a zoomed-in threshold (e.g. `minzoom: 10` or `11`) and elevation labels from `minzoom: 12`, keeping country/continent overviews uncluttered.
  - Major/minor intervals step automatically with zoom (e.g. z11: 100 m / 500 m, z12: 50 m / 200 m, z13: 20 m / 100 m, z14+: 10 m / 50 m).
  - Labels are always metric (`m`), matching the rest of the application.
- **Automatic palette adaptation**:
  - Light presets (`liberty`, `positron`, `bright`, `topo-relief`, `editorial-mono`): warm earthy contour lines and dark haloed labels; standard hillshade shadow/highlight.
  - Dark / imagery presets (`dark`, `satellite-hybrid`): light semi-transparent contour lines and dark-haloed light labels; subdued hillshade contrast so imagery stays readable.

### 4. Map Layer Z-Order

From bottom to top:

1. Basemap land, water, and landcover fills
2. **Hillshade** (`trip-topo-hillshade`)
3. **Contour Lines** (minor and major line layers)
4. Basemap roads, paths, railways, bridges, and buildings
5. **Marked Trails** line layers
6. Basemap labels, **Contour Lines** elevation labels, and **Marked Trails** line labels
7. User **Route**, stops, pins, and active marker (`deck.gl` interleaved above the MapLibre style)

### 5. Map Attribution

- Update `buildMapAttributionCredits` in `apps/web/src/lib/geo/map-attribution.ts` so `Elevation: Mapzen Terrain Tiles` is emitted **once** whenever any DEM-backed feature is active (`map_style === "topo-relief"`, `show_hillshade`, or `show_contour_lines`), and flows through the layout solver in Editor, ShareView, and MP4 exports.

### 6. MP4 Export & Worker Anti-SSRF Proxy

- In Playwright server renders (`apps/worker`), Terrarium tile requests initiated by `maplibre-contour` continue to traverse the existing IP-pinned anti-SSRF proxy (`httpx.AsyncClient(follow_redirects=False)`) and tile cache.
- `RenderHarnessPage` waits deterministically for active contour and hillshade tiles to settle before capturing each frame, with proxy retries on transient failures.
- If the external AWS Terrarium bucket is permanently unreachable, the editor and worker degrade gracefully (log a warning and render without the DEM overlay rather than aborting the entire film export).

## Testing Decisions

- **Frontend unit tests (`apps/web`)**:
  - `map-config.ts`: `mapStyleKey` changes when `show_contour_lines` or `show_hillshade` toggles; `sanitizeMapStyle` injects Hillshade and Contour Lines in the exact z-order for light and dark presets; legacy `topo-relief` without `show_hillshade` defaults to Hillshade enabled and honours explicit `show_hillshade: false`.
  - `map-attribution.ts`: emits `Elevation: Mapzen Terrain Tiles` once for any combination of `topo-relief`, `show_hillshade`, and `show_contour_lines`, and omits it when none are active.
  - `types.ts`: round-trip normalization and defaults for `show_contour_lines` and `show_hillshade`.
- **API / Worker tests (`apps/api`, `apps/worker`)**:
  - Render spec validation and manifest serialization preserve `show_contour_lines` and `show_hillshade` and include them in render idempotency hashes.
  - Worker proxy tests verify Terrarium tile forwarding/caching and graceful fallback on upstream errors.
- **Visual / browser QA**:
  - Verify light (`liberty`), dark (`dark`), and imagery (`satellite-hybrid`) styles with Contour Lines + Marked Trails + route in live preview and a short rendered clip.

## Out of Scope

- **3D Terrain overhaul**: Fixing 3D camera pitch caps (`fit-track`), automatic 3D hillshade, and draping `deck.gl` routes over 3D terrain mesh is deferred to a separate specification.
- **Pre-baked contour PMTiles**: Building or hosting contour vector tiles from Copernicus DEM or SRTM on S3.
- **Custom contour styling controls**: User-configurable interval, colour, opacity, or imperial (`ft`) unit toggles.
