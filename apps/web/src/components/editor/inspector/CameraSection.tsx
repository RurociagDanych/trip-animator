/** Inspector camera tab: output format, camera mode, presets and director cues. */
import { Camera, Focus, Plus, RotateCcw, Sparkles, Trash2 } from "lucide-react";
import type {
  CameraKeyframe,
  CameraMode,
  CameraPreset,
  DirectorPreset,
  FollowZoomMode,
  InvalidRenderSpecValue,
  RenderFps,
  RenderSpecV2,
  ResolutionPreset,
} from "../../../lib/api/types";
import { generateDirectorKeyframes } from "../../../lib/geo/director";

const INVALID_SPEC_FIELD_LABEL: Record<InvalidRenderSpecValue["field"], string> = {
  resolution: "Output resolution",
  fps: "Frame rate",
};

const DIRECTOR_PRESETS: readonly {
  id: DirectorPreset;
  label: string;
  hint: string;
}[] = [
  { id: "none", label: "Manual", hint: "Custom static / manual cues" },
  { id: "expedition-doc", label: "Expedition Doc", hint: "Fly-in, 3D chase, summit orbit" },
  { id: "social-reel", label: "Social Reel", hint: "Punchy fast-paced orbit cuts" },
];

const CAMERA_PRESETS: readonly {
  id: CameraPreset;
  label: string;
  hint: string;
}[] = [
  { id: "flat", label: "Flat", hint: "Top-down 2D" },
  { id: "dynamic-3d", label: "Dynamic 3D", hint: "Course-ahead chase" },
  { id: "drone-orbit", label: "Drone Orbit", hint: "3D sweeping azimuth" },
];

export interface CameraSectionProps {
  spec: RenderSpecV2;
  stageCount: number;
  dayCount?: number;
  currentProgress: number;
  getCurrentProgress?: () => number;
  invalidSpecValues: InvalidRenderSpecValue[];
  suggestedUniformStageZoom?: number;
  onUpdateSpec: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
  onApplyDirectorPreset?: (preset: DirectorPreset) => void;
  onApplyUniformStageZoom?: () => void;
  onResetStageCameraOverrides?: () => void;
}

