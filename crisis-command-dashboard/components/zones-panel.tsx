"use client"

import { Crosshair, Flame, MapPinned, Trash2 } from "lucide-react"

export interface Zone {
  id: number
  name: string
  lat: number
  lng: number
  radius: number
  zone_type: string
}

/**
 * Geofence management. "Draw zone" arms the map: the next click sets the centre, then the
 * dispatcher picks a radius and type. Responders get a `geofence_alert` from the server the
 * moment their GPS enters a zone; dispatch gets the same alert.
 */
export default function ZonesPanel({
  zones,
  drawing,
  onStartDraw,
  onDelete,
  showHeatmap,
  onToggleHeatmap,
}: {
  zones: Zone[]
  drawing: boolean
  onStartDraw: () => void
  onDelete: (id: number) => void
  showHeatmap: boolean
  onToggleHeatmap: () => void
}) {
  return (
    <div className="h-full overflow-y-auto p-3 space-y-3 text-sm">
      <div className="flex items-center gap-2 font-semibold">
        <MapPinned className="w-4 h-4 text-primary" /> Zones & layers
      </div>
      <button
        onClick={onStartDraw}
        className={`w-full flex items-center justify-center gap-2 rounded-lg py-2 text-xs font-medium ${drawing ? "bg-amber-600 text-white animate-pulse" : "bg-primary text-primary-foreground"}`}
      >
        <Crosshair className="w-4 h-4" /> {drawing ? "Click the map to place the zone centre…" : "Draw geofence zone"}
      </button>
      <button
        onClick={onToggleHeatmap}
        className={`w-full flex items-center justify-center gap-2 rounded-lg py-2 text-xs font-medium border ${showHeatmap ? "border-orange-500 text-orange-500" : "border-border text-muted-foreground"}`}
      >
        <Flame className="w-4 h-4" /> {showHeatmap ? "Hide" : "Show"} incident heatmap (30 days)
      </button>
      <div className="text-xs text-muted-foreground">{zones.length} active zone(s)</div>
      {zones.map((z) => (
        <div key={z.id} className="flex items-center justify-between rounded-lg border border-border px-3 py-2">
          <div>
            <div className="text-xs font-semibold">{z.name}</div>
            <div className="text-[11px] text-muted-foreground">
              {z.zone_type} • {Math.round(z.radius)} m • {z.lat.toFixed(4)}, {z.lng.toFixed(4)}
            </div>
          </div>
          <button onClick={() => onDelete(z.id)} className="p-1.5 rounded hover:bg-muted" title="Deactivate zone">
            <Trash2 className="w-4 h-4 text-destructive" />
          </button>
        </div>
      ))}
    </div>
  )
}
