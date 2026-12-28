type RuntimeEnvMap = Record<string, string | undefined>;

/** Read Cloudflare Worker runtime bindings first, falling back to process.env. */
export function runtimeEnv(name: string): string {
  const runtime = (globalThis as typeof globalThis & { __LENSIQ_CLOUDFLARE_ENV__?: RuntimeEnvMap }).__LENSIQ_CLOUDFLARE_ENV__;
  const value = runtime?.[name];
  if (typeof value === "string" && value.length > 0) return value;
  const fallback = typeof process !== "undefined" ? process.env?.[name] : undefined;
  return typeof fallback === "string" ? fallback : "";
}

/** Strip HTML, URL query credentials, and Bearer tokens, bounding error text. */
export function sanitizeUpstreamError(raw: string, maxChars = 240): string {
  const cleaned = String(raw || "")
    .replace(/<[^>]+>/g, " ")
    .replace(/(https?:\/\/[^\s"'<>?]+)\?[^\s"'<>]+/g, "$1?<redacted>")
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer <redacted>")
    .replace(/\s+/g, " ")
    .trim();
  return cleaned.slice(0, maxChars);
}

/** Read a bounded, safe error summary from an upstream HTTP error response. */
export async function readUpstreamErrorDetail(response: Response, maxChars = 240): Promise<string> {
  const text = await response.text().catch(() => "");
  const trimmed = text.trim();
  if (trimmed) {
    try {
      const parsed = JSON.parse(trimmed) as Record<string, unknown> | null;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const stage = typeof parsed.stage === "string" ? parsed.stage.trim() : "";
        let detail = parsed.error ?? parsed.detail ?? parsed.message;
        let nestedStage = "";
        if (detail && typeof detail === "object" && !Array.isArray(detail)) {
          const obj = detail as Record<string, unknown>;
          nestedStage = typeof obj.stage === "string" ? obj.stage.trim() : "";
          detail = obj.error ?? obj.detail ?? obj.message;
        }
        if (typeof detail === "string" && detail.trim()) {
          const prefix = (stage || nestedStage) ? `[${stage || nestedStage}] ` : "";
          return sanitizeUpstreamError(prefix + detail, maxChars);
        }
      }
    } catch {
      // Fall through to plain-text sanitization below.
    }
    const safe = sanitizeUpstreamError(trimmed, maxChars);
    if (safe) return safe;
  }
  return sanitizeUpstreamError(response.statusText || "", maxChars);
}
