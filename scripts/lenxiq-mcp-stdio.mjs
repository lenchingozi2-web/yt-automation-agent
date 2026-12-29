#!/usr/bin/env node
/**
 * Zero-dependency Node 22+ MCP stdio-to-HTTP bridge for LenxiQ Studio.
 *
 * Bridges newline-delimited MCP JSON-RPC 2.0 over stdin/stdout directly to
 * `${LENXIQ_STUDIO_URL}/api/mcp` authenticated with `LENXIQ_MCP_TOKEN`.
 * No database or YouTube secrets are ever needed locally.
 *
 * Usage:
 *   LENXIQ_STUDIO_URL="https://your-studio-domain" \
 *   LENXIQ_MCP_TOKEN="your-scoped-mcp-token" \
 *   node scripts/lenxiq-mcp-stdio.mjs
 */

import readline from "node:readline";

const baseUrl = (process.env.LENXIQ_STUDIO_URL || "").trim().replace(/\/+$/, "");
const mcpToken = (process.env.LENXIQ_MCP_TOKEN || "").trim();

if (!baseUrl) {
  process.stderr.write("[lenxiq-mcp-stdio] Missing LENXIQ_STUDIO_URL environment variable.\n");
  process.exit(1);
}
if (!mcpToken) {
  process.stderr.write("[lenxiq-mcp-stdio] Missing LENXIQ_MCP_TOKEN environment variable.\n");
  process.exit(1);
}

const endpoint = baseUrl.endsWith("/api/mcp") ? baseUrl : `${baseUrl}/api/mcp`;
let sessionId = "";

function writeJsonRpc(payload) {
  process.stdout.write(`${JSON.stringify(payload)}\n`);
}

async function forwardMessage(rawLine) {
  let parsed;
  try {
    parsed = JSON.parse(rawLine);
  } catch {
    writeJsonRpc({
      jsonrpc: "2.0",
      id: null,
      error: { code: -32700, message: "Parse error: invalid JSON on stdin." },
    });
    return;
  }

  const isNotification =
    parsed && typeof parsed === "object" && !Array.isArray(parsed) && parsed.id === undefined;

  try {
    const headers = {
      "Content-Type": "application/json",
      Accept: "application/json",
      Authorization: `Bearer ${mcpToken}`,
      ...(sessionId ? { "Mcp-Session-Id": sessionId } : {}),
    };
    const response = await fetch(endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify(parsed),
    });

    const nextSession = response.headers.get("mcp-session-id");
    if (nextSession) sessionId = nextSession;

    if (response.status === 202 || response.status === 204 || isNotification) {
      return;
    }

    const text = await response.text();
    if (!response.ok) {
      let detail = text.slice(0, 300);
      try {
        const errJson = JSON.parse(text);
        if (errJson?.error) {
          detail = typeof errJson.error === "string" ? errJson.error : errJson.error.message || detail;
        }
      } catch {
        // Keep bounded text summary.
      }
      if (!isNotification) {
        writeJsonRpc({
          jsonrpc: "2.0",
          id: parsed?.id ?? null,
          error: {
            code: response.status === 401 ? -32001 : -32000,
            message: `LenxiQ MCP HTTP ${response.status}: ${detail}`,
          },
        });
      }
      return;
    }

    if (text.trim()) {
      const reply = JSON.parse(text);
      writeJsonRpc(reply);
    }
  } catch (error) {
    const msg = error instanceof Error ? error.message : String(error);
    process.stderr.write(`[lenxiq-mcp-stdio] Request error: ${msg}\n`);
    if (!isNotification) {
      writeJsonRpc({
        jsonrpc: "2.0",
        id: parsed?.id ?? null,
        error: { code: -32002, message: `Bridge transport error: ${msg}` },
      });
    }
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let chain = Promise.resolve();

rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  chain = chain.then(() => forwardMessage(trimmed));
});

rl.on("close", () => {
  void chain.finally(() => process.exit(0));
});
