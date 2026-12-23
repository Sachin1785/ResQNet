"""GreedyFallbackAllocator: nearest available unit with role affinity.

Used when the ResQNet module2 stack (torch, scipy, ...) cannot be imported, and as the
`decision_layer='degraded'` allocator for a disconnected mesh cluster. Deterministic and
easy to explain: incidents are served by severity then age; each open agency slot takes the
nearest free unit of that agency within MAX_DISTANCE_KM. A critical incident with no unit of
the right agency gets the nearest unit of any agency.
"""
import math

from dispatch.slots import open_slots, role_to_agency, target_team

MAX_DISTANCE_KM = 50.0
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def haversine_km(lat1, lng1, lat2, lng2):
    if None in (lat1, lng1, lat2, lng2):
        return None
    r = 6371.0
    dlat, dlng = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class GreedyFallbackAllocator:
    name = "greedy-fallback"

    def __init__(self, max_distance_km=MAX_DISTANCE_KM):
        self.max_distance_km = max_distance_km

    def allocate(self, incidents, personnel, excluded_pairs=frozenset()):
        free = [dict(p, agency=p.get("agency", role_to_agency(p.get("role")))) for p in personnel]
        matches = []
        ordered = sorted(incidents, key=lambda i: (SEVERITY_ORDER.get(i.get("severity"), 4), i.get("created_at") or ""))
        for inc in ordered:
            slots = open_slots(target_team(inc.get("type"), inc.get("severity")), inc.get("assigned_agencies", []))
            for agency, count in sorted(slots.items()):
                for _ in range(count):
                    pick = self._nearest(inc, free, excluded_pairs, agency)
                    if pick is None and inc.get("severity") == "critical":
                        pick = self._nearest(inc, free, excluded_pairs, None)
                    if pick is None:
                        continue
                    person, dist = pick
                    free.remove(person)
                    matches.append({
                        "incident": inc,
                        "personnel": person,
                        "score": round(1.0 / (1.0 + dist), 4),
                        "dist_km": round(dist, 3),
                        "round": 0,
                        "marginal_synergy": 0.0,
                        "neural_term": 0.0,
                    })
        return matches

    def _nearest(self, inc, free, excluded, agency):
        best = None
        for p in free:
            if agency is not None and p["agency"] != agency:
                continue
            if (inc["id"], p["id"]) in excluded:
                continue
            d = haversine_km(p.get("lat"), p.get("lng"), inc.get("lat"), inc.get("lng"))
            if d is None:
                d = self.max_distance_km  # unknown position: last resort
            if d > self.max_distance_km:
                continue
            if best is None or d < best[1]:
                best = (p, d)
        return best
