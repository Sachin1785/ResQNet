"""Mobility models for the v2 simulator. Standard library only.

Both models keep node positions in two flat lists (`xs`, `ys`) that the simulator reads every step.
All randomness comes from the `rng` passed in (the simulator's mobility stream), so mobility is the
same for every protocol run with the same seed (common random numbers for paired comparisons).

RandomWaypoint
    Matches ONE's `RandomWaypoint`: start uniform in the area; each leg picks a uniform destination
    in the area and a speed U(speed_min, speed_max); after arriving the node pauses U(pause_min,
    pause_max) seconds (default 0, as in ONE).

MapMovement
    Matches ONE's `ShortestPathMapBasedMovement`: the street graph comes from a WKT file of
    LINESTRING (and MULTILINESTRING) records in metres. Nodes start on a random graph vertex, pick a
    random destination vertex, walk the shortest path (Dijkstra on segment lengths) at a per-leg speed
    U(speed_min, speed_max), then pause U(pause_min, pause_max). Only the largest connected component
    is used. With `one_transform=True` (default) coordinates are put in ONE's frame: ONE mirrors the
    map (y -> -y) and translates it so the minimum corner is (0, 0); we do the same, so positions,
    gateway coordinates and the world size agree with a ONE run on the same .wkt file.

Stationary nodes (e.g. gateways) are given as a dict {node_index: (x, y)} and never move.
"""
import heapq
import math
import re


# --------------------------------------------------------------------------------------------- WKT

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def parse_wkt_lines(text):
    """Return a list of polylines [(x, y), ...] from LINESTRING / MULTILINESTRING records."""
    lines = []
    for m in re.finditer(r"(MULTILINESTRING|LINESTRING)\s*\(((?:[^()]|\([^()]*\))*)\)", text, flags=re.I):
        kind, body = m.group(1).upper(), m.group(2)
        parts = re.findall(r"\(([^()]*)\)", body) if kind == "MULTILINESTRING" else [body]
        for part in parts:
            pts = []
            for pair in part.split(","):
                nums = re.findall(_NUM, pair)
                if len(nums) >= 2:
                    pts.append((float(nums[0]), float(nums[1])))
            if len(pts) >= 2:
                lines.append(pts)
    return lines


class StreetGraph:
    """Undirected street graph built from WKT polylines (vertices = distinct coordinates)."""

    def __init__(self, polylines, one_transform=True):
        if not polylines:
            raise ValueError("map has no LINESTRING records")
        if one_transform:
            max_y = max(y for line in polylines for _, y in line)
            min_x = min(x for line in polylines for x, _ in line)
            polylines = [[(x - min_x, max_y - y) for x, y in line] for line in polylines]
        index = {}
        pts = []
        adj = []

        def vid(p):
            key = (round(p[0], 6), round(p[1], 6))
            i = index.get(key)
            if i is None:
                i = len(pts)
                index[key] = i
                pts.append(key)
                adj.append({})
            return i

        for line in polylines:
            prev = vid(line[0])
            for p in line[1:]:
                cur = vid(p)
                if cur != prev:
                    d = math.dist(pts[prev], pts[cur])
                    adj[prev][cur] = d
                    adj[cur][prev] = d
                prev = cur
        # keep the largest connected component (ONE needs a connected map too)
        seen = [False] * len(pts)
        best = []
        for s in range(len(pts)):
            if seen[s]:
                continue
            comp, stack = [], [s]
            seen[s] = True
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in adj[u]:
                    if not seen[v]:
                        seen[v] = True
                        stack.append(v)
            if len(comp) > len(best):
                best = comp
        keep = sorted(best)
        remap = {old: new for new, old in enumerate(keep)}
        self.points = [pts[i] for i in keep]
        self.adj = [{remap[v]: d for v, d in adj[i].items() if v in remap} for i in keep]
        self.dropped_vertices = len(pts) - len(keep)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        self.min_x, self.max_x, self.min_y, self.max_y = min(xs), max(xs), min(ys), max(ys)
        self.edges = [(u, v) for u in range(len(self.adj)) for v in self.adj[u] if u < v]

    @classmethod
    def from_file(cls, path, one_transform=True):
        with open(path, encoding="utf-8") as f:
            return cls(parse_wkt_lines(f.read()), one_transform=one_transform)

    @property
    def width(self):
        return self.max_x

    @property
    def height(self):
        return self.max_y

    def nearest_vertex(self, x, y):
        return min(range(len(self.points)), key=lambda i: (self.points[i][0] - x) ** 2 + (self.points[i][1] - y) ** 2)

    def shortest_path(self, src, dst):
        """Vertex ids from src to dst inclusive (Dijkstra; ties broken by vertex id, deterministic)."""
        if src == dst:
            return [src]
        dist = {src: 0.0}
        prev = {}
        heap = [(0.0, src)]
        while heap:
            d, u = heapq.heappop(heap)
            if u == dst:
                break
            if d > dist.get(u, math.inf):
                continue
            for v, w in self.adj[u].items():
                nd = d + w
                if nd < dist.get(v, math.inf):
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(heap, (nd, v))
        if dst not in prev:
            return [src]
        path = [dst]
        while path[-1] != src:
            path.append(prev[path[-1]])
        path.reverse()
        return path

    def distance_to_graph(self, x, y):
        """Distance from (x, y) to the nearest edge segment (used by tests)."""
        best = math.inf
        for u, v in self.edges:
            (ax, ay), (bx, by) = self.points[u], self.points[v]
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L2))
            best = min(best, math.hypot(x - (ax + t * dx), y - (ay + t * dy)))
        return best


