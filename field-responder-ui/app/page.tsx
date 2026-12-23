"use client"

import { useEffect } from "react"
import { useRouter } from "next/navigation"
import { getSession } from "@/lib/auth"
import { homeFor } from "@/hooks/use-session"

export default function Home() {
    const router = useRouter()
    useEffect(() => {
        const s = getSession()
        router.replace(s ? homeFor(s.user.role) : "/login")
    }, [router])
    return null
}
