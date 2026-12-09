import app from "vinext/server/fetch-handler";
import { scheduledQueue, scheduledResearch } from "./src/lib/studio-schedule.ts";
import { setWorkerEnv } from "./src/lib/cloudflare-runtime.ts";
export * from "vinext/server/fetch-handler";

const studio = {
  ...app,
  async fetch(request, env, ctx) {
    setWorkerEnv(env);
    return app.fetch(request, env, ctx);
  },
  async scheduled(controller, env) {
    const config = {
      url: env.NEXT_PUBLIC_SUPABASE_URL,
      key: env.SUPABASE_SERVICE_ROLE_KEY,
      token: env.STUDIO_GITHUB_DISPATCH_TOKEN,
    };
    return controller.cron === "*/10 * * * *"
      ? scheduledQueue(config)
      : scheduledResearch(config, new Date(controller.scheduledTime));
  },
};
export default studio;