# ---------------------------------------------------------------------------------------- models

class RandomWaypoint:
    def __init__(self, n, width, height, speed, pause, rng, stationary=None):
        self.n, self.width, self.height = n, width, height
        self.speed_min, self.speed_max = speed
        self.pause_min, self.pause_max = pause
        self.rng = rng
        self.stationary = dict(stationary or {})
        self.xs = [0.0] * n
        self.ys = [0.0] * n
        self.tx = [0.0] * n
        self.ty = [0.0] * n
        self.v = [0.0] * n
        self.wait = [0.0] * n
        for i in range(n):
            if i in self.stationary:
                self.xs[i], self.ys[i] = self.stationary[i]
                continue
            self.xs[i], self.ys[i] = rng.uniform(0, width), rng.uniform(0, height)
            self._new_leg(i)

    def _new_leg(self, i):
        self.tx[i], self.ty[i] = self.rng.uniform(0, self.width), self.rng.uniform(0, self.height)
        self.v[i] = self.rng.uniform(self.speed_min, self.speed_max)

    def step(self, dt=1.0):
        xs, ys, tx, ty, v, wait = self.xs, self.ys, self.tx, self.ty, self.v, self.wait
        for i in range(self.n):
            if i in self.stationary:
                continue
            budget = dt
            if wait[i] > 0:
                used = min(wait[i], budget)
                wait[i] -= used
                budget -= used
                if wait[i] > 0:
                    continue
                self._new_leg(i)
            if budget <= 0:
                continue
            dx, dy = tx[i] - xs[i], ty[i] - ys[i]
            d = math.hypot(dx, dy)
            step = v[i] * budget
            if d <= step:
                xs[i], ys[i] = tx[i], ty[i]
                p = self.rng.uniform(self.pause_min, self.pause_max) if self.pause_max > 0 else 0.0
                if p > 0:
                    wait[i] = p
                else:
                    self._new_leg(i)
            else:
                xs[i] += step * dx / d
                ys[i] += step * dy / d


class MapMovement:
    def __init__(self, n, graph, speed, pause, rng, stationary=None):
        self.n, self.g = n, graph
        self.width, self.height = graph.width, graph.height
        self.speed_min, self.speed_max = speed
        self.pause_min, self.pause_max = pause
        self.rng = rng
        self.stationary = {}
        self.xs = [0.0] * n
        self.ys = [0.0] * n
        self.path = [[] for _ in range(n)]   # remaining waypoints (vertex ids), next first
        self.at = [0] * n                     # last vertex reached
        self.v = [0.0] * n
        self.wait = [0.0] * n
        nv = len(graph.points)
        for i in range(n):
            if stationary and i in stationary:
                sx, sy = stationary[i]
                vtx = graph.nearest_vertex(sx, sy)
                self.stationary[i] = graph.points[vtx]
                self.xs[i], self.ys[i] = graph.points[vtx]
                continue
            vtx = rng.randrange(nv)
            self.at[i] = vtx
            self.xs[i], self.ys[i] = graph.points[vtx]
            self._new_leg(i)

    def _new_leg(self, i):
        dst = self.rng.randrange(len(self.g.points))
        self.path[i] = self.g.shortest_path(self.at[i], dst)[1:]
        self.v[i] = self.rng.uniform(self.speed_min, self.speed_max)

    def step(self, dt=1.0):
        pts = self.g.points
        for i in range(self.n):
            if i in self.stationary:
                continue
            budget = dt
            if self.wait[i] > 0:
                used = min(self.wait[i], budget)
                self.wait[i] -= used
                budget -= used
                if self.wait[i] > 0:
                    continue
                self._new_leg(i)
            remaining = self.v[i] * budget
            path = self.path[i]
            while remaining > 1e-12:
                if not path:
                    p = self.rng.uniform(self.pause_min, self.pause_max) if self.pause_max > 0 else 0.0
                    if p > 0:
                        self.wait[i] = p
                        break
                    self._new_leg(i)
                    path = self.path[i]
                    if not path:  # destination == current vertex; try again next second
                        break
                    continue
                nx, ny = pts[path[0]]
                d = math.hypot(nx - self.xs[i], ny - self.ys[i])
                if d <= remaining:
                    self.xs[i], self.ys[i] = nx, ny
                    self.at[i] = path.pop(0)
                    remaining -= d
                else:
                    f = remaining / d
                    self.xs[i] += (nx - self.xs[i]) * f
                    self.ys[i] += (ny - self.ys[i]) * f
                    remaining = 0.0
