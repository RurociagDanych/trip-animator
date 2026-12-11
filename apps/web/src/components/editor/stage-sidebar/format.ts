/** Pure label formatters for stage sidebar rows and the editor form. */
import type { StageCameraOverride } from "../../../lib/api/types";

export function buildDefaultSplitName(baseName: string, suffix: string): string {
  const maxBaseLen = Math.max(1, 200 - suffix.length);
  return `${baseName.slice(0, maxBaseLen)}${suffix}`;
}

export function formatSpeedMultiplier(speed: number): string {
  if (!Number.isFinite(speed)) {
    return "1×";
  }
  return `${Number(speed.toFixed(2))}×`;
}

export function formatStageFocusBadge(override: StageCameraOverride): string {
  const speedLabel = formatSpeedMultiplier(override.speed_multiplier);
  if (override.focus_mode === "street") {
    return `Street · ${speedLabel}`;
  }
  if (override.focus_mode === "close") {
    return `Close · ${speedLabel}`;
  }
  if (override.target_zoom !== null && Number.isFinite(override.target_zoom)) {
    return `Zoom ${override.target_zoom.toFixed(1)} · ${speedLabel}`;
  }
  return `Pace ${speedLabel}`;
}
