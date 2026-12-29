"""Export an OpenStreetMap walking network to a WKT street map for the mesh simulators.

    uv run --with osmnx python sim/maps/build_osm_wkt.py                       # default Mumbai patch
    uv run --with osmnx python sim/maps/build_osm_wkt.py --bbox 72.8435 19.0310 72.8625 19.0490 \
        --out sim/maps/mumbai.wkt

Needs network access (Overpass API) and osmnx (1.x or 2.x). Writes one `LINESTRING (x y, ...)` per
street segment, in metres (UTM projection chosen by osmnx), translated so the minimum corner is
(0, 0) and rounded to 0.01 m, so shared vertices are written identically and ONE joins them.
This is the format ONE's `MapBasedMovement` reads; both simulators read the same file:

  * ONE:    MapBasedMovement.nrofMapFiles = 1, MapBasedMovement.mapFile1 = <path>/mumbai.wkt
            ONE mirrors the y axis and translates the map to (0, 0) when it loads it.
  * Python: Config(mobility="map", map_file="sim/maps/mumbai.wkt"); sim/mesh/mobility.py applies
            the same mirror and translation, so coordinates agree with ONE's.

Default bbox (west, south, east, north) = (72.8435, 19.0310, 72.8625, 19.0490): about 2.0 km x 2.0 km
around Dharavi and Sion, Mumbai, one of the densest neighbourhoods in the city, with narrow lanes.
Change it with --bbox. The script prints the map extent; set ONE's MovementModel.worldSize to at
least that (rounded up).

A sidecar `<out>.json` records the bbox, osmnx version, network type, the number of segments and
the extent, for the paper's reproducibility appendix.
"""
import argparse
import json
import os

DEFAULT_BBOX = (72.8435, 19.0310, 72.8625, 19.0490)   # west, south, east, north (degrees)


def fetch_graph(ox, bbox, network_type):
    west, south, east, north = bbox
    major = int(str(getattr(ox, "__version__", "2")).split(".")[0])
    if major >= 2:  # osmnx 2.x: bbox=(left, bottom, right, top)
        return ox.graph_from_bbox(bbox=(west, south, east, north), network_type=network_type, simplify=True)
    # osmnx 1.x: positional north, south, east, west (1.9's bbox= keyword uses that order too)
    return ox.graph_from_bbox(north, south, east, west, network_type=network_type, simplify=True)


def to_undirected(ox, G):
    if hasattr(ox, "convert") and hasattr(ox.convert, "to_undirected"):
        return ox.convert.to_undirected(G)
    return ox.get_undirected(G)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bbox", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"), default=DEFAULT_BBOX)
    ap.add_argument("--network-type", default="walk", help="osmnx network type (walk, drive, all, ...)")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "mumbai.wkt"))
    a = ap.parse_args(argv)

    import osmnx as ox  # imported here so --help works without osmnx

    G = fetch_graph(ox, a.bbox, a.network_type)
    G = ox.project_graph(G)                      # metres (UTM)
    G = to_undirected(ox, G)
    edges = ox.graph_to_gdfs(G, nodes=False, fill_edge_geometry=True)
    lines = []
    for geom in edges.geometry:
        if geom is None or geom.is_empty:
            continue
        parts = list(geom.geoms) if geom.geom_type == "MultiLineString" else [geom]
        for part in parts:
            coords = list(part.coords)
            if len(coords) >= 2:
                lines.append(coords)
    if not lines:
        raise SystemExit("no streets in this bbox")
    min_x = min(x for line in lines for x, *_ in line)
    min_y = min(y for line in lines for _, y, *_ in line)
    seen = set()
    out_lines = []
    max_x = max_y = 0.0
    for line in lines:
        pts = [(round(x - min_x, 2), round(y - min_y, 2)) for x, y, *_ in line]
        key = tuple(pts)
        if key in seen or tuple(reversed(pts)) in seen:
            continue
        seen.add(key)
        max_x = max(max_x, max(x for x, _ in pts))
        max_y = max(max_y, max(y for _, y in pts))
        out_lines.append("LINESTRING (" + ", ".join(f"{x:.2f} {y:.2f}" for x, y in pts) + ")")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out_lines) + "\n")
    meta = {"bbox_west_south_east_north": list(a.bbox), "network_type": a.network_type,
            "osmnx_version": getattr(ox, "__version__", "unknown"), "crs": str(G.graph.get("crs")),
            "segments": len(out_lines), "extent_m": [max_x, max_y],
            "note": "coordinates translated to min (0, 0), y up (UTM northing); loaders mirror y like ONE"}
    with open(a.out + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    print(f"wrote {a.out}: {len(out_lines)} segments, extent {max_x:.0f} m x {max_y:.0f} m")
    print(f"ONE: MovementModel.worldSize = {int(max_x) + 1}, {int(max_y) + 1}")


if __name__ == "__main__":
    main()
