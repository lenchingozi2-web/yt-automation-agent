import { runtimeEnv } from "./studio-env.ts";

/**
 * Edge-safe Web Push sender for Jarvis alerts (Cloudflare Workers / Web Crypto only).
 * VAPID JWT (ES256) + RFC 8291 (aes128gcm) payload encryption; no Node-only modules.
 * Fails gracefully (no throw) when VAPID env vars are not configured yet.
 */

export type PushSubscriptionRow = { endpoint: string; p256dh: string; auth: string };
export type JarvisPushPayload = { title: string; body: string; alert_id?: string; url?: string };

type ByteArray = Uint8Array<ArrayBuffer>;

function b64urlToBytes(value: string): ByteArray {
  const b64 = value.replace(/-/g, "+").replace(/_/g, "/");
  const padded = b64.padEnd(Math.ceil(b64.length / 4) * 4, "=");
  const binary = atob(padded);
  return Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
}

function bytesToB64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function concatBytes(...parts: Uint8Array[]): ByteArray {
  const out = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
  let offset = 0;
  for (const part of parts) { out.set(part, offset); offset += part.length; }
  return out;
}

const enc = new TextEncoder();

async function hkdfExtract(salt: ByteArray, ikm: ByteArray): Promise<ByteArray> {
  const key = await crypto.subtle.importKey("raw", salt, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, ikm));
}

async function hkdfExpand(prk: ByteArray, info: ByteArray, length: number): Promise<ByteArray> {
  const key = await crypto.subtle.importKey("raw", prk, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const blocks: ByteArray[] = [];
  let previous: ByteArray = new Uint8Array(0);
  let produced = 0;
  for (let counter = 1; produced < length; counter += 1) {
    const input = concatBytes(previous, info, Uint8Array.of(counter));
    previous = new Uint8Array(await crypto.subtle.sign("HMAC", key, input));
    blocks.push(previous);
    produced += previous.length;
  }
  return concatBytes(...blocks).slice(0, length);
}

// P-256 arithmetic (BigInt) to derive the public point from a raw private scalar:
// WebCrypto cannot import a raw EC private key, so x/y must be computed before the JWK import.
const BI = BigInt;
const P256_P = (BI(1) << BI(256)) - (BI(1) << BI(224)) + (BI(1) << BI(192)) + (BI(1) << BI(96)) - BI(1);
const P256_A = P256_P - BI(3);
const P256_GX = BI("0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296");
const P256_GY = BI("0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5");
const P256_N = BI("0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551");

function modP(value: bigint): bigint {
  const result = value % P256_P;
  return result >= BI(0) ? result : result + P256_P;
}

function invP(value: bigint): bigint {
  let base = modP(value);
  let exponent = P256_P - BI(2);
  let result = BI(1);
  while (exponent > BI(0)) {
    if (exponent & BI(1)) result = (result * base) % P256_P;
    base = (base * base) % P256_P;
    exponent >>= BI(1);
  }
  return result;
}

function p256PublicPoint(scalar: bigint): { x: bigint; y: bigint } {
  let rx = BI(0);
  let ry = BI(0);
  let qx = P256_GX;
  let qy = P256_GY;
  let k = scalar;
  while (k > BI(0)) {
    if (k & BI(1)) {
      if (rx === BI(0)) { rx = qx; ry = qy; }
      else if (qx === rx && modP(qy + ry) === BI(0)) { rx = BI(0); ry = BI(0); /* P + (-P) = infinity */ }
      else {
        const slope = modP((qy - ry) * invP(qx - rx));
        const nx = modP(slope * slope - rx - qx);
        const ny = modP(slope * (rx - nx) - ry);
        rx = nx;
        ry = ny;
      }
    }
    const slope = modP((BI(3) * qx * qx + P256_A) * invP(BI(2) * qy));
    const nx = modP(slope * slope - BI(2) * qx);
    qy = modP(slope * (qx - nx) - qy);
    qx = nx;
    k >>= BI(1);
  }
  if (rx === BI(0)) throw new Error("VAPID_PRIVATE_KEY is not a valid P-256 scalar.");
  return { x: rx, y: ry };
}

function bigintTo32Bytes(value: bigint): ByteArray {
  const out = new Uint8Array(32);
  let remaining = value;
  for (let i = 31; i >= 0; i -= 1) {
    out[i] = Number(remaining & BI(0xff));
    remaining >>= BI(8);
  }
  return out;
}

function bytesToBigint(bytes: Uint8Array): bigint {
  let value = BI(0);
  for (const byte of bytes) value = (value << BI(8)) | BigInt(byte);
  return value;
}

let cachedSigningKey: { source: string; key: CryptoKey } | null = null;

async function importVapidSigningKey(privateKeyValue: string): Promise<CryptoKey> {
  const source = privateKeyValue.trim();
  if (cachedSigningKey?.source === source) return cachedSigningKey.key;
  let jwk: JsonWebKey;
  if (source.startsWith("{")) {
    const parsed = JSON.parse(source) as JsonWebKey;
    if (typeof parsed.x !== "string" || typeof parsed.y !== "string" || typeof parsed.d !== "string") {
      throw new Error("VAPID_PRIVATE_KEY JWK must include x, y, and d.");
    }
    jwk = { kty: "EC", crv: "P-256", x: parsed.x, y: parsed.y, d: parsed.d, key_ops: ["sign"], ext: true };
  } else {
    const rawPrivate = b64urlToBytes(source);
    if (rawPrivate.length !== 32) throw new Error("VAPID_PRIVATE_KEY must be a 32-byte P-256 scalar (base64url) or a JWK.");
    const scalar = bytesToBigint(rawPrivate);
    if (scalar <= BI(0) || scalar >= P256_N) throw new Error("VAPID_PRIVATE_KEY is out of range for P-256.");
    const { x, y } = p256PublicPoint(scalar);
    jwk = { kty: "EC", crv: "P-256", x: bytesToB64url(bigintTo32Bytes(x)), y: bytesToB64url(bigintTo32Bytes(y)), d: bytesToB64url(rawPrivate), key_ops: ["sign"], ext: true };
  }
  const key = await crypto.subtle.importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, true, ["sign"]);
  cachedSigningKey = { source, key };
  return key;
}

