import { createHash } from "node:crypto";

/** Prefer a caller-provided retry key; otherwise fingerprint the immutable operation input. */
export function modalRequestId(scope: string, userId: string, suppliedId: unknown, payload: unknown): string {
  const provided = typeof suppliedId === "string" ? suppliedId.trim() : "";
  const key = provided && provided.length <= 160
    ? provided
    : createHash("sha256").update(JSON.stringify([userId, payload])).digest("hex");
  const month = new Date().toISOString().slice(0, 7);
  return `${scope}:${month}:${key}`.slice(0, 200);
}
