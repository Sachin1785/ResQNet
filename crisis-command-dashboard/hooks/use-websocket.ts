"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { io, Socket } from "socket.io-client"
import { getAccessToken, onSessionChange, refreshSession } from "@/lib/auth"

const SOCKET_URL = process.env.NEXT_PUBLIC_SOCKET_URL || "http://localhost:5000"

interface UseWebSocketOptions {
  autoConnect?: boolean
  onConnect?: () => void
  onDisconnect?: () => void
  onError?: (error: any) => void
}

export function useWebSocket(options: UseWebSocketOptions = {}) {
  const { autoConnect = true } = options
  const [isConnected, setIsConnected] = useState(false)
  const [sessionVersion, setSessionVersion] = useState(0)
  const socketRef = useRef<Socket | null>(null)
  const optionsRef = useRef(options)
  optionsRef.current = options

  // Reconnect with the new token whenever the session changes (login, refresh, logout).
  useEffect(() => onSessionChange(() => setSessionVersion((v) => v + 1)), [])

  useEffect(() => {
    if (typeof window === "undefined" || !autoConnect) return
    if (!getAccessToken()) return

    const socket = io(SOCKET_URL, {
      transports: ["websocket", "polling"],
      // A function so every reconnect attempt uses the current access token.
      auth: (cb) => cb({ token: getAccessToken() }),
      extraHeaders: { "ngrok-skip-browser-warning": "true" },
      reconnection: true,
      reconnectionDelay: 1000,
      reconnectionAttempts: Infinity,
    })
    socketRef.current = socket

    socket.on("connect", () => {
      setIsConnected(true)
      optionsRef.current.onConnect?.()
    })
    socket.on("disconnect", () => {
      setIsConnected(false)
      optionsRef.current.onDisconnect?.()
    })
    socket.on("connect_error", async (error) => {
      optionsRef.current.onError?.(error)
      // The server refuses expired tokens; refresh once and let socket.io retry.
      if (String(error?.message || "").includes("unauthorized")) await refreshSession()
    })

    return () => {
      socket.disconnect()
      socketRef.current = null
    }
  }, [autoConnect, sessionVersion])

  const emit = useCallback((event: string, data: any, ack?: (res: any) => void) => {
    const s = socketRef.current
    if (s?.connected) {
      if (ack) s.emit(event, data, ack)
      else s.emit(event, data)
    } else {
      console.warn("Socket not connected, cannot emit:", event)
    }
  }, [])

  const on = useCallback((event: string, callback: (data: any) => void) => {
    socketRef.current?.on(event, callback)
  }, [])

  const off = useCallback((event: string, callback?: (data: any) => void) => {
    socketRef.current?.off(event, callback)
  }, [])

  const joinIncident = useCallback((incidentId: number) => emit("join_incident", { incident_id: incidentId }), [emit])
  const leaveIncident = useCallback((incidentId: number) => emit("leave_incident", { incident_id: incidentId }), [emit])
  const updateLocation = useCallback(
    (personnelId: number, lat: number, lng: number) => emit("location_update", { personnel_id: personnelId, lat, lng }),
    [emit],
  )
  const updateIncident = useCallback(
    (incidentId: number, type: string, data: any) => emit("incident_update", { incident_id: incidentId, type, data }),
    [emit],
  )
  const sendMessage = useCallback(
    (incidentId: number, message: string) => emit("new_message", { incident_id: incidentId, message }),
    [emit],
  )
  const updateStatus = useCallback(
    (personnelId: number, status: string) => emit("status_update", { personnel_id: personnelId, status }),
    [emit],
  )

  return {
    socket: socketRef.current,
    isConnected,
    emit,
    on,
    off,
    joinIncident,
    leaveIncident,
    updateLocation,
    updateIncident,
    sendMessage,
    updateStatus,
  }
}