async function vapidAuthorization(endpoint: string, publicKey: string, privateKey: string, subject: string): Promise<string> {
  const key = await importVapidSigningKey(privateKey);
  const header = bytesToB64url(enc.encode(JSON.stringify({ typ: "JWT", alg: "ES256" })));
  const payload = bytesToB64url(enc.encode(JSON.stringify({
    aud: new URL(endpoint).origin,
    exp: Math.floor(Date.now() / 1000) + 12 * 60 * 60,
    sub: subject,
  })));
  const signingInput = `${header}.${payload}`;
  const signature = new Uint8Array(await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" }, key, enc.encode(signingInput),
  ));
  return `vapid t=${signingInput}.${bytesToB64url(signature)}, k=${publicKey.trim()}`;
}

/** RFC 8291 one-shot encryption: salt || record-size || sender-public || AES-128-GCM(record || 0x02). */
async function encryptPushPayload(payloadJson: string, p256dhB64url: string, authB64url: string): Promise<ByteArray> {
  const receiverPublic = b64urlToBytes(p256dhB64url);
  const authSecret = b64urlToBytes(authB64url);
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const receiverKey = await crypto.subtle.importKey(
    "raw", receiverPublic, { name: "ECDH", namedCurve: "P-256" }, false, [],
  );
  const senderPair = await crypto.subtle.generateKey(
    { name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"],
  );
  const senderPublic = new Uint8Array(await crypto.subtle.exportKey("raw", senderPair.publicKey));
  const sharedSecret = new Uint8Array(await crypto.subtle.deriveBits(
    { name: "ECDH", public: receiverKey }, senderPair.privateKey, 256,
  ));
  const prkKey = await hkdfExtract(authSecret, sharedSecret);
  const keyInfo = concatBytes(enc.encode("WebPushInfo"), Uint8Array.of(0), receiverPublic, senderPublic);
  const ikm = await hkdfExpand(prkKey, keyInfo, 32);
  const prk = await hkdfExtract(salt, ikm);
  const cek = await hkdfExpand(prk, concatBytes(enc.encode("Content-Encoding: aes128gcm"), Uint8Array.of(0)), 16);
  const nonce = await hkdfExpand(prk, concatBytes(enc.encode("Content-Encoding: nonce"), Uint8Array.of(0)), 12);
  const cekKey = await crypto.subtle.importKey("raw", cek, { name: "AES-GCM" }, false, ["encrypt"]);
  const record = concatBytes(enc.encode(payloadJson), Uint8Array.of(2));
  const ciphertext = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce }, cekKey, record));
  const recordSize = new Uint8Array(4);
  new DataView(recordSize.buffer).setUint32(0, 4096, false);
  return concatBytes(salt, recordSize, Uint8Array.of(senderPublic.length), senderPublic, ciphertext);
}

