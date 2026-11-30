import { readFileSync } from "node:fs";
import { prepareBriefingPacket, researchedDraft } from "./studio-research.ts";

async function main() {
  const { operation, brief, seconds, ratio, recent, briefing } = JSON.parse(readFileSync(0, "utf-8"));
  process.stdout.write(JSON.stringify(operation === "prepare-briefing" ? await prepareBriefingPacket(briefing) : await researchedDraft(brief, seconds, ratio, recent, briefing)));
}

void main().catch((error: Error) => {
  process.stderr.write(error.message + "\n");
  process.exitCode = 1;
});
