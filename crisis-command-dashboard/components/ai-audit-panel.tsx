"use client"

import { useEffect, useState } from "react"
import { Brain } from "lucide-react"
import { aiAPI } from "@/lib/api"

/** Shadow-mode view: matcher vs Gemini agreement, precision against dispatcher decisions, queue health. */
export default function AIAuditPanel() {
  const [health, setHealth] = useState<any>(null)
  const [audit, setAudit] = useState<any>(null)
  const [error, setError] = useState("")

  useEffect(() => {
    Promise.all([aiAPI.health(), aiAPI.audit()])
      .then(([h, a]) => {
        setHealth(h)
        setAudit(a)
      })
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load"))
  }, [])

  const pct = (v: number | null | undefined) => (v == null ? "n/a" : `${Math.round(v * 100)}%`)

  return (
    <div className="h-full overflow-y-auto p-3 space-y-3 text-xs">
      <div className="flex items-center gap-2 text-sm font-semibold">
        <Brain className="w-4 h-4 text-primary" /> AI verification
      </div>
      {error && <div className="text-destructive">{error}</div>}
      {health && (
        <div className="rounded-lg border border-border p-3 space-y-1">
          <div>Primary verifier: <b>{health.matcher.primary}</b></div>
          <div>Gemini: {health.gemini.configured ? `configured (${health.gemini.model})` : "not configured"}</div>
          <div>
            Matcher: {health.matcher.available ? `loaded (${health.matcher.model_version ?? "unknown version"})` : `unavailable — ${health.matcher.reason}`}
          </div>
          <div>Thresholds: {health.matcher.threshold_version} (τ_lo {health.matcher.tau_lo}, τ_hi {health.matcher.tau_hi})</div>
          <div>Recapture model: {health.ird.model_available ? "loaded" : health.ird.reason}</div>
          <div>
            Jobs: {Object.entries(health.jobs.counts || {}).map(([k, v]) => `${k} ${v}`).join(", ") || "none"}
          </div>
          {health.jobs.dead?.length > 0 && (
            <div className="text-destructive">Dead jobs: {health.jobs.dead.map((d: any) => `#${d.id} ${d.last_error}`).join("; ")}</div>
          )}
        </div>
      )}
      {audit && (
        <div className="rounded-lg border border-border p-3 space-y-1">
          <div className="font-semibold">Shadow mode (matcher vs Gemini)</div>
          <div>Photos compared: {audit.compared} (both decided: {audit.both_decided})</div>
          <div>Agreement: {pct(audit.agreement_rate)}</div>
          <div>
            Precision of “match” vs dispatcher decisions: Gemini {pct(audit.match_precision.gemini)}, matcher {pct(audit.match_precision.matcher)}
          </div>
          <div>Dispatcher overrides: {JSON.stringify(audit.dispatcher_overrides)}</div>
          <div>
            Latency: {Object.entries(audit.latency_ms || {}).map(([m, v]: any) => `${m} ${v.avg} ms (n=${v.n})`).join(", ") || "n/a"}
          </div>
          {audit.disagreements?.length > 0 && (
            <div className="pt-1">
              <div className="font-semibold">Disagreements</div>
              {audit.disagreements.slice(0, 20).map((d: any) => (
                <div key={d.attachment_id} className="font-mono">
                  #{d.incident_id}/att {d.attachment_id}: gemini={d.gemini} matcher={d.matcher}
                </div>
              ))}
            </div>
          )}
          <p className="text-muted-foreground pt-1">
            Switch VERIFICATION_PRIMARY to “matcher” only when it matches or beats Gemini’s precision on ≥200 reviewed reports.
          </p>
        </div>
      )}
    </div>
  )
}
