"use client"

import { useState } from "react"
import { useRouter } from "next/navigation"
import { AlertTriangle, Loader2, LogIn } from "lucide-react"
import { login, logout } from "@/lib/auth"

export default function DashboardLogin() {
  const router = useRouter()
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [error, setError] = useState("")
  const [loading, setLoading] = useState(false)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError("")
    setLoading(true)
    try {
      const session = await login(username, password)
      if (session.user.role !== "dispatcher" && session.user.role !== "admin") {
        await logout()
        setError("The command dashboard is for dispatchers and admins. Use the field app instead.")
        return
      }
      router.replace("/")
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed")
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-background p-4">
      <form onSubmit={submit} className="w-full max-w-sm bg-card border border-border rounded-2xl p-6 space-y-4 shadow-lg">
        <div className="flex items-center gap-2">
          <AlertTriangle className="w-6 h-6 text-primary" />
          <h1 className="text-xl font-bold">ResQNet Command</h1>
        </div>
        <p className="text-sm text-muted-foreground">Sign in with a dispatcher or admin account.</p>
        <label className="block text-sm font-medium">
          Username
          <input
            className="mt-1 w-full px-3 py-2 rounded-lg bg-background border border-border"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            required
          />
        </label>
        <label className="block text-sm font-medium">
          Password
          <input
            type="password"
            className="mt-1 w-full px-3 py-2 rounded-lg bg-background border border-border"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            required
          />
        </label>
        {error && <div className="text-sm text-destructive bg-destructive/10 rounded-lg px-3 py-2">{error}</div>}
        <button
          type="submit"
          disabled={loading}
          className="w-full flex items-center justify-center gap-2 bg-primary text-primary-foreground rounded-lg py-2 font-medium disabled:opacity-50"
        >
          {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <LogIn className="w-4 h-4" />}
          Sign in
        </button>
        <p className="text-xs text-muted-foreground">
          First start prints the seeded account passwords in the backend console (or set RESQNET_SEED_PASSWORD).
        </p>
      </form>
    </div>
  )
}
