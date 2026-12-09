import { R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES, R2_MAX_SINGLE_ASSET_BYTES, type CustomAssetKind } from "./studio-limits";
import { customAssetsBucket } from "./cloudflare-runtime";

export type R2Asset = {
  key: string;
  name: string;
  kind: CustomAssetKind;
  size: number;
  lastModified: string;
  tags: string[];
};

export type R2Usage = {
  usedBytes: number;
  limitBytes: number;
  remainingBytes: number;
  percent: number;
  count: number;
};

type R2Config = {
  accountId: string;
  accessKeyId: string;
  secretAccessKey: string;
  bucket: string;
};

const PREFIX_BY_KIND: Record<CustomAssetKind, string> = {
  image: "images/",
  video: "clips/",
  sfx: "sfx/",
};

const EXT_BY_KIND: Record<CustomAssetKind, Set<string>> = {
  image: new Set(["png", "jpg", "jpeg", "webp"]),
  video: new Set(["mp4", "mov", "webm"]),
  sfx: new Set(["mp3", "wav", "ogg", "m4a"]),
};

export function r2Configured(): boolean {
  return Boolean(
    customAssetsBucket() ||
    process.env.R2_ACCOUNT_ID?.trim() &&
    process.env.R2_ACCESS_KEY_ID?.trim() &&
    process.env.R2_SECRET_ACCESS_KEY?.trim()
  );
}

function getR2Config(): R2Config {
  const accountId = process.env.R2_ACCOUNT_ID?.trim() || "";
  const accessKeyId = process.env.R2_ACCESS_KEY_ID?.trim() || "";
  const secretAccessKey = process.env.R2_SECRET_ACCESS_KEY?.trim() || "";
  const bucket = process.env.R2_BUCKET?.trim() || "lenxiq-custom-assets";
  if (!accountId || !accessKeyId || !secretAccessKey) {
    throw new Error("Cloudflare R2 S3 credentials (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY) are not configured.");
  }
  return { accountId, accessKeyId, secretAccessKey, bucket };
}

