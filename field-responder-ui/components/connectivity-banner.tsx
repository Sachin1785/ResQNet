"use client"

import { useEffect, useState } from "react"
import { CloudOff, RefreshCw } from "lucide-react"
import { SERVER_BASE } from "@/lib/auth"
import { flushOutbox, onOutboxChange } from "@/lib/outbox"

const SOS_APP_LINK = process.env.NEXT_PUBLIC_SOS_MESH_DEEPLINK || "resqnet-sos://report"

/**
 * Real connectivity, not just navigator.onLine: pings /health every 20 s.
 * When offline, reports are queued in the outbox. The PWA cannot relay over Bluetooth by itself;
 * if the native SOS Mesh app is installed, the banner offers a hand-off for an SOS.
 */
export default function ConnectivityBanner() {
  const [online, setOnline] = useState(true)
  const [pending, setPending] = useState(0)

  useEffect(() => onOutboxChange(setPending), [])

  useEffect(() => {
    let cancelled = false
    const check = async () => {
      if (!navigator.onLine) {
        if (!cancelled) setOnline(false)
        return
      }
      try {
        const ctrl = new AbortController()
        const t = setTimeout(() => ctrl.abort(), 4000)
        const res = await fetch(`${SERVER_BASE}/health`, { cache: "no-store", signal: ctrl.signal })
        clearTimeout(t)
        if (!cancelled) setOnline(res.ok)
        if (res.ok) flushOutbox()
      } catch {
        if (!cancelled) setOnline(false)
      }
    }
    check()
    const timer = setInterval(check, 20_000)
    window.addEventListener("online", check)
    window.addEventListener("offline", check)
    return () => {
      cancelled = true
      clearInterval(timer)
      window.removeEventListener("online", check)
      window.removeEventListener("offline", check)
    }
  }, [])

  if (online && pending === 0) return null
  return (
    <div className={`text-xs px-3 py-2 flex items-center gap-2 ${online ? "bg-blue-600 text-white" : "bg-amber-600 text-white"}`}>
      {online ? <RefreshCw className="w-4 h-4 animate-spin" /> : <CloudOff className="w-4 h-4" />}
      <span className="flex-1">
        {online
          ? `Sending ${pending} saved item(s)…`
          : `Offline. ${pending ? `${pending} item(s) saved and will send automatically.` : "Reports will be saved and sent when you reconnect."}`}
      </span>
      {!online && (
        <a href={SOS_APP_LINK} className="underline font-semibold whitespace-nowrap">
          SOS via mesh app
        </a>
      )}
    </div>
  )
}
