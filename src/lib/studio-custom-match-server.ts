import type { SupabaseClient } from "@supabase/supabase-js";
import type { Draft, Scene } from "./studio.ts";
import { listCustomClipCatalog } from "./studio-r2.ts";
import { modelJson } from "./studio-research.ts";
import {
  matchCustomVideoScenesWithLlm,
  normalizeCustomFillMode,
  toLegacyFootageFillMode,
  type CustomFillMode,
  type MatchableR2Asset,
} from "./studio-custom-match.ts";

export async function matchCustomVideoDraftServer(
  db: SupabaseClient,
  draft: Draft,
  modeOverride?: CustomFillMode,
): Promise<{ draft: Draft; catalogCount: number }> {
  const mode = normalizeCustomFillMode(modeOverride ?? draft.custom_fill_mode, draft.footage_fill_mode || draft.template?.footage_fill_mode);
  let catalog: MatchableR2Asset[] = [];
  try {
    catalog = await listCustomClipCatalog(db);
  } catch {
    catalog = [];
  }
  const matchedScenes = await matchCustomVideoScenesWithLlm(draft.scenes, catalog, mode, modelJson);
  return {
    catalogCount: catalog.length,
    draft: {
      ...draft,
      custom_fill_mode: mode,
      footage_fill_mode: toLegacyFootageFillMode(mode),
      scenes: matchedScenes,
    },
  };
}

export async function matchCustomVideoScenesServer(
  db: SupabaseClient,
  scenes: Scene[],
  mode: CustomFillMode,
): Promise<{ scenes: Scene[]; catalogCount: number }> {
  let catalog: MatchableR2Asset[] = [];
  try {
    catalog = await listCustomClipCatalog(db);
  } catch {
    catalog = [];
  }
  const matchedScenes = await matchCustomVideoScenesWithLlm(scenes, catalog, mode, modelJson);
  return { scenes: matchedScenes, catalogCount: catalog.length };
}