export function jarvisPushConfig(): { publicKey: string; privateKey: string; subject: string } {
  return {
    publicKey: runtimeEnv("VAPID_PUBLIC_KEY").trim(),
    privateKey: runtimeEnv("VAPID_PRIVATE_KEY").trim(),
    subject: runtimeEnv("VAPID_SUBJECT").trim() || "mailto:jarvis@lenxiq.workers.dev",
  };
}

export function jarvisPushConfigured(): boolean {
  const { publicKey, privateKey } = jarvisPushConfig();
  return Boolean(publicKey && privateKey);
}

/** Send one payload to one subscription. Never throws. */
export async function sendJarvisPush(
  subscription: PushSubscriptionRow,
  payload: JarvisPushPayload,
): Promise<{ ok: boolean; status: number; gone: boolean }> {
  const { publicKey, privateKey, subject } = jarvisPushConfig();
  if (!publicKey || !privateKey) {
    console.log(JSON.stringify({ event: "jarvis-push-skipped", reason: "VAPID keys not configured" }));
    return { ok: false, status: 0, gone: false };
  }
  try {
    const body = await encryptPushPayload(JSON.stringify(payload), subscription.p256dh, subscription.auth);
    const response = await fetch(subscription.endpoint, {
      method: "POST",
      headers: {
        Authorization: await vapidAuthorization(subscription.endpoint, publicKey, privateKey, subject),
        "Content-Type": "application/json",
        "Content-Encoding": "aes128gcm",
        TTL: "3600",
        Urgency: "high",
      },
      body,
      signal: AbortSignal.timeout(10000),
    });
    return { ok: response.ok, status: response.status, gone: response.status === 404 || response.status === 410 };
  } catch (error) {
    console.warn("[jarvis push] send failed:", error instanceof Error ? error.message : "unknown");
    return { ok: false, status: 0, gone: false };
  }
}

/** Send to all subscriptions; calls onGone for each expired (404/410) endpoint so the caller can prune it. */
export async function sendJarvisPushToAll(
  subscriptions: PushSubscriptionRow[],
  payload: JarvisPushPayload,
  onGone?: (endpoint: string) => Promise<void> | void,
): Promise<{ sent: number; failed: number; pruned: number }> {
  let sent = 0;
  let failed = 0;
  let pruned = 0;
  for (const subscription of subscriptions) {
    const result = await sendJarvisPush(subscription, payload);
    if (result.ok) sent += 1;
    else failed += 1;
    if (result.gone) {
      pruned += 1;
      try { await onGone?.(subscription.endpoint); } catch { /* pruning is best-effort */ }
    }
  }
  return { sent, failed, pruned };
}