function toHex(bytes: ArrayBuffer | Uint8Array): string {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  return Array.from(view, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function sha256Hex(data: string | Uint8Array): Promise<string> {
  const encoded = typeof data === "string" ? new TextEncoder().encode(data) : data;
  const buf = encoded.buffer.slice(encoded.byteOffset, encoded.byteOffset + encoded.byteLength) as ArrayBuffer;
  return toHex(await crypto.subtle.digest("SHA-256", buf));
}

async function hmacSha256(key: ArrayBuffer | Uint8Array, message: string): Promise<ArrayBuffer> {
  const rawKey = key instanceof Uint8Array
    ? (key.buffer.slice(key.byteOffset, key.byteOffset + key.byteLength) as ArrayBuffer)
    : key;
  const cryptoKey = await crypto.subtle.importKey("raw", rawKey, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return crypto.subtle.sign("HMAC", cryptoKey, new TextEncoder().encode(message));
}

async function signingKey(secretAccessKey: string, dateStamp: string): Promise<ArrayBuffer> {
  const kDate = await hmacSha256(new TextEncoder().encode("AWS4" + secretAccessKey), dateStamp);
  const kRegion = await hmacSha256(kDate, "auto");
  const kService = await hmacSha256(kRegion, "s3");
  return hmacSha256(kService, "aws4_request");
}

function encodeRfc3986(value: string): string {
  return encodeURIComponent(value).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());
}

function canonicalQuery(params: Record<string, string>): string {
  return Object.keys(params)
    .sort()
    .map((k) => `${encodeRfc3986(k)}=${encodeRfc3986(params[k])}`)
    .join("&");
}

function formatAmzDate(date: Date): { amzDate: string; dateStamp: string } {
  const iso = date.toISOString().replace(/[:-]|\.\d{3}/g, "");
  return { amzDate: iso, dateStamp: iso.slice(0, 8) };
}

async function signedR2Request(
  method: "GET" | "PUT" | "DELETE" | "HEAD",
  key: string,
  query: Record<string, string> = {},
  body?: Uint8Array,
  extraHeaders: Record<string, string> = {}
): Promise<Response> {
  const cfg = getR2Config();
  const host = `${cfg.accountId}.r2.cloudflarestorage.com`;
  const path = "/" + cfg.bucket + (key ? "/" + key.split("/").map(encodeRfc3986).join("/") : "");
  const { amzDate, dateStamp } = formatAmzDate(new Date());
  const payloadHash = await sha256Hex(body ?? "");

  const headers: Record<string, string> = {
    host,
    "x-amz-content-sha256": payloadHash,
    "x-amz-date": amzDate,
  };
  for (const [k, v] of Object.entries(extraHeaders)) {
    headers[k.toLowerCase()] = v.trim();
  }

  const sortedHeaderKeys = Object.keys(headers).sort();
  const canonicalHeaders = sortedHeaderKeys.map((k) => `${k}:${headers[k]}\n`).join("");
  const signedHeaders = sortedHeaderKeys.join(";");
  const queryString = canonicalQuery(query);
  const canonicalRequest = [method, path, queryString, canonicalHeaders, signedHeaders, payloadHash].join("\n");

  const scope = `${dateStamp}/auto/s3/aws4_request`;
  const stringToSign = ["AWS4-HMAC-SHA256", amzDate, scope, await sha256Hex(canonicalRequest)].join("\n");
  const signature = toHex(await hmacSha256(await signingKey(cfg.secretAccessKey, dateStamp), stringToSign));

  const authorization = `AWS4-HMAC-SHA256 Credential=${cfg.accessKeyId}/${scope}, SignedHeaders=${signedHeaders}, Signature=${signature}`;
  const url = `https://${host}${path}${queryString ? "?" + queryString : ""}`;
  const reqBody = body ? (body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer) : undefined;
  return fetch(url, {
    method,
    headers: { ...headers, authorization },
    body: reqBody,
  });
}

export async function createPresignedR2Url(
  method: "GET" | "PUT",
  key: string,
  expiresSeconds = 900,
  contentType?: string
): Promise<string> {
  const cfg = getR2Config();
  const host = `${cfg.accountId}.r2.cloudflarestorage.com`;
  const path = "/" + cfg.bucket + "/" + key.split("/").map(encodeRfc3986).join("/");
  const { amzDate, dateStamp } = formatAmzDate(new Date());
  const scope = `${dateStamp}/auto/s3/aws4_request`;

  const signedHeaderMap: Record<string, string> = { host };
  if (contentType && method === "PUT") signedHeaderMap["content-type"] = contentType;
  const sortedHeaders = Object.keys(signedHeaderMap).sort();
  const canonicalHeaders = sortedHeaders.map((k) => `${k}:${signedHeaderMap[k]}\n`).join("");
  const signedHeaders = sortedHeaders.join(";");

  const query: Record<string, string> = {
    "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
    "X-Amz-Credential": `${cfg.accessKeyId}/${scope}`,
    "X-Amz-Date": amzDate,
    "X-Amz-Expires": String(Math.max(60, Math.min(3600, expiresSeconds))),
    "X-Amz-SignedHeaders": signedHeaders,
  };
  const queryString = canonicalQuery(query);
  const canonicalRequest = [method, path, queryString, canonicalHeaders, signedHeaders, "UNSIGNED-PAYLOAD"].join("\n");
  const stringToSign = ["AWS4-HMAC-SHA256", amzDate, scope, await sha256Hex(canonicalRequest)].join("\n");
  const signature = toHex(await hmacSha256(await signingKey(cfg.secretAccessKey, dateStamp), stringToSign));
  return `https://${host}${path}?${queryString}&X-Amz-Signature=${signature}`;
}

function decodeXmlEntities(text: string): string {
  return text
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'");
}

function kindFromKey(key: string): CustomAssetKind {
  if (key.startsWith("clips/")) return "video";
  if (key.startsWith("sfx/")) return "sfx";
  return "image";
}

function tagsFromKey(key: string): string[] {
  const base = key.split("/").pop() || key;
  const stem = base.replace(/\.[^.]+$/, "").replace(/^[a-f0-9]{8}-/i, "");
  return stem.split(/[-_\s]+/).map((t) => t.trim().toLowerCase()).filter((t) => t.length >= 2);
}

export async function listR2Assets(): Promise<{ assets: R2Asset[]; usage: R2Usage }> {
  if (customAssetsBucket()) return listNativeR2Assets();
  const assets: R2Asset[] = [];
  let usedBytes = 0;
  let continuationToken: string | undefined;

  for (let page = 0; page < 50; page++) {
    const query: Record<string, string> = { "list-type": "2", "max-keys": "1000" };
    if (continuationToken) query["continuation-token"] = continuationToken;
    const res = await signedR2Request("GET", "", query);
    if (!res.ok) {
      throw new Error(`Could not list R2 assets (${res.status}).`);
    }
    const xml = await res.text();
    const contents = xml.matchAll(/<Contents>([\s\S]*?)<\/Contents>/g);
    for (const match of contents) {
      const block = match[1];
      const key = decodeXmlEntities(/<Key>([\s\S]*?)<\/Key>/.exec(block)?.[1] || "");
      const size = Number(/<Size>(\d+)<\/Size>/.exec(block)?.[1] || 0);
      const lastModified = /<LastModified>([\s\S]*?)<\/LastModified>/.exec(block)?.[1] || "";
      if (!key) continue;
      usedBytes += size;
      if (key.startsWith("images/") || key.startsWith("clips/") || key.startsWith("sfx/")) {
        const name = key.split("/").pop() || key;
        assets.push({
          key,
          name: name.replace(/^[a-f0-9]{8}-/i, ""),
          kind: kindFromKey(key),
          size,
          lastModified,
          tags: tagsFromKey(key),
        });
      }
    }
    const truncated = /<IsTruncated>(true|false)<\/IsTruncated>/.exec(xml)?.[1] === "true";
    const nextToken = /<NextContinuationToken>([\s\S]*?)<\/NextContinuationToken>/.exec(xml)?.[1];
    if (!truncated || !nextToken) break;
    continuationToken = decodeXmlEntities(nextToken);
  }

  assets.sort((a, b) => b.lastModified.localeCompare(a.lastModified));
  return {
    assets,
    usage: {
      usedBytes,
      limitBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
      remainingBytes: Math.max(0, R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES - usedBytes),
      percent: Math.min(100, Math.round((usedBytes / R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES) * 1000) / 10),
      count: assets.length,
    },
  };
}

async function listNativeR2Assets(): Promise<{ assets: R2Asset[]; usage: R2Usage }> {
  const bucket = customAssetsBucket();
  if (!bucket) throw new Error("Cloudflare R2 binding is unavailable.");
  const assets: R2Asset[] = [];
  let usedBytes = 0;
  let cursor: string | undefined;
  for (let page = 0; page < 50; page++) {
    const result = await bucket.list(cursor ? { limit: 1000, cursor } : { limit: 1000 });
    for (const object of result.objects) {
      usedBytes += object.size;
      const key = object.key;
      if (!key.startsWith("images/") && !key.startsWith("clips/") && !key.startsWith("sfx/")) continue;
      const name = key.split("/").pop() || key;
      const uploaded = object.uploaded instanceof Date ? object.uploaded.toISOString() : String(object.uploaded || "");
      assets.push({ key, name: name.replace(/^[a-f0-9]{8}-/i, ""), kind: kindFromKey(key), size: object.size, lastModified: uploaded, tags: tagsFromKey(key) });
    }
    if (!result.truncated || !result.cursor) break;
    cursor = result.cursor;
  }
  assets.sort((a, b) => b.lastModified.localeCompare(a.lastModified));
  return {
    assets,
    usage: {
      usedBytes,
      limitBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
      remainingBytes: Math.max(0, R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES - usedBytes),
      percent: Math.min(100, Math.round((usedBytes / R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES) * 1000) / 10),
      count: assets.length,
    },
  };
}

export async function assertR2Capacity(incomingBytes: number): Promise<R2Usage> {
  if (!Number.isFinite(incomingBytes) || incomingBytes <= 0) {
    throw new Error("File size must be greater than zero.");
  }
  if (incomingBytes > R2_MAX_SINGLE_ASSET_BYTES) {
    throw new Error(`Single file exceeds the ${(R2_MAX_SINGLE_ASSET_BYTES / (1024 * 1024)).toFixed(0)} MiB limit.`);
  }
  const { usage } = await listR2Assets();
  if (usage.usedBytes + incomingBytes > R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES) {
    const usedGb = (usage.usedBytes / 1_000_000_000).toFixed(2);
    const limitGb = (R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES / 1_000_000_000).toFixed(1);
    throw new Error(
      `R2 free-tier safety limit reached (${usedGb} GB / ${limitGb} GB hard cap). Delete unused custom assets before uploading more.`
    );
  }
  return usage;
}

export function buildAssetKey(kind: CustomAssetKind, filename: string, tags: string[] = []): string {
  const ext = (filename.split(".").pop() || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  if (!EXT_BY_KIND[kind].has(ext)) {
    throw new Error(`Unsupported ${kind} file extension ".${ext}". Allowed: ${[...EXT_BY_KIND[kind]].join(", ")}.`);
  }
  const cleanTags = tags
    .map((t) => t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""))
    .filter(Boolean)
    .slice(0, 6);
  const baseName = filename.replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48) || "asset";
  const shortId = crypto.randomUUID().slice(0, 8);
  const tagPrefix = cleanTags.length ? cleanTags.join("-") + "-" : "";
  return `${PREFIX_BY_KIND[kind]}${shortId}-${tagPrefix}${baseName}.${ext}`;
}

export async function uploadR2AssetDirect(key: string, bytes: Uint8Array, contentType: string): Promise<void> {
  await assertR2Capacity(bytes.byteLength);
  const bucket = customAssetsBucket();
  if (bucket) {
    await bucket.put(key, bytes, { httpMetadata: { contentType: contentType || "application/octet-stream" } });
    return;
  }
  const res = await signedR2Request("PUT", key, {}, bytes, { "content-type": contentType || "application/octet-stream" });
  if (!res.ok) {
    throw new Error(`Failed to upload asset to R2 (${res.status}).`);
  }
}

export async function deleteR2Asset(key: string): Promise<void> {
  if (!key.startsWith("images/") && !key.startsWith("clips/") && !key.startsWith("sfx/")) {
    throw new Error("Invalid custom asset key.");
  }
  const bucket = customAssetsBucket();
  if (bucket) {
    await bucket.delete(key);
    return;
  }
  const res = await signedR2Request("DELETE", key);
  if (!res.ok && res.status !== 204) {
    throw new Error(`Could not delete R2 asset (${res.status}).`);
  }
}
