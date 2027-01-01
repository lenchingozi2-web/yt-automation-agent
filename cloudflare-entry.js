import app from "vinext/server/fetch-handler";
import { scheduledJarvisWakeup, scheduledQueue, scheduledResearch } from "./src/lib/studio-schedule.ts";
export * from "vinext/server/fetch-handler";

const studio = {
  ...app,
  async fetch(request, env, ctx) {
    globalThis.__LENSIQ_CLOUDFLARE_ENV__ = env;
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/tts/v1") && url.pathname.endsWith("/")) {
      url.pathname = url.pathname.replace(/\/+$/, "");
      return app.fetch(new Request(url.toString(), request), env, ctx);
    }
    return app.fetch(request, env, ctx);
  },
  async scheduled(controller, env) {
    // Keep token types separate: workflow_dispatch needs an Actions-capable token;
    // GH_DISPATCH_TOKEN (Contents-only) must never be used for it or renders stay Queued.
    const workflowToken = env.STUDIO_GITHUB_DISPATCH_TOKEN || env.GITHUB_TOKEN || env.GH_PAT || env.GH_TOKEN || "";
    const config = {
      url: env.NEXT_PUBLIC_SUPABASE_URL,
      key: env.SUPABASE_SERVICE_ROLE_KEY,
      token: workflowToken,
      dispatchToken: env.GH_DISPATCH_TOKEN || workflowToken,
    };
    if (controller.cron === "*/10 * * * *") {
      try {
        await scheduledJarvisWakeup(config);
      } catch (err) {
        console.warn("[jarvis wakeup] deferred:", err instanceof Error ? err.message : String(err));
      }
      try {
        return await scheduledQueue(config);
      } catch (err) {
        console.warn("[studio queue] dispatch deferred:", err instanceof Error ? err.message : String(err));
        return { dispatched: false, active: false };
      }
    }
    return scheduledResearch(config, new Date(controller.scheduledTime));
  },
};
export default studio;
