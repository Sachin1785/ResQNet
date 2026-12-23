"use client"

import { useEffect, useRef } from "react"
import { personnelAPI } from "@/lib/api"
import { useWebSocket } from "@/hooks/use-websocket"

const PULSE_MS = 10_000

/**
 * Sends the responder's GPS every 10 s over the authenticated Socket.IO connection
 * (`location_update`). The server broadcasts every point immediately, persists at most one per
 * 30 s, and evaluates geofences. When the socket is down it falls back to the REST endpoint.
 */
export function useResponderLocation(responderId: number | null, isEnabled: boolean) {
  const { isConnected, emit } = useWebSocket({ autoConnect: isEnabled })
  const connectedRef = useRef(isConnected)
  connectedRef.current = isConnected

  useEffect(() => {
    if (!isEnabled || !responderId || typeof navigator === "undefined" || !("geolocation" in navigator)) return

    const send = (lat: number, lng: number) => {
      if (connectedRef.current) {
        emit("location_update", { personnel_id: responderId, lat, lng })
      } else if (navigator.onLine) {
        personnelAPI.updateLocation(responderId, lat, lng).catch((e: unknown) => console.warn("REST location fallback failed", e))
      }
    }

    const pulse = () =>
      navigator.geolocation.getCurrentPosition(
        (pos) => send(pos.coords.latitude, pos.coords.longitude),
        (err) => console.warn("Geolocation error:", err.message),
        { enableHighAccuracy: true, maximumAge: 5_000, timeout: 8_000 },
      )

    pulse()
    const timer = setInterval(pulse, PULSE_MS)
    return () => clearInterval(timer)
  }, [responderId, isEnabled, emit])
}
