// Session handling shared by every API call and the Socket.IO connection.
// Access tokens are short-lived (15 min); on a 401 the client refreshes once and retries.

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:5000/api"
export const SERVER_BASE = API_BASE_URL.replace(/\/api$/, "")

const STORAGE_KEY = "resqnet.session"
const LEGACY_TOKEN_KEY = "authToken"
const LEGACY_USER_KEY = "currentUser"

export type Role = "citizen" | "responder" | "dispatcher" | "admin"

export interface SessionUser {
  id: number
  username: string
  name: string
  role: Role
  email?: string | null
  phone?: string | null
  personnel_id?: number | null
}

export interface Session {
  accessToken: string
  refreshToken: string
  user: SessionUser
}

type Listener = (session: Session | null) => void
const listeners = new Set<Listener>()

export function getSession(): Session | null {
  if (typeof window === "undefined") return null
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    return raw ? (JSON.parse(raw) as Session) : null
  } catch {
    return null
  }
}

export function setSession(session: Session | null) {
  if (typeof window === "undefined") return
  if (session) {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session))
    // Older components still read these keys.
    window.localStorage.setItem(LEGACY_TOKEN_KEY, session.accessToken)
    window.localStorage.setItem(LEGACY_USER_KEY, JSON.stringify(session.user))
  } else {
    window.localStorage.removeItem(STORAGE_KEY)
    window.localStorage.removeItem(LEGACY_TOKEN_KEY)
    window.localStorage.removeItem(LEGACY_USER_KEY)
  }
  listeners.forEach((l) => l(session))
}

export function onSessionChange(listener: Listener) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getAccessToken() {
  return getSession()?.accessToken ?? null
}

function sessionFromResponse(data: any): Session {
  return { accessToken: data.access_token, refreshToken: data.refresh_token, user: data.user }
}

export async function login(username: string, password: string): Promise<Session> {
  const res = await fetch(`${API_BASE_URL}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "true" },
    body: JSON.stringify({ username, password }),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok || !data.success) throw new Error(data.error || "Login failed")
  const session = sessionFromResponse(data)
  setSession(session)
  return session
}

export async function register(body: { username: string; password: string; name: string; phone?: string; email?: string }) {
  const res = await fetch(`${API_BASE_URL}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "true" },
    body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok || !data.success) throw new Error(data.error || "Registration failed")
  const session = sessionFromResponse(data)
  setSession(session)
  return session
}

let refreshing: Promise<Session | null> | null = null

export function refreshSession(): Promise<Session | null> {
  if (refreshing) return refreshing
  const current = getSession()
  if (!current?.refreshToken) return Promise.resolve(null)
  refreshing = (async () => {
    try {
      const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "true" },
        body: JSON.stringify({ refresh_token: current.refreshToken }),
      })
      if (!res.ok) {
        setSession(null)
        return null
      }
      const session = sessionFromResponse(await res.json())
      setSession(session)
      return session
    } catch {
      return null // offline: keep the session, the request will fail normally
    } finally {
      refreshing = null
    }
  })()
  return refreshing
}

export async function logout() {
  const s = getSession()
  if (s) {
    try {
      await fetch(`${API_BASE_URL}/auth/logout`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${s.accessToken}` },
        body: JSON.stringify({ refresh_token: s.refreshToken }),
      })
    } catch {
      /* best effort */
    }
  }
  setSession(null)
}

export class ApiError extends Error {
  status: number
  body: any
  constructor(status: number, body: any) {
    super(body?.error || `API Error: ${status}`)
    this.status = status
    this.body = body
  }
}

/** fetch() with the bearer token, one refresh-and-retry on 401, and JSON error handling. */
export async function authFetch(path: string, options: RequestInit = {}, retry = true): Promise<any> {
  const url = path.startsWith("http") ? path : `${API_BASE_URL}${path}`
  const headers: Record<string, string> = {
    "ngrok-skip-browser-warning": "true",
    ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
    ...((options.headers as Record<string, string>) || {}),
  }
  const token = getAccessToken()
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(url, { ...options, headers })
  if (res.status === 401 && retry && getSession()) {
    const refreshed = await refreshSession()
    if (refreshed) return authFetch(path, options, false)
  }
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new ApiError(res.status, body)
  return body
}

/** Absolute URL for a signed upload path returned by the API (attachment.url). */
export function uploadUrl(attachment: { url?: string; filepath?: string }) {
  if (attachment.url) return `${SERVER_BASE}${attachment.url}`
  return `${SERVER_BASE}/${attachment.filepath ?? ""}`
}
