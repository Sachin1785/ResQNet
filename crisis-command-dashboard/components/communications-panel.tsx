"use client"

import { Loader2, Radio, Send, Siren } from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"
import { cn } from "@/lib/utils"
import { useWebSocket } from "@/hooks/use-websocket"
import { commsAPI } from "@/lib/api"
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
 * Two channels:
 *  - Broadcast: every responder (global, as before)
 *  - Incident: only dispatch + units with an active assignment on the selected incident.
 *    The server enforces membership of the incident room.
 */
export default function CommunicationsPanel({ incident }: { incident?: { id: number; title: string } | null }) {
  const me = getSession()?.user
  const [channel, setChannel] = useState<"broadcast" | "incident">("broadcast")
  const [broadcast, setBroadcast] = useState<Msg[]>([
    { id: "welcome", sender_name: "System", message: "Broadcast channel: messages go to all field responders.", time: "", type: "system" },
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
      time: formatLocalTime(d.timestamp || d.created_at) || new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      type: d.type === "system" ? "system" : d.sender_id === me?.id ? "sent" : "received",
    }),
    [me?.id],
  )

  useEffect(() => {
    if (incident) setChannel("incident")
  }, [incident?.id]) // eslint-disable-line react-hooks/exhaustive-deps

  // Incident history + room membership
  useEffect(() => {
    if (!incident || !isConnected) return
    let cancelled = false
    commsAPI
      .getIncidentMessages(incident.id)
      .then((res: any) => {
        if (!cancelled) setIncidentMsgs((res.communications || []).slice().reverse().map(toMsg))
      })
      .catch(() => setIncidentMsgs([]))
    emit("join_incident", { incident_id: incident.id })
    return () => {
      cancelled = true
      emit("leave_incident", { incident_id: incident.id })
    }
  }, [incident?.id, isConnected, emit, toMsg]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!isConnected) return
    const onBroadcast = (d: any) =>
      setBroadcast((prev) => (prev.some((m) => m.id === d.comm_id) ? prev : [...prev, toMsg(d)]))
    const onIncident = (d: any) => {
      if (!incident || d.incident_id !== incident.id) return
      setIncidentMsgs((prev) => (prev.some((m) => m.id === d.comm_id) ? prev : [...prev, toMsg(d)]))
    }
    on("broadcast_received", onBroadcast)
    on("message_received", onIncident)
    on("communication_received", onIncident)
    return () => {
      off("broadcast_received", onBroadcast)
      off("message_received", onIncident)
      off("communication_received", onIncident)
    }
  }, [isConnected, on, off, incident, toMsg])

  const messages = channel === "incident" ? incidentMsgs : broadcast

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [messages])

  const send = async () => {
    const text = pending.trim()
    if (!text || sending) return
    setSending(true)
    try {
      if (channel === "incident" && incident) {
        await commsAPI.sendMessage({ incident_id: incident.id, message: text })
      } else {
        emit("broadcast_message", { message: text })
      }
      setPending("")
    } catch (e) {
      alert(e instanceof Error ? e.message : "Failed to send")
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="flex flex-col h-full">
      <div className="flex border-b border-border text-xs">
        <button
          onClick={() => setChannel("broadcast")}
          className={cn("flex-1 py-2 flex items-center justify-center gap-1", channel === "broadcast" ? "text-primary font-semibold" : "text-muted-foreground")}
        >
          <Radio className="w-3.5 h-3.5" /> Broadcast
        </button>
        <button
          disabled={!incident}
          onClick={() => setChannel("incident")}
          className={cn(
            "flex-1 py-2 flex items-center justify-center gap-1 disabled:opacity-40",
            channel === "incident" ? "text-primary font-semibold" : "text-muted-foreground",
          )}
          title={incident ? incident.title : "Select an incident to open its channel"}
        >
          <Siren className="w-3.5 h-3.5" /> {incident ? `Incident #${incident.id}` : "Incident"}
        </button>
      </div>

      <div ref={scrollRef} className="flex-1 overflow-y-auto p-3 space-y-2">
        {channel === "incident" && incidentMsgs.length === 0 && (
          <div className="text-xs text-muted-foreground text-center py-6">
            No messages yet. Only dispatch and units assigned to this incident can see this channel.
          </div>
        )}
        {messages.map((msg) => (
          <div key={msg.id} className={cn("flex flex-col", msg.type === "sent" ? "items-end" : "items-start")}>
            {msg.type === "system" ? (
              <div className="w-full text-center text-[11px] text-muted-foreground italic">{msg.message}</div>
            ) : (
              <div className={cn("max-w-[85%] rounded-lg px-3 py-2 text-sm", msg.type === "sent" ? "bg-primary text-primary-foreground" : "bg-muted")}>
                {msg.type === "received" && <div className="text-[10px] font-semibold opacity-80 mb-0.5">{msg.sender_name}</div>}
                <div>{msg.message}</div>
                <div className="text-[10px] opacity-70 mt-1 text-right">{msg.time}</div>
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="p-3 border-t border-border flex gap-2">
        <input
          value={pending}
          onChange={(e) => setPending(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault()
              send()
            }
          }}
          placeholder={channel === "incident" ? `Message incident #${incident?.id} team…` : "Broadcast to all responders…"}
          className="flex-1 px-3 py-2 rounded-lg bg-background border border-border text-sm"
          disabled={!isConnected}
        />
        <button onClick={send} disabled={sending || !pending.trim() || !isConnected} className="p-2 rounded-lg bg-primary text-primary-foreground disabled:opacity-50">
          {sending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
        </button>
      </div>
    </div>
  )
}
