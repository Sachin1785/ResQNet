"use client"

import { useEffect, useState, type ReactNode } from "react"
import { useRouter } from "next/navigation"
import { getSession, onSessionChange, type Session } from "@/lib/auth"

const STAFF = ["dispatcher", "admin"]

/** Renders children only for a dispatcher/admin session; otherwise redirects to /login. */
export function AuthGate({ children }: { children: ReactNode }) {
  const router = useRouter()
  const [session, setSessionState] = useState<Session | null | undefined>(undefined)

  useEffect(() => {
    const s = getSession()
    setSessionState(s)
    return onSessionChange(setSessionState)
  }, [])

  useEffect(() => {
    if (session === undefined) return
    if (!session || !STAFF.includes(session.user.role)) router.replace("/login")
  }, [session, router])

  if (!session || !STAFF.includes(session.user.role)) {
    return (
      <div className="w-full h-screen flex items-center justify-center bg-background text-muted-foreground">
        Checking session…
      </div>
    )
  }
  return <>{children}</>
}
