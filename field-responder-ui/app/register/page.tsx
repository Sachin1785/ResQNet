"use client"

import { useState } from "react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { Loader2, UserPlus } from "lucide-react"
import { register } from "@/lib/auth"

export default function RegisterPage() {
  const router = useRouter()
  const [form, setForm] = useState({ name: "", username: "", password: "", phone: "" })
  const [consent, setConsent] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState("")

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value })

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (form.password.length < 8) {
      setError("Password must be at least 8 characters")
      return
    }
    setError("")
    setLoading(true)
    try {
      await register({ ...form, phone: form.phone || undefined })
      router.replace("/user")
    } catch (err) {
      setError(err instanceof Error ? err.message : "Registration failed")
    } finally {
      setLoading(false)
    }
  }

  const input = "w-full px-4 py-3 bg-background border border-border rounded-xl focus:outline-none focus:ring-2 focus:ring-primary/50"

  return (
    <div className="min-h-screen flex items-center justify-center p-4 bg-background">
      <form onSubmit={submit} className="w-full max-w-md bg-card border border-border rounded-2xl p-6 shadow-lg space-y-4">
        <div className="flex items-center gap-2">
          <UserPlus className="w-6 h-6 text-primary" />
          <h1 className="text-2xl font-bold">Create citizen account</h1>
        </div>
        <input className={input} placeholder="Full name" value={form.name} onChange={set("name")} required />
        <input className={input} placeholder="Username" value={form.username} onChange={set("username")} autoComplete="username" required />
        <input className={input} type="password" placeholder="Password (8+ characters)" value={form.password} onChange={set("password")} autoComplete="new-password" required />
        <input className={input} type="tel" placeholder="Phone (optional, for call-backs)" value={form.phone} onChange={set("phone")} />
        <label className="flex gap-2 text-xs text-muted-foreground">
          <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
          I understand my reports, location and photos are shared with emergency dispatch, photos may be checked by an
          automated verification service, and false reports may be investigated.
        </label>
        {error && <div className="bg-destructive/10 text-destructive px-3 py-2 rounded-xl text-sm">{error}</div>}
        <button
          type="submit"
          disabled={loading || !consent}
          className="w-full bg-primary text-primary-foreground py-3 rounded-xl font-medium disabled:opacity-50 flex items-center justify-center gap-2"
        >
          {loading && <Loader2 className="w-4 h-4 animate-spin" />} Create account
        </button>
        <p className="text-sm text-center text-muted-foreground">
          Already registered? <Link href="/login" className="text-primary">Sign in</Link>
        </p>
      </form>
    </div>
  )
}
