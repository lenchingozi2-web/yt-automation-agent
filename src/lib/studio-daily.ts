import { readFileSync } from "node:fs";
import { prepareBriefingPacket, researchedDraft } from "./studio-research.ts";

async function main() {
  const { operation, brief, seconds, ratio, recent, briefing, podcast_mode, softEvidenceCheck } = JSON.parse(readFileSync(0, "utf-8"));
  const soft = podcast_mode === true || softEvidenceCheck === true;
  process.stdout.write(JSON.stringify(operation === "prepare-briefing" ? await prepareBriefingPacket(briefing) : await researchedDraft(brief, seconds, ratio, recent, briefing, false, soft ? { softEvidenceCheck: true, onWarning: (message: string) => process.stderr.write(message + "\n") } : undefined)));
}

void main().catch((error: Error) => {
  process.stderr.write(error.message + "\n");
  process.exitCode = 1;
});
