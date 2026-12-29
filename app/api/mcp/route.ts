import { handleMcpGet, handleMcpOptions, handleMcpPost } from "@/src/lib/studio-mcp";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

export async function OPTIONS() {
  return handleMcpOptions();
}

export async function GET(request: Request) {
  return handleMcpGet(request);
}

export async function POST(request: Request) {
  return handleMcpPost(request);
}
