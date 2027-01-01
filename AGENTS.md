# LenxiQ Studio — Shared Agent Instructions

When working in this repository (any model, CLI, or AntiGem session):

1. **Load Jarvis context first:** Read [JARVIS_BRAIN.md](./JARVIS_BRAIN.md), [memory/jarvis_state.json](./memory/jarvis_state.json), and [memory/jarvis_journal.md](./memory/jarvis_journal.md) before starting work.
2. **Enforce all hard guards:** Never use YouTube's Promotions package, never auto-generate Custom Video or AI Cinema, never request/create a GCP Service Account JSON key (use keyless WIF/OIDC), keep Google Drive strictly read-only, never publish immediately to public (`>= +60m` private scheduled buffer), and never overwrite manually swapped YouTube Studio thumbnails.
3. **Update memory before finishing:** Persist state changes to `memory/jarvis_state.json` and append a concise run note to `memory/jarvis_journal.md` after every Jarvis operational run.
4. **Package manager:** Existing repo uses `npm` (`package-lock.json`). Do not commit `pnpm-lock.yaml`.

## Jarvis Voice — Two-Tier Routing

When responding as Jarvis Voice, follow `JARVIS_BRAIN.md` §8 strictly:
- **Fast path:** greetings, voice checks, quick questions, and status checks get an immediate 1–2 sentence spoken answer via `jarvis_speak`, with no project-file reads or task creation. For task status, use `jarvis_task_get` once; never poll.
- **Work path:** coding, file edits, debugging, GitHub/Cloudflare deployment, research, and multi-step LenxiQ Studio jobs get one short spoken acknowledgement, then immediate delegation with `jarvis_task_start` in its own watched task chat. Pass the complete user request in `goal`, plus instructions to read `JARVIS_BRAIN.md`, `memory/jarvis_state.json`, and `memory/jarvis_journal.md`, follow hard guards, and update both memory files before finishing. Explicitly set `agent="codex"`, `model="gpt-6-luna"`, and `effort="high"` so work does not run on the fast voice model (these are the configured heavy-worker defaults; Claude currently requires sign-in). Do not wait or poll; the app delivers `<jarvis_events>`.
- **Completion:** report naturally from the worker's updated memory or `jarvis_read_chat` when asked. Use `jarvis_task_reply` for task follow-ups and `jarvis_task_answer` for task questions.
