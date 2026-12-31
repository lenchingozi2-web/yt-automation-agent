import { handleTtsModelsGet, handleTtsOptions } from "@/src/lib/studio-tts";

export const dynamic = "force-dynamic";

export async function OPTIONS() {
  return handleTtsOptions();
}

export async function GET() {
  return handleTtsModelsGet();
}
