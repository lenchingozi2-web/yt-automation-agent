import { NextResponse } from "next/server";
import {
  downloadHeaders,
  resolveR2RenderKeyDownload,
  resolveVideoDownload,
  streamR2RenderObject,
  type DownloadVariant,
} from "@/src/lib/studio-download";
import { errorResponse, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";
export const maxDuration = 60;

export async function GET(request: Request) {
  try {
    const { client, userId } = await studioContext(request);
    const url = new URL(request.url);
    const keyParam = url.searchParams.get("key")?.trim() || "";
    const idParam = url.searchParams.get("id")?.trim() || "";
    const titleParam = url.searchParams.get("title")?.trim() || undefined;
    const rawVariant = url.searchParams.get("variant");
    const variant: DownloadVariant = rawVariant === "master" ? "master" : "review";
    const mode = url.searchParams.get("mode") || "stream";

    if (!idParam && !keyParam) {
      throw new StudioRequestError("Specify a video id or render key to download.", 400);
    }

    const resolved = keyParam
      ? await resolveR2RenderKeyDownload(keyParam, titleParam)
      : await resolveVideoDownload(client, idParam, variant, userId);

    // Mobile browsers (iOS Safari / Android Chrome) call mode=url with Bearer auth first,
    // then navigate to the short-lived presigned attachment URL so the OS saves the MP4
    // natively without holding large video buffers in browser JS memory.
    if (mode === "url") {
      return NextResponse.json(
        {
          ok: true,
          download_url: resolved.downloadUrl,
          filename: resolved.filename,
          variant: resolved.variant,
          source: resolved.source,
          ...(resolved.sizeBytes ? { size_bytes: resolved.sizeBytes } : {}),
        },
        { headers: { "Cache-Control": "private, no-store, max-age=0" } },
      );
    }

    // Direct authenticated stream with strict Content-Disposition: attachment + Content-Type: video/mp4.
    if (resolved.source === "r2" && (keyParam || idParam)) {
      const r2Key = keyParam || `renders/${idParam}.mp4`;
      const streamed = await streamR2RenderObject(r2Key);
      const body = streamed.body instanceof Uint8Array ? Buffer.from(streamed.body) : streamed.body;
      return new NextResponse(body, {
        status: 200,
        headers: downloadHeaders(
          resolved.filename,
          streamed.contentLength ? { "Content-Length": String(streamed.contentLength) } : undefined,
        ),
      });
    }

    const upstream = await fetch(resolved.downloadUrl, { cache: "no-store" });
    if (!upstream.ok || !upstream.body) {
      throw new StudioRequestError("The video file could not be retrieved from storage.", upstream.status === 404 ? 404 : 502);
    }
    const len = upstream.headers.get("content-length");
    return new NextResponse(upstream.body, {
      status: 200,
      headers: downloadHeaders(resolved.filename, len ? { "Content-Length": len } : undefined),
    });
  } catch (error) {
    if (statusFor(error) >= 500) console.error("Studio video download failed", error);
    return NextResponse.json(errorResponse(error, "download"), {
      status: statusFor(error),
      headers: { "Cache-Control": "no-store" },
    });
  }
}
