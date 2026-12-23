import { defineConfig } from "@playwright/test"

// e2e tests run against a production build (`next start`) so the service worker is active, and a
// real backend. See e2e/README.md for the one-command runner (scripts/run_e2e.sh).
export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  retries: 0,
  use: {
    baseURL: process.env.PWA_URL || "http://localhost:3105",
    geolocation: { latitude: 19.0760, longitude: 72.8777 },
    permissions: ["geolocation"],
    serviceWorkers: "allow",
  },
})
