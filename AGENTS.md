# LenxiQ Studio — Shared Agent Instructions

When working in this repository (any model, CLI, or AntiGem session):

1. **Load Jarvis context first:** Read [JARVIS_BRAIN.md](./JARVIS_BRAIN.md), [memory/jarvis_state.json](./memory/jarvis_state.json), and [memory/jarvis_journal.md](./memory/jarvis_journal.md) before starting work.
2. **Enforce all hard guards:** Never use YouTube's Promotions package, never auto-generate Custom Video or AI Cinema, never request/create a GCP Service Account JSON key (use keyless WIF/OIDC), keep Google Drive strictly read-only, never publish immediately to public (`>= +60m` private scheduled buffer), and never overwrite manually swapped YouTube Studio thumbnails.
3. **Update memory before finishing:** Persist state changes to `memory/jarvis_state.json` and append a concise run note to `memory/jarvis_journal.md` after every Jarvis operational run.
4. **Package manager:** Existing repo uses `npm` (`package-lock.json`). Do not commit `pnpm-lock.yaml`.
