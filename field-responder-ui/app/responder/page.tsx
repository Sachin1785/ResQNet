"use client"

import { useState, useEffect } from "react"
import { useRequireSession } from "@/hooks/use-session"
import ConnectivityBanner from "@/components/connectivity-banner"
import BottomNav from "@/components/bottom-nav"
import { useResponderLocation } from "@/hooks/use-responder-location"

// Responder Views
import MissionView from "@/components/mission-view"
import IncidentsView from "@/components/incidents-view"
import CommsView from "@/components/comms-view"
import TeamView from "@/components/team-view"
import ProfileView from "@/components/profile-view"

export default function ResponderPage() {
    const session = useRequireSession(["responder"])
    const currentUser = session?.user ?? null
    const [personnelId, setPersonnelId] = useState<number | null>(null)
    const [activeTab, setActiveTab] = useState("mission")

    // The personnel id is in the token (set at login) for responders.
    useEffect(() => {
        if (currentUser?.personnel_id) setPersonnelId(currentUser.personnel_id)
    }, [currentUser?.personnel_id])

    // Start location pulse with actual PERSONNEL ID
    useResponderLocation(personnelId, !!personnelId)

    const renderView = () => {
        switch (activeTab) {
            case "mission":
                return <MissionView />
            case "incidents":
                return <IncidentsView />
            case "comms":
                return <CommsView />
            case "team":
                return <TeamView />
            case "profile":
                return <ProfileView />
            default:
                return <MissionView />
        }
    }

    if (!currentUser) {
        return (
            <div className="min-h-screen bg-background flex items-center justify-center">
                <div className="text-center">
                    <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary mx-auto mb-4"></div>
                    <p className="text-muted-foreground">Loading...</p>
                </div>
            </div>
        )
    }

    return (
        <div className="min-h-screen bg-background text-foreground w-full">
            {/* Mobile viewport container - responsive for all screen sizes */}
            <div className="flex flex-col h-screen w-full bg-background overflow-hidden max-w-[430px] mx-auto px-2">
                <ConnectivityBanner />
                {/* Main content area */}
                <div className="flex-1 overflow-hidden">
                    {renderView()}
                </div>

                {/* Bottom Navigation */}
                <BottomNav activeTab={activeTab} onTabChange={setActiveTab} mode="responder" />
            </div>
        </div>
    )
}