export function CameraSection({
  spec,
  stageCount,
  dayCount,
  currentProgress,
  getCurrentProgress,
  invalidSpecValues,
  suggestedUniformStageZoom,
  onUpdateSpec,
  onApplyDirectorPreset,
  onApplyUniformStageZoom,
  onResetStageCameraOverrides,
}: CameraSectionProps) {
  const effectiveDays = Math.max(1, dayCount ?? stageCount);

  function handleSelectDirectorPreset(preset: DirectorPreset) {
    if (onApplyDirectorPreset) {
      onApplyDirectorPreset(preset);
      return;
    }
    if (preset === "none") {
      onUpdateSpec({ director_preset: "none", camera_keyframes: [] });
      return;
    }
    const generated = generateDirectorKeyframes(preset, { stages: [], spec });
    onUpdateSpec({ director_preset: preset, camera_keyframes: generated });
  }

  function handleAddKeyframe() {
    const rawProgress = getCurrentProgress ? getCurrentProgress() : currentProgress;
    const clampedProgress = Math.round(Math.min(1, Math.max(0, rawProgress)) * 1000) / 1000;
    const nextKf: CameraKeyframe = {
      progress: clampedProgress,
      camera_mode: spec.camera_mode,
      camera_preset: spec.camera_preset,
      pitch_deg: spec.camera_pitch_deg,
      bearing_offset_deg: spec.camera_bearing_deg,
      zoom_offset: 0,
      speed_multiplier: 1,
      label: `Cue ${spec.camera_keyframes.length + 1}`,
    };
    onUpdateSpec({
      director_preset: "none",
      camera_keyframes: [...spec.camera_keyframes, nextKf],
    });
  }

  function handleUpdateKeyframe(idx: number, patch: Partial<CameraKeyframe>) {
    const next = spec.camera_keyframes.map((kf, i) => (i === idx ? { ...kf, ...patch } : kf));
    onUpdateSpec({ camera_keyframes: next });
  }

  function handleRemoveKeyframe(idx: number) {
    const next = spec.camera_keyframes.filter((_, i) => i !== idx);
    onUpdateSpec({ camera_keyframes: next });
  }

  return (
    <div className="space-y-4">
      {invalidSpecValues.length > 0 ? (
        <div role="alert" className="space-y-1 rounded-md border border-amber-500/60 bg-amber-500/10 px-2.5 py-2 text-xs text-ink">
          {invalidSpecValues.map((value) => (
            <p key={value.field}>
              {INVALID_SPEC_FIELD_LABEL[value.field]} &quot;{String(value.value)}&quot; is not supported and shows as {String(value.fallback)} until you pick one.
            </p>
          ))}
        </div>
      ) : null}
      <label className="block space-y-1.5">
        <span className="block font-medium text-ink-muted">Output aspect &amp; resolution</span>
        <select
          value={spec.resolution}
          onChange={(e) =>
            onUpdateSpec({ resolution: e.currentTarget.value as ResolutionPreset })
          }
          className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
        >
          <option value="1920x1080">1920×1080 (16:9 Full HD)</option>
          <option value="1280x720">1280×720 (16:9 HD)</option>
          <option value="1080x1080">1080×1080 (1:1 Square)</option>
          <option value="1080x1350">1080×1350 (4:5 Portrait)</option>
          <option value="1080x1920">1080×1920 (9:16 Vertical)</option>
          <option value="720x1280">720×1280 (9:16 HD Vertical)</option>
          <option value="720x900">720×900 (4:5 Portrait)</option>
          <option value="720x720">720×720 (1:1 Square)</option>
        </select>
      </label>

      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1.5">
          <span className="block font-medium text-ink-muted">Frame rate</span>
          <select
            value={spec.fps}
            onChange={(e) => onUpdateSpec({ fps: Number(e.currentTarget.value) as RenderFps })}
            className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
          >
            <option value={15}>15 fps</option>
            <option value={30}>30 fps</option>
            <option value={60}>60 fps</option>
          </select>
        </label>

        <label className="block space-y-1.5">
          <span className="block font-medium text-ink-muted">Duration (s)</span>
          <input
            type="number"
            min={5}
            max={180}
            value={spec.duration_seconds}
            onChange={(e) => {
              const next = Math.min(180, Math.max(5, Number(e.currentTarget.value) || 20));
              onUpdateSpec({ duration_seconds: next });
            }}
            className="tabular-telemetry w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
          />
        </label>
      </div>

      <div className="space-y-1">
        <div className="flex items-center justify-between text-ink-muted">
          <span>Animation duration</span>
          <div className="flex items-center gap-2">
            {effectiveDays > 1 ? (
              <button
                type="button"
                onClick={() => {
                  const suggested = Math.min(180, Math.max(20, Math.round(effectiveDays * 8)));
                  onUpdateSpec({ duration_seconds: suggested });
                }}
                className="rounded border border-sky-accent/40 bg-sky-accent/10 px-1.5 py-0.5 text-[10px] font-semibold text-sky-accent hover:bg-sky-accent/20"
                title={`Auto-fit duration for ${effectiveDays}-day trip`}
              >
                Auto-fit
              </button>
            ) : null}
            <span className="tabular-telemetry text-ink">{spec.duration_seconds}s</span>
          </div>
        </div>
        <input
          type="range"
          aria-label="Animation duration"
          min={5}
          max={180}
          step={1}
          value={spec.duration_seconds}
          onChange={(e) => onUpdateSpec({ duration_seconds: Number(e.currentTarget.value) })}
          className="w-full accent-sky-accent"
        />
      </div>

      <label className="block space-y-1.5">
        <span className="flex items-center gap-1.5 font-medium text-ink-muted">
          <Camera className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Camera mode</span>
        </span>
        <select
          value={spec.camera_mode}
          onChange={(e) => onUpdateSpec({ camera_mode: e.currentTarget.value as CameraMode })}
          className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
        >
          <option value="follow-marker">Follow marker (dynamic zoom)</option>
          <option value="fit-track">Fit full trip bounds</option>
        </select>
      </label>

      {spec.camera_mode === "follow-marker" ? (
        <div className="space-y-3 rounded-md border border-border/70 bg-canvas/50 p-2.5">
          <label className="block space-y-1">
            <span className="block font-medium text-ink-muted">Follow zoom mode</span>
            <select
              value={spec.follow_zoom_mode}
              onChange={(e) =>
                onUpdateSpec({ follow_zoom_mode: e.currentTarget.value as FollowZoomMode })
              }
              className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
            >
              <option value="adaptive">Adaptive velocity zoom (multi-day smooth)</option>
              <option value="fixed">Fixed bounds zoom</option>
            </select>
          </label>

          <label className="block space-y-1">
            <div className="flex justify-between text-ink-muted">
              <span>Follow zoom offset</span>
              <span className="tabular-telemetry text-ink">
                {spec.follow_zoom_offset >= 0 ? `+${spec.follow_zoom_offset}` : spec.follow_zoom_offset}
              </span>
            </div>
            <input
              type="range"
              min={-3}
              max={3}
              step={0.5}
              value={spec.follow_zoom_offset}
              onChange={(e) =>
                onUpdateSpec({ follow_zoom_offset: Number(e.currentTarget.value) })
              }
              className="w-full accent-sky-accent"
            />
          </label>

          {spec.follow_zoom_mode === "adaptive" ? (
            <label className="block space-y-1">
              <div className="flex justify-between text-ink-muted">
                <span>Target pan speed</span>
                <span className="tabular-telemetry text-ink">
                  {spec.target_screen_px_per_sec} px/s
                </span>
              </div>
              <input
                type="range"
                min={80}
                max={500}
                step={10}
                value={spec.target_screen_px_per_sec}
                onChange={(e) =>
                  onUpdateSpec({ target_screen_px_per_sec: Number(e.currentTarget.value) })
                }
                className="w-full accent-sky-accent"
              />
            </label>
          ) : null}
        </div>
      ) : null}

      {stageCount > 0 && onApplyUniformStageZoom ? (
        <div className="space-y-2 rounded-md border border-border/70 bg-canvas/50 p-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium text-ink-muted">
              <Focus className="h-3.5 w-3.5 text-sky-accent" aria-hidden="true" />
              <span>Stage camera zoom</span>
            </span>
            {typeof suggestedUniformStageZoom === "number" ? (
              <span className="tabular-telemetry text-[11px] text-sky-accent">
                Zoom {suggestedUniformStageZoom.toFixed(1)}
              </span>
            ) : null}
          </div>
          <p className="text-[11px] leading-snug text-ink-muted">
            Apply one adaptive target zoom to every stage, then fine-tune individual stages in the Stages list.
          </p>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="camera-apply-uniform-zoom"
              onClick={onApplyUniformStageZoom}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md border border-sky-accent/50 bg-sky-accent/10 px-2.5 py-1.5 text-[11px] font-medium text-sky-accent hover:bg-sky-accent/20 transition-colors"
            >
              <Focus className="h-3 w-3" aria-hidden="true" />
              <span>Apply uniform zoom to all stages</span>
            </button>
            {onResetStageCameraOverrides ? (
              <button
                type="button"
                data-testid="camera-reset-stage-zoom"
                disabled={Object.keys(spec.stage_camera_overrides).length === 0}
                onClick={onResetStageCameraOverrides}
                title="Reset all stages back to Auto camera zoom and pace"
                className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border bg-elevated px-2 py-1.5 text-[11px] font-medium text-ink-muted hover:text-ink disabled:opacity-40 transition-colors"
              >
                <RotateCcw className="h-3 w-3" aria-hidden="true" />
                <span>Reset all</span>
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="space-y-1.5">
        <span className="block font-medium text-ink-muted">3D Camera Preset</span>
        <div className="grid grid-cols-3 gap-1.5" role="group" aria-label="Camera preset">
          {CAMERA_PRESETS.map((preset) => {
            const active = spec.camera_preset === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  if (preset.id === "flat") {
                    onUpdateSpec({
                      camera_preset: "flat",
                      terrain_3d: false,
                      camera_pitch_deg: 0,
                      camera_bearing_deg: 0,
                    });
                  } else if (preset.id === "dynamic-3d") {
                    onUpdateSpec({
                      camera_preset: "dynamic-3d",
                      terrain_3d: true,
                      camera_pitch_deg: Math.max(spec.camera_pitch_deg, 45),
                    });
                  } else {
                    onUpdateSpec({
                      camera_preset: "drone-orbit",
                      terrain_3d: true,
                      camera_pitch_deg: Math.max(spec.camera_pitch_deg, 50),
                    });
                  }
                }}
                className={`rounded-md border px-2 py-1.5 text-left transition-colors ${
                  active
                    ? "border-sky-accent bg-sky-accent/15 text-ink"
                    : "border-border bg-elevated/60 text-ink-muted hover:text-ink"
                }`}
              >
                <div className="text-[11px] font-semibold leading-tight">{preset.label}</div>
                <div className="mt-0.5 text-[9px] opacity-75 leading-tight">{preset.hint}</div>
              </button>
            );
          })}
        </div>
      </div>

      <label className="flex items-center justify-between cursor-pointer pt-1">
        <span className="text-ink">3D buildings &amp; horizon</span>
        <input
          type="checkbox"
          checked={spec.terrain_3d}
          onChange={(e) =>
            onUpdateSpec({
              terrain_3d: e.currentTarget.checked,
              camera_pitch_deg: e.currentTarget.checked
                ? Math.max(spec.camera_pitch_deg, 38)
                : 0,
            })
          }
          className="accent-sky-accent"
        />
      </label>

      <label className="block space-y-1">
        <div className="flex justify-between text-ink-muted">
          <span>Terrain exaggeration</span>
          <span className="tabular-telemetry text-ink">{spec.terrain_exaggeration.toFixed(1)}×</span>
        </div>
        <input
          type="range"
          aria-label="Terrain exaggeration"
          min={0.5}
          max={3.0}
          step={0.1}
          value={spec.terrain_exaggeration}
          onChange={(e) =>
            onUpdateSpec({ terrain_exaggeration: Number(e.currentTarget.value) })
          }
          className="w-full accent-sky-accent"
        />
      </label>

      <label className="flex items-center justify-between cursor-pointer">
        <span className="text-ink">3D elevation curtain</span>
        <input
          type="checkbox"
          checked={spec.elevation_curtain}
          onChange={(e) =>
            onUpdateSpec({ elevation_curtain: e.currentTarget.checked })
          }
          className="accent-sky-accent"
        />
      </label>

      <div className="space-y-2 border-t border-border pt-3">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-1.5 font-medium text-ink-muted">
            <Sparkles className="h-3.5 w-3.5 text-amber-accent" aria-hidden="true" />
            <span>Director Presets</span>
          </span>
          {spec.camera_keyframes.length > 0 ? (
            <button
              type="button"
              onClick={() => onUpdateSpec({ director_preset: "none", camera_keyframes: [] })}
              className="text-[10px] text-ink-muted hover:text-coral-accent"
            >
              Clear cues
            </button>
          ) : null}
        </div>
        <div className="grid grid-cols-3 gap-1.5" role="group" aria-label="Director presets">
          {DIRECTOR_PRESETS.map((preset) => {
            const active = spec.director_preset === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                aria-pressed={active}
                onClick={() => handleSelectDirectorPreset(preset.id)}
                className={`rounded-md border px-2 py-1.5 text-left transition-colors ${
                  active
                    ? "border-amber-accent bg-amber-accent/15 text-ink"
                    : "border-border bg-elevated/60 text-ink-muted hover:text-ink"
                }`}
              >
                <div className="text-[11px] font-semibold leading-tight">{preset.label}</div>
                <div className="mt-0.5 text-[9px] opacity-75 leading-tight">{preset.hint}</div>
              </button>
            );
          })}
        </div>

        <div className="space-y-1.5 pt-1">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-medium text-ink-muted">
              Camera keyframes ({spec.camera_keyframes.length}/40)
            </span>
            <button
              type="button"
              onClick={handleAddKeyframe}
              disabled={spec.camera_keyframes.length >= 40}
              className="inline-flex items-center gap-1 rounded border border-sky-accent/40 bg-sky-accent/10 px-2 py-0.5 text-[10px] font-semibold text-sky-accent hover:bg-sky-accent/20 disabled:opacity-40"
            >
              <Plus className="h-3 w-3" aria-hidden="true" />
              <span>Add cue</span>
            </button>
          </div>

          {spec.camera_keyframes.length > 0 ? (
            <ul className="space-y-1.5" aria-label="Camera keyframes">
              {spec.camera_keyframes.map((kf, idx) => (
                <li
                  key={`${idx}-${kf.progress}`}
                  className="space-y-1.5 rounded border border-border bg-canvas/70 p-2 text-[11px]"
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <input
                      type="text"
                      aria-label={`Keyframe ${idx + 1} label`}
                      value={kf.label}
                      onChange={(e) =>
                        handleUpdateKeyframe(idx, { label: e.currentTarget.value })
                      }
                      placeholder={`Cue ${idx + 1}`}
                      className="min-w-0 flex-1 rounded border border-border bg-elevated px-1.5 py-0.5 text-[11px] text-ink"
                    />
                    <span className="tabular-telemetry shrink-0 text-[10px] text-amber-accent">
                      {Math.round(kf.progress * 100)}%
                    </span>
                    <button
                      type="button"
                      aria-label={`Remove keyframe ${idx + 1}`}
                      onClick={() => handleRemoveKeyframe(idx)}
                      className="rounded p-0.5 text-ink-muted hover:text-coral-accent"
                    >
                      <Trash2 className="h-3 w-3" aria-hidden="true" />
                    </button>
                  </div>
                  <div className="grid grid-cols-3 gap-1">
                    <select
                      aria-label={`Keyframe ${idx + 1} preset`}
                      value={kf.camera_preset}
                      onChange={(e) =>
                        handleUpdateKeyframe(idx, {
                          camera_preset: e.currentTarget.value as CameraPreset,
                        })
                      }
                      className="rounded border border-border bg-elevated px-1 py-0.5 text-[10px] text-ink"
                    >
                      <option value="flat">Flat</option>
                      <option value="dynamic-3d">Dynamic 3D</option>
                      <option value="drone-orbit">Orbit</option>
                    </select>
                    <input
                      type="number"
                      aria-label={`Keyframe ${idx + 1} pitch`}
                      min={0}
                      max={60}
                      value={Math.round(kf.pitch_deg)}
                      onChange={(e) =>
                        handleUpdateKeyframe(idx, {
                          pitch_deg: Math.min(60, Math.max(0, Number(e.currentTarget.value) || 0)),
                        })
                      }
                      title="Pitch (deg)"
                      className="tabular-telemetry rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] text-ink"
                    />
                    <input
                      type="number"
                      aria-label={`Keyframe ${idx + 1} speed`}
                      min={0.25}
                      max={4}
                      step={0.25}
                      value={kf.speed_multiplier}
                      onChange={(e) =>
                        handleUpdateKeyframe(idx, {
                          speed_multiplier: Math.min(
                            4,
                            Math.max(0.25, Number(e.currentTarget.value) || 1),
                          ),
                        })
                      }
                      title="Speed multiplier"
                      className="tabular-telemetry rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] text-ink"
                    />
                  </div>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      </div>

      <label className="block space-y-1">
        <div className="flex justify-between text-ink-muted">
          <span>Camera pitch</span>
          <span className="tabular-telemetry text-ink">{spec.camera_pitch_deg}°</span>
        </div>
        <input
          type="range"
          min={0}
          max={60}
          step={1}
          value={spec.camera_pitch_deg}
          onChange={(e) => onUpdateSpec({ camera_pitch_deg: Number(e.currentTarget.value) })}
          className="w-full accent-sky-accent"
        />
      </label>

      <label className="block space-y-1">
        <div className="flex justify-between text-ink-muted">
          <span>Camera bearing offset</span>
          <span className="tabular-telemetry text-ink">{spec.camera_bearing_deg}°</span>
        </div>
        <input
          type="range"
          min={-180}
          max={180}
          step={5}
          value={spec.camera_bearing_deg}
          onChange={(e) =>
            onUpdateSpec({ camera_bearing_deg: Number(e.currentTarget.value) })
          }
          className="w-full accent-sky-accent"
        />
      </label>

      <div className="grid grid-cols-2 gap-3 border-t border-border pt-3">
        <label className="block space-y-1">
          <div className="flex justify-between text-ink-muted">
            <span>Intro hold</span>
            <span className="tabular-telemetry text-ink">{spec.intro_hold_seconds}s</span>
          </div>
          <input
            type="range"
            min={0}
            max={3}
            step={0.5}
            value={spec.intro_hold_seconds}
            onChange={(e) =>
              onUpdateSpec({ intro_hold_seconds: Number(e.currentTarget.value) })
            }
            className="w-full accent-sky-accent"
          />
        </label>

        <label className="block space-y-1">
          <div className="flex justify-between text-ink-muted">
            <span>Outro hold</span>
            <span className="tabular-telemetry text-ink">{spec.outro_hold_seconds}s</span>
          </div>
          <input
            type="range"
            min={0}
            max={3}
            step={0.5}
            value={spec.outro_hold_seconds}
            onChange={(e) =>
              onUpdateSpec({ outro_hold_seconds: Number(e.currentTarget.value) })
            }
            className="w-full accent-sky-accent"
          />
        </label>
      </div>
    </div>
  );
}
