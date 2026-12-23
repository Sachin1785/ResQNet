// Helpers for working without the network: tile prefetch around an incident, and a straight-line
// route when the routing server (OSRM) is unreachable.

export const TILE_URL = process.env.NEXT_PUBLIC_TILE_URL || "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
export const TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors (ODbL)'
export const OSRM_URL = process.env.NEXT_PUBLIC_OSRM_URL || "https://router.project-osrm.org/route/v1"

function lng2tile(lng: number, z: number) {
  return Math.floor(((lng + 180) / 360) * 2 ** z)
}

function lat2tile(lat: number, z: number) {
  const r = (lat * Math.PI) / 180
  return Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * 2 ** z)
}

/** Tile URLs covering ~`radiusKm` around a point for zooms 12-16. */
export function tileUrlsAround(lat: number, lng: number, radiusKm = 2, zooms = [12, 13, 14, 15, 16]) {
  const dLat = radiusKm / 111
  const dLng = radiusKm / (111 * Math.cos((lat * Math.PI) / 180))
  const urls: string[] = []
  const subs = ["a", "b", "c"]
  for (const z of zooms) {
    const x0 = lng2tile(lng - dLng, z)
    const x1 = lng2tile(lng + dLng, z)
    const y0 = lat2tile(lat + dLat, z)
    const y1 = lat2tile(lat - dLat, z)
    for (let x = x0; x <= x1; x++)
      for (let y = y0; y <= y1; y++)
        urls.push(TILE_URL.replace("{s}", subs[(x + y) % 3]).replace("{z}", String(z)).replace("{x}", String(x)).replace("{y}", String(y)))
  }
  return urls
}

/** Ask the service worker to cache the map around the assigned incident. */
export function prefetchTilesAround(lat: number, lng: number) {
  if (typeof navigator === "undefined" || !navigator.serviceWorker?.controller) return
  navigator.serviceWorker.controller.postMessage({ type: "cache-tiles", urls: tileUrlsAround(lat, lng) })
}

export function haversineKm(a: { lat: number; lng: number }, b: { lat: number; lng: number }) {
  const R = 6371
  const dLat = ((b.lat - a.lat) * Math.PI) / 180
  const dLng = ((b.lng - a.lng) * Math.PI) / 180
  const h = Math.sin(dLat / 2) ** 2 + Math.cos((a.lat * Math.PI) / 180) * Math.cos((b.lat * Math.PI) / 180) * Math.sin(dLng / 2) ** 2
  return 2 * R * Math.asin(Math.sqrt(h))
}

export function bearingDeg(a: { lat: number; lng: number }, b: { lat: number; lng: number }) {
  const φ1 = (a.lat * Math.PI) / 180
  const φ2 = (b.lat * Math.PI) / 180
  const Δλ = ((b.lng - a.lng) * Math.PI) / 180
  const y = Math.sin(Δλ) * Math.cos(φ2)
  const x = Math.cos(φ1) * Math.sin(φ2) - Math.sin(φ1) * Math.cos(φ2) * Math.cos(Δλ)
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360
}

export function compass(deg: number) {
  return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(deg / 45) % 8]
}

/** Try OSRM; on failure return null so callers draw a straight line with distance + bearing. */
export async function fetchRoute(from: { lat: number; lng: number }, to: { lat: number; lng: number }) {
  try {
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 5000)
    const res = await fetch(`${OSRM_URL}/driving/${from.lng},${from.lat};${to.lng},${to.lat}?overview=full&geometries=geojson`, {
      signal: ctrl.signal,
    })
    clearTimeout(t)
    if (!res.ok) return null
    const data = await res.json()
    const r = data.routes?.[0]
    if (!r) return null
    return {
      coords: (r.geometry.coordinates as [number, number][]).map(([lng, lat]) => [lat, lng] as [number, number]),
      distanceKm: r.distance / 1000,
      durationMin: r.duration / 60,
    }
  } catch {
    return null
  }
}
