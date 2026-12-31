import { handleTtsInfoGet, handleTtsOptions, handleTtsSpeechPost } from "@/src/lib/studio-tts";

export const dynamic = "force-dynamic";
export const maxDuration = 30;

export async function OPTIONS() {
  return handleTtsOptions();
}

export async function GET() {
  return handleTtsInfoGet();
}

export async function POST(request: Request) {
  return handleTtsSpeechPost(request);
}
