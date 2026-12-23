"use client"

import { useCallback, useEffect, useState } from "react"
import { CheckCircle2, ShieldAlert, XCircle } from "lucide-react"
import { incidentsAPI } from "@/lib/api"
import { uploadUrl } from "@/lib/auth"
import { formatLocalTime } from "@/lib/time"

const TRUST_STYLE: Record<string, string> = {
  suspected_fraud: "bg-red-500/15 text-red-500",
  unverified: "bg-amber-500/15 text-amber-500",
  pending: "bg-slate-500/15 text-slate-400",
}

/**
 * Reports the AI worker will not auto-dispatch: suspected fraud, unverified, or pending
 * corroboration. Confirm makes the incident dispatchable; Reject cancels it. Both are logged
 * on the incident timeline with the dispatcher's name.
 */
export default function ReviewQueue({ refreshKey, onChanged }: { refreshKey?: number; onChanged?: () => void }) {
  const [items, setItems] = useState<any[]>([])
  const [busy, setBusy] = useState<number | null>(null)
  const [error, setError] = useState("")

  const load = useCallback(async () => {
    try {
      const res = await incidentsAPI.getReviewQueue()
      setItems(res.incidents || [])
      setError("")
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load review queue")
    }
  }, [])

  useEffect(() => {
    load()
  }, [load, refreshKey])

  const decide = async (id: number, decision: "confirm" | "reject") => {
    const reason = decision === "reject" ? prompt("Reason for rejecting this report?") ?? "" : ""
    if (decision === "reject" && !confirm(`Reject incident #${id}? It will be cancelled.`)) return
    setBusy(id)
    try {
      await incidentsAPI.setTrust(id, decision, reason)
      await load()
      onChanged?.()
    } catch (e) {
      alert(e instanceof Error ? e.message : "Failed")
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="h-full overflow-y-auto p-3 space-y-2">
      <div className="flex items-center gap-2 text-sm font-semibold">
        <ShieldAlert className="w-4 h-4 text-amber-500" />
        Review queue <span className="text-muted-foreground font-normal">({items.length})</span>
      </div>
      <p className="text-xs text-muted-foreground">
        These reports are not auto-dispatched. Confirm after a call-back or other check.
      </p>
      {error && <div className="text-xs text-destructive">{error}</div>}
      {items.length === 0 && !error && <div className="text-xs text-muted-foreground py-8 text-center">Nothing to review.</div>}
      {items.map((inc) => (
        <div key={inc.id} className="rounded-lg border border-border p-3 space-y-2 bg-muted/20">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="text-sm font-semibold truncate">#{inc.id} {inc.title}</div>
              <div className="text-[11px] text-muted-foreground">
                {inc.type} • {inc.severity} • via {inc.report_source} • {formatLocalTime(inc.created_at)} • {inc.report_count} report(s)
              </div>
            </div>
            <span className={`text-[10px] px-2 py-0.5 rounded font-bold uppercase whitespace-nowrap ${TRUST_STYLE[inc.trust_state] || ""}`}>
              {inc.trust_state.replace("_", " ")}
            </span>
          </div>
          {inc.description && <p className="text-xs text-muted-foreground line-clamp-3">{inc.description}</p>}
          {inc.verifications?.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {inc.verifications.map((v: any, i: number) => (
                <span key={i} className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-muted">
                  {v.model}: {v.verdict}{v.score != null ? ` (${Math.round(v.score * 100)}%)` : ""}{v.is_primary ? " *" : ""}
                </span>
              ))}
            </div>
          )}
          {inc.attachments?.filter((a: any) => a.file_type === "image").slice(0, 3).length > 0 && (
            <div className="flex gap-2">
              {inc.attachments.filter((a: any) => a.file_type === "image").slice(0, 3).map((a: any) => (
                <a key={a.id} href={uploadUrl(a)} target="_blank" rel="noreferrer">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={uploadUrl(a)} alt="evidence" className="w-16 h-16 object-cover rounded border border-border" />
                </a>
              ))}
            </div>
          )}
          {inc.ai_analysis && <p className="text-[11px] italic text-muted-foreground">AI: {inc.ai_analysis}</p>}
          <div className="flex gap-2">
            <button
              disabled={busy === inc.id}
              onClick={() => decide(inc.id, "confirm")}
              className="flex-1 flex items-center justify-center gap-1 text-xs py-1.5 rounded bg-emerald-600 text-white disabled:opacity-50"
            >
              <CheckCircle2 className="w-3.5 h-3.5" /> Confirm
            </button>
            <button
              disabled={busy === inc.id}
              onClick={() => decide(inc.id, "reject")}
              className="flex-1 flex items-center justify-center gap-1 text-xs py-1.5 rounded bg-red-600 text-white disabled:opacity-50"
            >
              <XCircle className="w-3.5 h-3.5" /> Reject
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}
