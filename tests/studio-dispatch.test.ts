import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatchWorkflow } from "../src/lib/studio-dispatch.ts";
import { scheduledQueue } from "../src/lib/studio-schedule.ts";

test("immediate dispatch includes GitHub's required User-Agent and the chosen inputs", async () => {
  const request: typeof fetch = async (url, init) => {
    assert.ok(String(url).endsWith("nightly_research.yml/dispatches"));
    assert.equal(new Headers(init?.headers).get("User-Agent"), "LenxiQ-Studio");
    assert.deepEqual(JSON.parse(String(init?.body)), { ref: "main", inputs: { preview_only: "false" } });
    return new Response(null, { status: 204 });
  };
  assert.equal((await dispatchWorkflow("token", "nightly_research.yml", { preview_only: "false" }, request)).dispatched, true);
  await assert.rejects(dispatchWorkflow("token", "studio_worker.yml", undefined,
    async () => new Response(null, { status: 403 })), /dispatch failed: HTTP 403/);
});

const config = {url:"https://studio.invalid",key:"sb_secret_fixture",token:"token"};
test("empty queue recovery reads only tiny projections and never wakes expensive workers", async () => {
  let reads = 0;
  const result = await scheduledQueue(config, async (url, init) => {
    assert.ok(String(url).includes("select=id&"));
    assert.ok(!String(url).includes("select=*"));
    assert.equal(new Headers(init?.headers).get("Authorization"), null);
    reads++;
    return Response.json([]);
  });
  assert.equal(reads, 2);
  assert.equal(result.dispatched, false);
});
test("missed dispatch is recovered but an active or queued workflow is not duplicated", async () => {
  for (const active of [false, true]) {
    let posts = 0;
    const result = await scheduledQueue(config, async (url, init) => {
      if (String(url).includes("/rest/v1/")) return Response.json([{id:"waiting-video"}]);
      if (String(url).includes("/runs?")) return Response.json({workflow_runs:active?[{id:1}]:[]});
      posts++;
      assert.equal(init?.method, "POST");
      assert.equal(new Headers(init?.headers).get("User-Agent"), "LenxiQ-Studio");
      return new Response(null,{status:204});
    });
    assert.equal(result.dispatched,!active);
    assert.equal(posts,active?0:1);
  }
});
test("approved upload recovery wakes the probe without bypassing publication consent", async () => {
  let reads = 0;
  const result = await scheduledQueue(config, async (url, init) => {
    if (String(url).includes("/rest/v1/")) {
      reads++;
      if(reads===1)return Response.json([]);
      assert.ok(String(url).includes("publish_approved_at=not.is.null"));
      return Response.json([{id:"approved-upload"}]);
    }
    if (String(url).includes("/runs?")) return Response.json({workflow_runs:[]});
    assert.equal(init?.method,"POST");
    return new Response(null,{status:204});
  });
  assert.equal(result.dispatched,true);
});
