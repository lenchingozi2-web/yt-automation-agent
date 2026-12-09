/** Single-production limits shared by the Studio composer, parser, and API. */
// Shared by API admission, storage reporting and dashboard display. Keep in
// sync with studio_master.py; 900 MiB is below even a decimal 1 GB quota.
export const STUDIO_STORAGE_BUDGET_BYTES = 900 * 1024 * 1024;
// Hard cap for Cloudflare R2 custom assets: 9.0 GB decimal (~8.38 GiB), leaving
// ~1 GB safety buffer below Cloudflare R2's 10 GB/month free tier so charges never trigger.
export const R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES = 9_000_000_000;
export const R2_MAX_SINGLE_ASSET_BYTES = 150 * 1024 * 1024;
export type CustomAssetKind = "image" | "video" | "sfx";
export const MIN_VIDEO_SECONDS = 60;
export const MAX_VIDEO_SECONDS = 30 * 60;
export const MAX_VIDEO_SCENES = 160;
export const MAX_VIDEO_MINUTES = MAX_VIDEO_SECONDS / 60;
export const VIDEO_DURATION_OPTIONS = [60, 180, 300, 600, 720, 1200, 1800] as const;

export function validVideoDuration(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= MIN_VIDEO_SECONDS && value <= MAX_VIDEO_SECONDS;
}
