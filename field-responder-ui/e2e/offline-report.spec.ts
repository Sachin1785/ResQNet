import { expect, request, test } from "@playwright/test"

// R-1.6 "done when": a report submitted in airplane mode is delivered exactly once on reconnect.
const API = process.env.E2E_API_URL || "http://127.0.0.1:5055/api"

test("offline report is queued and delivered exactly once after reconnect", async ({ page, context }) => {
  const api = await request.newContext()
  const username = `e2e-${Date.now()}`
  const reg = await api.post(`${API}/auth/register`, { data: { username, password: "E2e-Pass-1234", name: "E2E Citizen" } })
  expect(reg.status()).toBe(201)
  const auth = await reg.json()
  const session = { accessToken: auth.access_token, refreshToken: auth.refresh_token, user: auth.user }
  await page.addInitScript((s) => window.localStorage.setItem("resqnet.session", JSON.stringify(s)), session)
  const mine = async () => {
    const r = await api.get(`${API}/incidents?mine=1`, { headers: { Authorization: `Bearer ${auth.access_token}` } })
    return (await r.json()).incidents as any[]
  }

  await page.goto("/user")
  await page.getByRole("button", { name: "Report" }).click()
  await page.getByRole("button", { name: /Medical/ }).click()
  await page.getByPlaceholder("Describe what's happening...").fill("E2E: person collapsed near the station, not responding")
  await expect(page.getByPlaceholder("e.g. 19.0760")).toHaveValue(/^19\.07/, { timeout: 15_000 }) // GPS captured

  // Airplane mode
  await context.setOffline(true)
  await page.getByRole("button", { name: "Submit Report" }).click()
  await expect(page.getByText("Saved offline")).toBeVisible()
  const queued = await page.evaluate(
    () =>
      new Promise<number>((resolve) => {
        const req = indexedDB.open("resqnet-outbox", 1)
        req.onsuccess = () => {
          const countReq = req.result.transaction("items", "readonly").objectStore("items").count()
          countReq.onsuccess = () => resolve(countReq.result)
        }
      }),
  )
  expect(queued).toBe(1)
  expect(await mine()).toHaveLength(0)

  // Reconnect: the outbox flushes on the `online` event.
  await context.setOffline(false)
  await expect.poll(async () => (await mine()).length, { timeout: 30_000 }).toBe(1)

  // Force extra flushes and a replay of the same client_id: still exactly one incident, one report.
  await page.evaluate(() => window.dispatchEvent(new Event("online")))
  await page.waitForTimeout(2_000)
  const incidents = await mine()
  expect(incidents).toHaveLength(1)
  expect(incidents[0].report_count).toBe(1)
  expect(incidents[0].type).toBe("medical")
})
