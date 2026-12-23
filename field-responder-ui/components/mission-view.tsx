"use client"

import { useState, useEffect } from "react"
import MapSection from "@/components/map-section"
import MissionHeader from "@/components/mission-header"
import MissionBriefing from "@/components/mission-briefing"
import StatusBar from "@/components/status-bar"
import ActionButtons from "@/components/action-buttons"
import { assignmentsAPI, incidentsAPI, personnelAPI } from "@/lib/api"
import { getSession } from "@/lib/auth"
import { useWebSocket } from "@/hooks/use-websocket"
import { useToast } from "@/hooks/use-toast"
import { Check, Loader2, X } from "lucide-react"

export default function MissionView() {
    const [activeIncident, setActiveIncident] = useState<any>(null)
    const [loading, setLoading] = useState(true)
    const [status, setStatus] = useState<"en-route" | "arrived" | "complete">("en-route")
    const [checklist, setChecklist] = useState({
        staging: false,
        assessment: false,
        resources: false,
        victims: false,
    })
    const [missionExpanded, setMissionExpanded] = useState(false)
    const [currentUser, setCurrentUser] = useState<any>(null)
    const [personnelId, setPersonnelId] = useState<number | null>(null)
    const [assignment, setAssignment] = useState<any>(null)
    const [acting, setActing] = useState(false)
    const { toast } = useToast()

    const { on, off, isConnected } = useWebSocket({
        autoConnect: true,
        onConnect: () => console.log('MissionView connected to WebSocket'),
    })

    // Load current user from localStorage
    useEffect(() => {
        const user = getSession()?.user
        if (user) setCurrentUser(user)
    }, [])

    const fetchActiveMission = async () => {
        if (!currentUser) {
            setLoading(false)
            return
        }

        try {
            setLoading(true)

            // 1. Get responder status and assignment using USER ID
            const pResponse = await personnelAPI.getByUserId(currentUser.id)
            if (pResponse.success) {
                const person = pResponse.personnel
                setPersonnelId(person.id)
                setAssignment(person.assignment || null)

                // Map backend status to UI status
                if (person.status === 'on-scene') setStatus('arrived')
                else if (person.status === 'en-route') setStatus('en-route')
                else if (person.status === 'responding') setStatus('en-route') // Default to en-route for starting

                if (person.assigned_incident_id) {
                    const iResponse = await incidentsAPI.getById(person.assigned_incident_id)
                    if (iResponse.success) {
                        setActiveIncident(iResponse.incident)
                    }
                } else {
                    setActiveIncident(null)
                }
            }
        } catch (error: any) {
            // Only log if it's NOT a 404 (404 is expected for new responders without records)
            if (!error.message?.includes('404')) {
                console.error("Error fetching active mission:", error)
            }
            setActiveIncident(null)
        } finally {
            setLoading(false)
        }
    }

    useEffect(() => {
        if (currentUser) {
            fetchActiveMission()
        }
    }, [currentUser])

    useEffect(() => {
        if (!isConnected) return
        const refresh = () => fetchActiveMission()

        const handleIncidentResolved = (data: any) => {
            const isCancelled = data.status === 'cancelled'
            toast({
                title: isCancelled ? "Mission Cancelled by Dispatch" : "Incident Resolved",
                description: data.message || `Incident #${data.incident_id || ''} has been closed by Dispatch. You have returned to available status.`,
                variant: isCancelled ? "destructive" : "default",
            })
            fetchActiveMission()
        }

        const handlePersonnelStatusUpdate = (data: any) => {
            if (data.status === 'available' && (data.user_id === currentUser?.id || data.personnel_id === personnelId)) {
                toast({
                    title: "Returned to Standby",
                    description: data.message || "You are now available for new dispatch missions.",
                })
            }
            fetchActiveMission()
        }

        const handleGeofence = (data: any) => {
            toast({ title: `Entering ${data.zone_type} zone`, description: `${data.zone_name}: proceed with caution.`, variant: "destructive" })
        }
        const handleProximity = (data: any) => {
            toast({ title: "Critical incident nearby", description: `#${data.incident_id} ${data.title} (${data.type})` })
        }
        on('geofence_alert', handleGeofence)
        on('proximity_alert', handleProximity)
        on('assignment_updated', refresh)
        on('incident_updated', refresh)
        on('incident_created', refresh)
        on('personnel_assigned', refresh)
        on('incident_resolved', handleIncidentResolved)
        on('personnel_status_updated', handlePersonnelStatusUpdate)

        return () => {
            off('geofence_alert', handleGeofence)
            off('proximity_alert', handleProximity)
            off('assignment_updated', refresh)
            off('incident_updated', refresh)
            off('incident_created', refresh)
            off('personnel_assigned', refresh)
            off('incident_resolved', handleIncidentResolved)
            off('personnel_status_updated', handlePersonnelStatusUpdate)
        }
    }, [isConnected, on, off, currentUser, personnelId, toast])

    const handleChecklistToggle = (item: string) => {
        if (item in checklist) {
            setChecklist((prev) => ({ ...prev, [item]: !prev[item as keyof typeof checklist] }))
        }
    }

    // Status buttons drive the assignment lifecycle. "Complete" completes the assignment, which
    // sends the incident to dispatcher review instead of freeing the unit for re-dispatch.
    const handleStatusChange = async (newStatus: "en-route" | "arrived" | "complete") => {
        if (!assignment) {
            await fetchActiveMission()
            return
        }
        const action = newStatus === "arrived" ? "on-scene" : newStatus === "complete" ? "complete" : "en-route"
        try {
            setActing(true)
            if (assignment.state === "dispatched" && action !== "en-route") {
                await assignmentsAPI.action(assignment.id, "accept")
            }
            await assignmentsAPI.action(assignment.id, action)
            setStatus(newStatus)
            if (newStatus === "complete") {
                toast({ title: "Mission complete", description: "Dispatch will review and close the incident." })
                setActiveIncident(null)
                setAssignment(null)
            } else {
                fetchActiveMission()
            }
        } catch (error: any) {
            toast({ title: "Could not update status", description: error?.message || "Try again", variant: "destructive" })
        } finally {
            setActing(false)
        }
    }

    const handleAccept = async () => {
        if (!assignment) return
        setActing(true)
        try {
            await assignmentsAPI.action(assignment.id, "accept")
            await fetchActiveMission()
        } finally {
            setActing(false)
        }
    }

    const handleDecline = async () => {
        if (!assignment) return
        const reason = prompt("Why can't you take this mission? (vehicle issue, too far, off shift...)") || "declined"
        setActing(true)
        try {
            await assignmentsAPI.action(assignment.id, "decline", reason)
            toast({ title: "Mission declined", description: "Dispatch has been notified." })
            setActiveIncident(null)
            setAssignment(null)
        } finally {
            setActing(false)
        }
    }

    const handleResolveIncident = async () => {
        if (!activeIncident) return
        
        try {
            const result = await incidentsAPI.resolve(activeIncident.id)
            if (result.success && result.status === 'pending_review') {
                alert("Submitted for supervisor review. Please wait for confirmation.")
                // Update local state to show pending UI
                setActiveIncident((prev: any) => ({ ...prev, status: 'pending_review' }))
            } else if (result.success) {
                // If it was auto-resolved (e.g. low severity or config), clear it
                setActiveIncident(null)
                setStatus('complete')
                alert("Incident Resolved!")
            }
        } catch (error) {
            console.error("Failed to submit resolution:", error)
            alert("Error submitting resolution.")
        }
    }

    if (loading) {
        return (
            <div className="flex h-full items-center justify-center">
                <Loader2 className="w-10 h-10 animate-spin text-primary" />
            </div>
        )
    }

    if (!activeIncident) {
        return (
            <div className="flex h-full flex-col items-center justify-center p-6 text-center">
                <div className="w-20 h-20 bg-muted rounded-full flex items-center justify-center mb-4">
                    <Loader2 className="w-10 h-10 text-muted-foreground" />
                </div>
                <h2 className="text-xl font-bold mb-2">No Active Mission</h2>
                <p className="text-muted-foreground">You don't have any missions assigned right now. Check the incidents tab for new reports.</p>
            </div>
        )
    }

    return (
        <div className="flex flex-col h-full w-full bg-background overflow-hidden font-sans">
            {/* Header with glassmorphism */}
            <div className="flex-shrink-0 z-40">
                <MissionHeader status={status} activeIncident={activeIncident} />
            </div>

            {assignment?.state === "dispatched" && (
                <div className="flex-shrink-0 z-40 mx-2 my-2 rounded-xl border border-amber-500/60 bg-amber-500/10 p-3">
                    <div className="text-sm font-semibold mb-2">New dispatch: incident #{activeIncident.id}. Accept?</div>
                    <div className="flex gap-2">
                        <button disabled={acting} onClick={handleAccept} className="flex-1 flex items-center justify-center gap-1 rounded-lg bg-emerald-600 text-white py-2 text-sm font-medium disabled:opacity-50">
                            <Check className="w-4 h-4" /> Accept
                        </button>
                        <button disabled={acting} onClick={handleDecline} className="flex-1 flex items-center justify-center gap-1 rounded-lg bg-red-600 text-white py-2 text-sm font-medium disabled:opacity-50">
                            <X className="w-4 h-4" /> Decline
                        </button>
                    </div>
                </div>
            )}

            {/* Map section - takes remaining space above bottom sheet */}
            <div className="relative w-full flex-1 overflow-hidden">
                <MapSection activeIncident={activeIncident} />
            </div>

            {/* Mission briefing bottom sheet - positioned at bottom with peek */}
            <MissionBriefing
                isExpanded={missionExpanded}
                onToggle={() => setMissionExpanded(!missionExpanded)}
                // checklist={checklist}
                // onChecklistToggle={handleChecklistToggle}
                incident={activeIncident}
            />

            {/* Status bar with functional buttons */}
            <StatusBar status={status} onStatusChange={handleStatusChange} />

            {/* Action buttons */}
            <ActionButtons
                status={status}
                onStatusChange={handleStatusChange}
                onResolve={handleResolveIncident}
                incidentId={activeIncident?.id}
            />
        </div>
    )
}

