"use client"

import { Loader2, Radio, Send, Siren } from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"
import { cn } from "@/lib/utils"
import { useWebSocket } from "@/hooks/use-websocket"
import { commsAPI, personnelAPI } from "@/lib/api"
import { getSession } from "@/lib/auth"
import { formatLocalTime } from "@/lib/time"

interface Msg {
  id: string | number
  sender_id?: number | null
  sender_name: string
  message: string
  time: string
  type: "sent" | "received" | "system"
}

/**
 * Team channel (broadcast to all responders) and, while on a mission, the incident channel shared
 * only with dispatch and the other units assigned to that incident (enforced by the server).
 */
export default function CommsView() {
  const me = getSession()?.user
  const [channel, setChannel] = useState<"team" | "incident">("team")
  const [incidentId, setIncidentId] = useState<number | null>(null)
  const [team, setTeam] = useState<Msg[]>([
    { id: "welcome", sender_name: "System", message: "Team channel: every responder receives these messages.", time: "", type: "system" },
  ])
  const [incidentMsgs, setIncidentMsgs] = useState<Msg[]>([])
  const [pending, setPending] = useState("")
  const [sending, setSending] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const { on, off, emit, isConnected } = useWebSocket({ autoConnect: true })

  const toMsg = useCallback(
    (d: any): Msg => ({
      id: d.comm_id ?? d.id,
      sender_id: d.sender_id,
      sender_name: d.sender_name || "Unknown",
      message: d.message,
      time: formatLocalTime(d.timestamp || d.created_at),
      type: d.type === "system" ? "system" : d.sender_id === me?.id ? "sent" : "received",
    }),
    [me?.id],
  )

  const loadAssignment = useCallback(async () => {
    if (!me) return
    try {
      const res = await personnelAPI.getByUserId(me.id)
      const inc = res.personnel?.assignment?.incident_id ?? res.personnel?.assigned_incident_id ?? null
      setIncidentId(inc)
      if (inc) setChannel("incident")
    } catch {
      setIncidentId(null)
    }
  }, [me?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    loadAssignment()
  }, [loadAssignment])

  useEffect(() => {
    if (!incidentId || !isConnected) return
    commsAPI
      .getIncidentMessages(incidentId)
      .then((res: any) => setIncidentMsgs((res.communications || []).slice().reverse().map(toMsg)))
      .catch(() => setIncidentMsgs([]))
    emit("join_incident", { incident_id: incidentId })
    return () => emit("leave_incident", { incident_id: incidentId })
  }, [incidentId, isConnected, emit, toMsg])

  useEffect(() => {
    if (!isConnected) return
    const onTeam = (d: any) => setTeam((prev) => (prev.some((m) => m.id === d.comm_id) ? prev : [...prev, toMsg(d)]))
    const onIncident = (d: any) => {
      if (d.incident_id !== incidentId) return
      setIncidentMsgs((prev) => (prev.some((m) => m.id === d.comm_id) ? prev : [...prev, toMsg(d)]))
    }
    on("broadcast_received", onTeam)
    on("message_received", onIncident)
    on("communication_received", onIncident)
    on("personnel_assigned", loadAssignment)
    on("assignment_updated", loadAssignment)
    return () => {
      off("broadcast_received", onTeam)
      off("message_received", onIncident)
      off("communication_received", onIncident)
      off("personnel_assigned", loadAssignment)
      off("assignment_updated", loadAssignment)
    }
  }, [isConnected, on, off, incidentId, toMsg, loadAssignment])

  const messages = channel === "incident" ? incidentMsgs : team

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [messages])

  const send = async () => {
    const text = pending.trim()
    if (!text || sending) return
    setSending(true)
    try {
      if (channel === "incident" && incidentId) await commsAPI.sendMessage({ incident_id: incidentId, message: text })
      else emit("broadcast_message", { message: text })
      setPending("")
    } catch (e) {
      alert(e instanceof Error ? e.message : "Failed to send")
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="flex flex-col h-full bg-background pb-20">
      <div className="px-4 pt-6 pb-2">
        <h1 className="text-2xl font-bold">Communications</h1>
      </div>
      <div className="flex mx-4 mb-2 rounded-xl bg-muted/40 p-1 text-sm">
        <button onClick={() => setChannel("team")} className={cn("flex-1 py-2 rounded-lg flex items-center justify-center gap-1", channel === "team" && "bg-background shadow font-semibold")}>
          <Radio className="w-4 h-4" /> Team
        </button>
        <button
          disabled={!incidentId}
          onClick={() => setChannel("incident")}
          className={cn("flex-1 py-2 rounded-lg flex items-center justify-center gap-1 disabled:opacity-40", channel === "incident" && "bg-background shadow font-semibold")}
        >
          <Siren className="w-4 h-4" /> {incidentId ? `Incident #${incidentId}` : "No mission"}
        </button>
      </div>
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 space-y-2">
        {messages.map((m) => (
          <div key={m.id} className={cn("flex", m.type === "sent" ? "justify-end" : "justify-start")}>
            {m.type === "system" ? (
              <div className="w-full text-center text-xs text-muted-foreground italic py-1">{m.message}</div>
            ) : (
              <div className={cn("max-w-[80%] rounded-2xl px-3 py-2 text-sm", m.type === "sent" ? "bg-primary text-primary-foreground" : "bg-muted")}>
                {m.type === "received" && <div className="text-[10px] font-semibold opacity-80">{m.sender_name}</div>}
                <div>{m.message}</div>
                <div className="text-[10px] opacity-70 text-right mt-0.5">{m.time}</div>
              </div>
            )}
          </div>
        ))}
      </div>
      <div className="px-4 py-2 flex gap-2 border-t border-border">
        <input
          value={pending}
          onChange={(e) => setPending(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && send()}
          placeholder={channel === "incident" ? "Message incident team…" : "Message all responders…"}
          className="flex-1 px-3 py-2 rounded-xl bg-muted/40 border border-border text-sm"
          disabled={!isConnected}
        />
        <button onClick={send} disabled={sending || !pending.trim() || !isConnected} className="p-2 rounded-xl bg-primary text-primary-foreground disabled:opacity-50">
          {sending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
        </button>
      </div>
    </div>
  )
}
