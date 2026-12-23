"use client"

import { useEffect, useState } from "react"
import { useRouter } from "next/navigation"
import { getSession, onSessionChange, type Role, type Session } from "@/lib/auth"
import { installOutboxSync } from "@/lib/outbox"

export function homeFor(role: Role) {
  return role === "responder" ? "/responder" : "/user"
}

/**
 * Returns the session when its role is allowed; otherwise redirects (to login, or to the
 * right home screen for the role). Also starts the offline outbox sync once signed in.
 */
export function useRequireSession(roles: Role[]) {
  const router = useRouter()
  const [session, setSession] = useState<Session | null>(null)

  useEffect(() => {
    const check = (s: Session | null) => {
      if (!s) {
        router.replace("/login")
        return
      }
      if (!roles.includes(s.user.role)) {
        router.replace(homeFor(s.user.role))
        return
      }
      setSession(s)
      installOutboxSync()
    }
    check(getSession())
    return onSessionChange(check)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [router, roles.join(",")])

  return session
}
