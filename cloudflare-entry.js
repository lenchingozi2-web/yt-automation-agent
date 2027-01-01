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
    const config = {
      url: env.NEXT_PUBLIC_SUPABASE_URL,
      key: env.SUPABASE_SERVICE_ROLE_KEY,
      token: env.GH_DISPATCH_TOKEN || env.STUDIO_GITHUB_DISPATCH_TOKEN,
    };
    if (controller.cron === "*/10 * * * *") {
      try {
        await scheduledJarvisWakeup(config);
      } catch (err) {
        console.warn("[jarvis wakeup] deferred:", err instanceof Error ? err.message : String(err));
      }
      return scheduledQueue(config);
    }
    return scheduledResearch(config, new Date(controller.scheduledTime));
  },
};
export default studio;
