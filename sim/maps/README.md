# sim/maps

Street maps shared by the Python mesh simulator (`sim/mesh`) and the ONE simulator
(`sos-mesh-research/one`). Format: one WKT `LINESTRING (x y, x y, ...)` per street segment, in metres,
the format ONE's `MapBasedMovement` reads.

| File | What | How it is made |
|---|---|---|
| `test_grid.wkt` | 5 x 5 grid of 100 m blocks (400 m x 400 m) plus one diagonal; used by the tests | hand-made, committed |
| `mumbai.wkt` (+ `mumbai.wkt.json`) | OSM walking network, ~2.0 km x 2.0 km around Dharavi / Sion, Mumbai | `uv run --with osmnx python sim/maps/build_osm_wkt.py` on the test machine (needs internet); not committed until built |

Default bbox (west, south, east, north): `72.8435, 19.0310, 72.8625, 19.0490`. Change it with
`--bbox W S E N`. The sidecar JSON records the bbox, osmnx version, CRS, segment count and extent.

Coordinates: written in UTM metres translated to a (0, 0) minimum, y up. ONE mirrors the y axis and
translates the map to (0, 0) when it loads it; `sim/mesh/mobility.py` does exactly the same, so a
position in the Python simulator is the same position in ONE. Only the largest connected component
is used by the Python loader (ONE also needs a connected map).

ONE settings for the map:

```
MapBasedMovement.nrofMapFiles = 1
MapBasedMovement.mapFile1 = <repo>/sim/maps/mumbai.wkt
MovementModel.worldSize = <printed by build_osm_wkt.py>
Group.movementModel = ShortestPathMapBasedMovement
```
