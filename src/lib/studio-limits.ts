/** Single-production limits shared by the Studio composer, parser, and API. */
// Shared by API admission, storage reporting and dashboard display. Keep in
// sync with studio_master.py; 900 MiB is below even a decimal 1 GB quota.
export const STUDIO_STORAGE_BUDGET_BYTES = 900 * 1024 * 1024;
export const MIN_VIDEO_SECONDS = 60;
export const MIN_AI_CINEMA_SECONDS = 15;
export const MAX_VIDEO_SECONDS = 30 * 60;
export const MAX_AI_CINEMA_SECONDS = 10 * 60;
export const MAX_VIDEO_SCENES = 160;
export const MAX_VIDEO_MINUTES = MAX_VIDEO_SECONDS / 60;
export const VIDEO_DURATION_OPTIONS = [60, 180, 300, 600, 720, 1200, 1800] as const;

export function validVideoDuration(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= MIN_VIDEO_SECONDS && value <= MAX_VIDEO_SECONDS;
}

export function validAiCinemaDuration(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= MIN_AI_CINEMA_SECONDS && value <= MAX_AI_CINEMA_SECONDS;
}
