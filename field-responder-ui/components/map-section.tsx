"use client"

import { useEffect, useRef, useState } from "react"
import { Clock, Compass, Navigation, WifiOff } from "lucide-react"
import {
  TILE_ATTRIBUTION,
  TILE_URL,
  bearingDeg,
  compass,
  fetchRoute,
  haversineKm,
  prefetchTilesAround,
} from "@/lib/offline-map"

interface MapSectionProps {
  activeIncident?: any
}

const AVG_URBAN_KMH = 25 // used for the ETA estimate when no road route is available

/**
 * Responder navigation map. Road route from OSRM when reachable; otherwise a straight line with
 * distance and compass bearing, so the screen stays useful with no routing server or no network.
 * Tiles around the incident are prefetched into the service-worker cache.
 */
export default function MapSection({ activeIncident }: MapSectionProps) {
  const mapContainer = useRef<HTMLDivElement>(null)
  const map = useRef<any>(null)
  const [userLocation, setUserLocation] = useState<{ lat: number; lng: number } | null>(null)
  const [gpsError, setGpsError] = useState(false)
  const [routeInfo, setRouteInfo] = useState({ distance: "---", duration: "---", bearing: "", fallback: false })

  const dest = activeIncident?.lat != null ? { lat: Number(activeIncident.lat), lng: Number(activeIncident.lng) } : null

  useEffect(() => {
    if (!navigator.geolocation) {
      setGpsError(true)
      return
    }
    const id = navigator.geolocation.watchPosition(
      (p) => {
        setGpsError(false)
        setUserLocation({ lat: p.coords.latitude, lng: p.coords.longitude })
      },
      () => setGpsError(true),
      { enableHighAccuracy: true, maximumAge: 10_000 },
    )
    return () => navigator.geolocation.clearWatch(id)
  }, [])

  useEffect(() => {
    if (dest) prefetchTilesAround(dest.lat, dest.lng)
  }, [dest?.lat, dest?.lng]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!mapContainer.current || !dest) return
    let cancelled = false
    const start = userLocation

    const init = async () => {
      const L = (await import("leaflet")).default
      await import("leaflet/dist/leaflet.css")
      if (cancelled || !mapContainer.current) return
      if (map.current) {
        map.current.remove()
        map.current = null
      }
      const m = L.map(mapContainer.current).setView(start ? [(start.lat + dest.lat) / 2, (start.lng + dest.lng) / 2] : [dest.lat, dest.lng], 14)
      map.current = m
      L.tileLayer(TILE_URL, { attribution: TILE_ATTRIBUTION, maxZoom: 19 }).addTo(m)

      const endIcon = L.divIcon({
        html: '<div style="width:22px;height:22px;border-radius:50%;background:#ff3b30;border:3px solid white;box-shadow:0 0 8px rgba(0,0,0,.4)"></div>',
        className: "",
        iconSize: [22, 22],
        iconAnchor: [11, 11],
      })
      L.marker([dest.lat, dest.lng], { icon: endIcon })
        .addTo(m)
        .bindPopup(`<strong>Incident site</strong><br/>${activeIncident?.type || "Emergency"} - ${activeIncident?.location_name || ""}`)
      if (!start) return

      const startIcon = L.divIcon({
        html: '<div style="width:18px;height:18px;border-radius:50%;background:#007aff;border:3px solid white;box-shadow:0 0 6px rgba(0,0,0,.4)"></div>',
        className: "",
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      })
      L.marker([start.lat, start.lng], { icon: startIcon }).addTo(m).bindPopup("<strong>You</strong>")

      const route = await fetchRoute(start, dest)
      if (cancelled) return
      const straightKm = haversineKm(start, dest)
      const fmtKm = (km: number) => (km < 1 ? `${Math.round(km * 1000)}m` : `${km.toFixed(1)}km`)
      const fmtMin = (min: number) => (min < 60 ? `${Math.ceil(min)}min` : `${Math.floor(min / 60)}h ${Math.ceil(min % 60)}min`)
      if (route) {
        const line = L.polyline(route.coords, { color: "#007aff", weight: 6, opacity: 0.9 }).addTo(m)
        m.fitBounds(line.getBounds(), { padding: [40, 40] })
        setRouteInfo({ distance: fmtKm(route.distanceKm), duration: fmtMin(route.durationMin), bearing: "", fallback: false })
      } else {
        const line = L.polyline([[start.lat, start.lng], [dest.lat, dest.lng]], { color: "#f59e0b", weight: 4, dashArray: "8 8" }).addTo(m)
        m.fitBounds(line.getBounds(), { padding: [40, 40] })
        const deg = bearingDeg(start, dest)
        setRouteInfo({
          distance: fmtKm(straightKm),
          duration: `~${fmtMin((straightKm * 1.4 * 60) / AVG_URBAN_KMH)}`,
          bearing: `${Math.round(deg)}° ${compass(deg)}`,
          fallback: true,
        })
      }
    }
    init()
    return () => {
      cancelled = true
    }
    // Re-route when the incident changes or the unit has moved meaningfully.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dest?.lat, dest?.lng, userLocation ? Math.round(userLocation.lat * 500) : null, userLocation ? Math.round(userLocation.lng * 500) : null])

  useEffect(
    () => () => {
      if (map.current) {
        map.current.remove()
        map.current = null
      }
    },
    [],
  )

  return (
    <div className="w-full h-full relative z-0">
      <div ref={mapContainer} className="w-full h-full" />
      <div className="absolute top-3 right-3 z-[1000] flex flex-col gap-2">
        <div className="glass-strong rounded-xl px-3 py-2 shadow-apple-lg border border-border/50 min-w-[100px]">
          <div className="flex items-center gap-1.5 mb-0.5">
            <Navigation className="w-3.5 h-3.5 text-primary" />
            <span className="text-[9px] font-semibold text-muted-foreground uppercase tracking-wide">
              {routeInfo.fallback ? "Straight line" : "Distance"}
            </span>
          </div>
          <div className="text-xl font-bold text-foreground">{routeInfo.distance}</div>
        </div>
        <div className="glass-strong rounded-xl px-3 py-2 shadow-apple-lg border border-border/50 min-w-[100px]">
          <div className="flex items-center gap-1.5 mb-0.5">
            <Clock className="w-3.5 h-3.5 text-success" />
            <span className="text-[9px] font-semibold text-muted-foreground uppercase tracking-wide">ETA</span>
          </div>
          <div className="text-xl font-bold text-success">{routeInfo.duration}</div>
        </div>
        {routeInfo.bearing && (
          <div className="glass-strong rounded-xl px-3 py-2 shadow-apple-lg border border-amber-500/50 min-w-[100px]">
            <div className="flex items-center gap-1.5 mb-0.5">
              <Compass className="w-3.5 h-3.5 text-amber-500" />
              <span className="text-[9px] font-semibold text-muted-foreground uppercase tracking-wide">Heading</span>
            </div>
            <div className="text-lg font-bold">{routeInfo.bearing}</div>
          </div>
        )}
      </div>
      {(gpsError || routeInfo.fallback) && (
        <div className="absolute bottom-3 left-3 right-3 z-[1000] rounded-lg bg-amber-600/90 text-white text-xs px-3 py-2 flex items-center gap-2">
          <WifiOff className="w-4 h-4" />
          {gpsError ? "GPS unavailable: showing the incident only." : "Routing server unreachable: straight-line guidance."}
        </div>
      )}
    </div>
  )
}
