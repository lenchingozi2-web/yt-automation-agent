import { bindings, defineConfig, defineWorker, triggers } from "cf/config";

export default defineConfig(({ isPreview }) => ({
  worker: defineWorker({
    name: "lenxiq-studio",
    entrypoint: "./cloudflare-entry.js",
    compatibilityDate: "2026-11-26",
    ...(isPreview ? {} : { triggers: [triggers.scheduled({ schedule: "11 23 * * *" }), triggers.scheduled({ schedule: "19 1 * * *" }), triggers.scheduled({ schedule: "*/10 * * * *" })] }),
    observability: { enabled: true, headSamplingRate: 0.1, traces: { enabled: true, headSamplingRate: 0.1 } },
    assets: {
      htmlHandling: "none",
      notFoundHandling: "none",
      runWorkerFirst: ["/*", "!/_next/static/*", "!/*/_next/static/*", "!/icon.svg", "!/icon-192.png", "!/icon-512.png", "!/apple-touch-icon.png", "!/lenxiq.jpg", "!/sw.js", "!/manifest.webmanifest"],
    },
    env: {
      ASSETS: bindings.assets(),
      // Workers AI binds remotely; omit only during credential-less CI preview smoke tests.
      ...(isPreview || process.env.STUDIO_CI_NO_REMOTE_BINDINGS ? {} : { AI: bindings.ai() }),
      CLOUDFLARE_R2_ACCOUNT_ID: bindings.secret(),
      CLOUDFLARE_R2_ACCESS_KEY_ID: bindings.secret(),
      CLOUDFLARE_R2_SECRET_ACCESS_KEY: bindings.secret(),
      CLOUDFLARE_R2_BUCKET_NAME: bindings.secret(),
    },
  }),
}));
