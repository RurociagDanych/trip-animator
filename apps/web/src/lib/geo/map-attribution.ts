import type { MapStylePreset } from "../api/types";

export const OSM_CONTRIBUTORS_CREDIT = "© OpenStreetMap contributors";
export const MAPZEN_ELEVATION_CREDIT = "Elevation: Mapzen Terrain Tiles";

const BASEMAP_CREDITS = ["© OpenFreeMap", "© OpenMapTiles", OSM_CONTRIBUTORS_CREDIT] as const;

export interface AttributionTerrainReliefOptions {
  showHillshade?: boolean;
  showContourLines?: boolean;
}

export function buildMapAttributionCredits(
  styleId: MapStylePreset,
  markedTrailsDataDate?: string | null,
  terrainRelief?: AttributionTerrainReliefOptions,
): readonly string[] {
  const credits: string[] = [...BASEMAP_CREDITS];
  if (markedTrailsDataDate) {
    credits.push(`Marked Trails data: ${markedTrailsDataDate}`);
  }
  const hasElevationOverlay =
    styleId === "topo-relief" ||
    Boolean(terrainRelief?.showHillshade) ||
    Boolean(terrainRelief?.showContourLines);
  if (hasElevationOverlay) {
    credits.push(MAPZEN_ELEVATION_CREDIT);
  }
  if (styleId === "satellite-hybrid") {
    credits.push("Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User Community");
  }
  return credits;
}

export function formatMapAttributionCredits(credits: readonly string[]): string {
  return credits.join(" · ");
}
