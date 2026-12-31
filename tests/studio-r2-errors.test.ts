import test from "node:test";
import assert from "node:assert/strict";
import { toR2RequestError } from "../src/lib/studio-r2.ts";
import { StudioRequestError } from "../src/lib/studio-server.ts";

test("toR2RequestError translates 403 AccessDenied on write to Read-Only guidance", () => {
  const err = toR2RequestError(
    { name: "AccessDenied", Code: "AccessDenied", message: "Access Denied", $metadata: { httpStatusCode: 403 } },
    "write",
  );
  assert.ok(err instanceof StudioRequestError);
  assert.equal(err.status, 403);
  assert.match(err.message, /403 AccessDenied/);
  assert.match(err.message, /Read-Only/);
  assert.match(err.message, /Object Read & Write/);
});

test("toR2RequestError translates 403 AccessDenied on delete and list clearly", () => {
  const delErr = toR2RequestError({ message: "AccessDenied", $metadata: { httpStatusCode: 403 } }, "delete");
  assert.equal(delErr.status, 403);
  assert.match(delErr.message, /Object Read & Write/);

  const listErr = toR2RequestError({ Code: "AccessDenied" }, "list");
  assert.equal(listErr.status, 403);
  assert.match(listErr.message, /403 AccessDenied/);
});

test("toR2RequestError preserves existing StudioRequestError and maps generic failures", () => {
  const existing = new StudioRequestError("Already formatted", 413);
  assert.equal(toR2RequestError(existing, "write"), existing);

  const generic = toR2RequestError(new Error("Network reset"), "read");
  assert.equal(generic.status, 502);
  assert.match(generic.message, /Network reset/);
});
