# sim/mesh: SOS mesh simulator (protocol v2)

Discrete-time delay-tolerant-network simulator for the ResQNet SOS mesh: phones carry SOS bundles
over Bluetooth until one reaches a "gateway" phone with internet. It implements
[docs/SOS_MESH_PROTOCOL_V2.md](../../docs/SOS_MESH_PROTOCOL_V2.md) (the normative spec, shared with the
Kotlin library `sos-mesh-app/mesh-core` and the ONE router) and seven comparison protocols, and writes
the long-format results the paper analysis reads.

No result numbers are quoted here; v2 results are pending (see GUIDE.md). The v1 numbers in
`results/RESULTS.md` came from a simulator with a known bias (see "Reproducing the v1 numbers").

## Files

| File | What | Dependencies |
|---|---|---|
| `constants.py` | spec section 2 and 7 constants, same names as the spec | stdlib |
| `simulator.py` | world, contacts, store, ACKs, wake schedule, energy, metrics (`Config`, `Simulation`) | stdlib |
| `protocols.py` | the 8 forwarding protocols as pluggable classes | stdlib |
| `mobility.py` | random waypoint, WKT street-graph shortest-path movement | stdlib |
| `experiments.py` | experiment JSON schema, expansion into runs, config hashes, field-param merge | stdlib |
| `run_experiments.py` | parallel, resumable runner; `--legacy` v1 summary | stdlib |
| `configs/*.json` | one file per experiment | |
| `analyze.py` | summaries, bootstrap CIs, Wilcoxon + Holm vs `resqnet`, LaTeX tables, PDF figures | research env |
| `analyze_field_logs.py` | phone CSV logs (spec 9) to spec 7 metrics, distributions and `field_params.json` | stdlib (`--plots`: matplotlib) |
| `legacy_v1.py` | frozen copy of the v1 simulator (do not edit) | stdlib |
| `test_simulator.py` | tests (CI) | stdlib + pytest |
| `../maps/` | `build_osm_wkt.py` (osmnx), `test_grid.wkt`; `mumbai.wkt` is built on the test machine | |

## Model

**World.** `n_nodes` phones in a `width` x `height` m area (or on a street map). Nodes
`0 .. n_gateways-1` are gateways: stationary by default (at `gateway_positions`, else uniform random or a
random map vertex), optionally mobile (`gateway_mobility: "mobile"`); powered by default (no battery
drain); gateway score fixed at 1.0. One step is 1 s.

**Mobility.** `rwp`: ONE's RandomWaypoint (uniform start and destination, speed U(0.5, 1.6) m/s drawn per
leg, pause U(`pause`), default 0). `map`: ONE's ShortestPathMapBasedMovement on a WKT street graph
(`sim/maps/*.wkt`): random start vertex, random destination vertex, Dijkstra path, per-leg speed, pause.
Coordinates are put in ONE's frame (y mirrored, min corner at 0, 0) so both simulators agree. Only the
largest connected component of the map is used.

**Radio and contacts.** Unit disc of radius `ble_range`; neighbour search with a spatial hash (cell =
range), so a step costs O(N + pairs). A contact starts when two alive nodes come within range and ends
when they leave it; its start time is kept (for `BURST_CONTACT_S` and contact durations). Bundles move
only in seconds when both nodes are awake (spec 4.7). Each link carries at most `link_capacity` bundles
per second (default 1, shared by the two directions, alternating; fractional values accumulate, an idle
second is not banked), and optionally each node at most `node_capacity` bundles per second. `0` = no limit.

**Contact procedure (spec 4.2).** At the first second of a contact in which both are awake: Hello, ACK
merge (each side takes the other's `ACK_EXCHANGE_MAX` = 256 most recent delivered ids, deletes those
bundles, keeps at most `ACK_CACHE` ids), gateway-score update (spec 4.1; both sides from the other's
pre-contact value). Later in the contact the ACK merge is repeated whenever either side learnt new
delivered ids. Each second the senders re-plan (so a P2 becomes eligible once the contact reaches
`BURST_CONTACT_S`), but a bundle already sent to that peer in this contact is never sent again and a
forwarding probability is drawn at most once per bundle per contact.

**Shared rules (every protocol).** A gateway peer receives every bundle it lacks, regardless of TTL,
copies, probability or role (this wins over every other rule, including LOW_BATTERY), and uploads it at
once (delivery; the gateway adds the id to its delivered set; the sender keeps its copies until the ACK
reaches it). To a non-gateway peer nothing is sent that the peer holds or knows delivered, that has
expired (`now - created_at >= LIFETIME_S`) or that has `hop_count >= ttl`; then the protocol decides. The
receiver increments `hop_count` and stores `copies = max(1, copies_given)`. A full receiver applies the
protocol's buffer policy; a refused transfer still costs TX/RX energy and the sender keeps its copies.
Expired bundles are purged every `purge_interval_s` (10 s) and before any eviction decision.

**Energy, battery, death (spec 7).** TX 1.0, RX 0.4, awake 0.02/s, asleep 0.002/s energy units. Initial
battery U(0.2, 1.0) x `battery_scale`; battery falls by energy / `BATTERY_CAPACITY` (400). A node at 0 is
dead: no radio, its store is lost (`drops_dead`). `LOW_BATTERY` role iff battery < `BATTERY_RELAY_MIN`
(non-gateways), re-evaluated every second; it only matters for `resqnet` with `battery_roles` on.

**Traffic.** `n_messages` bundles at uniform integer times in `gen_window` x `duration` (default first
half), origin uniform among non-gateways, priority drawn from `priority_mix` (or `p0_fraction`: P0 share,
the rest 60/40 P1/P2). A message whose origin is already dead counts as created and lost (`origin_dead`).

**Randomness.** One `random.Random(seed)` per run; it seeds four child streams in a fixed order (initial
state, mobility, traffic, protocol). Mobility, traffic, initial batteries and wake phases therefore depend
only on the seed, not on the protocol (common random numbers), which is what the paired tests assume.
No global `random` is used.

**Fairness.** The global delivery record (`DeliveryLedger`) is used only for metrics. Protocols see only
node-local state (store, delivered ids learnt through ACKs, gateway score, battery, neighbour count). A
test checks this structurally: no reference to the ledger in `protocols.py`, the only read in the core is
behind `legacy_oracle`, and the read counter stays 0 for every protocol.

## Protocols (spec section 6)

| Name | Forwarding to a non-gateway peer | Send order | Full store |
|---|---|---|---|
| `epidemic` | every bundle the peer lacks | oldest first | drop oldest |
| `flood_hop` | epidemic with `ttl = 5` for all priorities | oldest first | drop oldest |
| `spray_wait` | binary spray, L = 8 for all priorities; with 1 copy only to a gateway | oldest first | drop oldest |
| `prophet` | replicate if `g_peer > g_self` (spec 4.1 score as delivery predictability) | oldest first | drop oldest |
| `maxprop` | replicate to every peer | lowest hop count, then oldest | drop highest hop count, then oldest |
| `direct` | never (gateways only) | oldest first | drop oldest |
| `gossip_v1` | v1: probability `base * min(1, 3/neighbours) * (0.3 + 0.7 peer_battery)`, redrawn every second; P2 only after 30 s of contact | P0 first | drop oldest |
| `resqnet` | spec 4.3-4.5: battery roles, burst rule, spray with probability, focus hand-over (custody moves) | P0 first, then oldest | priority buffer (spec 4.6) |

Baselines have no battery roles, burst rule, density factor or probability (spec 6 / mesh-core). "Drop
oldest" drops the oldest bundle among the stored ones and the incoming one (an incoming bundle older than
everything stored is refused). Focus hand-over (resqnet): the peer's pre-contact gateway score must be at
least this node's post-update score + `FOCUS_DELTA` (tolerance 1e-9), as in mesh-core.

Extra knob, not in the spec: `priority_aware_baselines=true` gives every baseline except `gossip_v1` the
P0-first order and the priority buffer. The `congestion` experiment runs both versions (`<name>+prio`) so
the paper can show whether the gain comes from more than priority ordering.

### Ablation switches (spec 6.1; `Config.switches`)

| Switch | Off means | Applies to |
|---|---|---|
| `priorities` | every bundle uses P0's TTL, lifetime, copy budget and base probability (the P0 density exemption, burst rule, send order, eviction and wake rule still use the real priority) | resqnet |
| `copy_budget` | no spray/focus; replicate with the probability rule | resqnet |
| `gateway_score` | score not tracked; with one copy left only a gateway gets it | resqnet |
| `priority_buffer` | full store drops the oldest bundle | resqnet |
| `battery_roles` | no LOW_BATTERY role | resqnet |
| `adaptive_density` | density factor fixed at 1 | resqnet |
| `duty_cycle` | always awake | every protocol |
| `acks` | no ACK merge (bundles live until their lifetime) | every protocol |

## Metrics (spec 7; names in `raw.csv`)

Delivery: `created[_p0|_p1|_p2]`, `delivered[...]`, `delivery_ratio[...]`, `duplicate_deliveries`
(gateway receptions after the first; never counted as deliveries). Latency of the first delivery:
`latency_median_s`, `latency_p90_s`, `latency_mean_s` (each also `_p0/_p1/_p2`). `hops_mean[_p0]`.
Cost: `transmissions[_p0]`, `tx_per_delivered` (all transmissions / delivered), `tx_per_delivered_p0`
(P0 transmissions / delivered P0). Energy over non-gateway phones: `energy_mean_per_node`,
`energy_max_per_node`, `energy_per_delivered`. Battery: `battery_mean_end`, `dead_fraction_end`,
`lifetime_10_s`, `lifetime_50_s` (time until 10% / 50% of phones are dead; if not reached the value is
the duration and `lifetime_*_censored` = 1). Buffer: `buffer_occupancy_mean` (bundles, sampled every 60 s
over alive phones), `buffer_occupancy_frac`, `drops_evicted`, `drops_expired`, `drops_rejected_full`,
`drops_dead` (and `_p0` for the first three), `ack_removed`. Other: `origin_dead`, `contacts`,
`contact_duration_mean_s`, `hellos`, `wall_time_s`. Undefined metrics (e.g. latency with no deliveries)
are left out of `raw.csv`, not written as 0.

## Running

All commands from the repository root. The simulator and runner need only Python 3.10+.

```bash
# tests (what CI runs)
uv run --no-project --with pytest python -m pytest -q sim/mesh/test_simulator.py

# list experiments and run counts
python -m sim.mesh.run_experiments --list

# smoke test of the whole pipeline
python -m sim.mesh.run_experiments --experiment smoke
uv run --project research python sim/mesh/analyze.py --experiments smoke

# one experiment / several / everything except smoke
python -m sim.mesh.run_experiments --experiment main --workers 8
python -m sim.mesh.run_experiments -e ablation -e congestion
python -m sim.mesh.run_experiments --all

# the map experiment needs the Mumbai map first (internet + osmnx)
uv run --with osmnx python sim/maps/build_osm_wkt.py
python -m sim.mesh.run_experiments --experiment mobility

# analysis of everything found under results/paper-mesh/python
uv run --project research python sim/mesh/analyze.py

# field logs from phones -> metrics + fitted parameters, then rerun with them
python -m sim.mesh.analyze_field_logs path/to/logs --out results/paper-mesh/field
python -m sim.mesh.run_experiments -e main --field-params results/paper-mesh/field/field_params.json

# exact v1 numbers with the frozen v1 simulator
python -m sim.mesh.run_experiments --legacy
```

Runs are resumable: each run writes `runs/<method>__<config_hash>__s<seed>.json`; rerunning skips
existing shards (`--force` redoes them) and rebuilds `raw.csv` from the shards of the current definition.
`--seeds N` overrides the seed count (e.g. `--seeds 3` for a quick look). `--workers` defaults to CPU
count - 1. Exit code 1 if any run is missing. If `sim/maps/mumbai.wkt` is missing, `mobility` is skipped
with a message.

### Experiments

| Name | Scenario / sweep | Methods | Seeds | Runs |
|---|---|---|---|---|
| `smoke` | 40 phones, 600 x 600 m, 600 s | all 8 | 3 | 24 |
| `main` | default scenario | all 8 | 30 | 240 |
| `ablation` | default scenario | resqnet + 8 switches off | 30 | 270 |
| `ablation_congestion` | congestion scenario | resqnet + 8 switches off | 30 | 270 |
| `n_nodes` | 60, 120, 240, 360, 480 | all 8 | 20 | 800 |
| `ble_range` | 20, 30, 45, 60, 90 m | all 8 | 20 | 800 |
| `n_gateways` | 1, 2, 4, 8, 16 | all 8 | 20 | 800 |
| `message_load` | `n_messages` 30, 60, 120, 240, 480 | all 8 | 20 | 800 |
| `buffer_capacity` | 10, 20, 50, 100, 200 bundles at 240 messages | all 8 | 20 | 800 |
| `priority_mix` | `p0_fraction` 0.1 .. 0.9 at 240 messages, 50-bundle store | all 8 | 20 | 800 |
| `battery` | `battery_scale` 0.25, 0.5, 0.75, 1.0; 2 h, 120 messages | all 8 | 20 | 640 |
| `mobility` | `rwp`, `map` (Mumbai) | all 8 | 20 | 320 |
| `congestion` | 600 messages in 15 min, 20-bundle store, mix 0.2/0.3/0.5 | all 8 + 6 `+prio` baselines | 30 | 420 |
| `main_priority_baselines` | default, baselines priority-aware | all 8 | 30 | 240 |
| `sensitivity_p0_awake` | default, 'P0 carriers stay awake' (spec 4.7) off for every protocol | all 8 | 30 | 240 |
| `lifetime` | 12 h, 360 messages over the whole run | all 8 | 20 | 160 |
| `crosscheck` | the ONE scenario below | epidemic, spray_wait, prophet, maxprop, direct, resqnet | 20 | 120 |
| `legacy_oracle` | v1-like settings with and without the v1 oracle | 3 `-oracle` + epidemic, spray_wait, gossip_v1, resqnet | 30 | 210 |

Default scenario (`Config` defaults): 120 phones including 4 stationary gateways at random positions,
2000 m x 2000 m, random waypoint 0.5-1.6 m/s, 60 m range, 1 bundle/s per link, 200-bundle store, 1 h,
60 messages in the first 30 min with mix P0/P1/P2 = 0.5/0.3/0.2, all spec defaults.

### Runtime (estimates, not measured)

Nothing has been timed yet. Rough guess for pure Python on one modern core: a 1 h, 120-phone run takes a
few seconds to about 15 s (epidemic-like protocols and unlimited links are the slow end). Cost grows with
phones (more contacts), duration and load. Summed over every experiment, on the order of 30 CPU-hours
(about 2 h on 16 workers), possibly off by a factor of 3 either way. Time `smoke` and `main` first; each
`run_info.json` records `cpu_s_this_invocation`, so the rest can be extrapolated. `lifetime` (12 h runs)
and `n_nodes` (480 phones) are the most expensive.

### Outputs

```
results/paper-mesh/python/<experiment>/raw.csv         experiment, config_hash, sweep_param, sweep_value, seed, method, metric, value
results/paper-mesh/python/<experiment>/latencies.csv   per created bundle: msg_id, priority, created_s, delivered_s, latency_s, hops
results/paper-mesh/python/<experiment>/run_info.json   definition, config hashes, example config, git commit, versions, timing
results/paper-mesh/python/<experiment>/runs/           per-run shards (resume state)
results/paper-mesh/python/<experiment>-field/          same, for runs with --field-params
results/paper-mesh/python/legacy_v1/                   --legacy output (results.json, RESULTS.md)
results/paper-mesh/analysis/                           analyze.py: summary_*.csv, tests_*.csv, tables/*.tex, figures/*.pdf, README_generated.md
results/paper-mesh/field/                              analyze_field_logs.py: metrics.csv, distributions.csv, peer_map.csv, field_params.json, summary.md
```

`sweep_param` is `none` and `sweep_value` `default` for experiments without a sweep. Results are not
committed by this change.

### Field parameters

`analyze_field_logs.py` writes `field_params.json`, whose `params` = `{ble_range, link_capacity}` are
estimated from phone logs (each left out when there is too little data). `--field-params` merges them
into every run with this precedence: Config defaults < field params < experiment `base` < method config
< sweep value. They replace defaults, but never a value an experiment pins (crosscheck pins everything)
or the swept parameter. Such runs go to `<experiment>-field/`.

**Peer identity in phone logs (best effort).** A phone names a peer by node id only after it read that peer's
HELLO. Before that it uses `tag:<6 hex>` (the advertisement node tag). Bundles received on its GATT server are
labelled `addr:<mac>`, because Android connects from a different random address than it advertises with.
Before computing anything, `analyze_field_logs.py` rewrites these labels so that both phones' views of a
contact use the same pair of node ids:
- `tag:` becomes the node id whose tag (first 3 bytes of SHA-256(node id), spec 10.9) matches, among every id
  in the logs. A `node=` value in `contact_end` detail is also accepted. Tags that two ids share stay unresolved.
- `addr:` seen by observer R becomes node S if S logged a `sent` of the same msg_id to R within
  `--match-window-s` (default 60 s) (`sent_match`). Otherwise it becomes S if S is the only node with a successful
  `hello` naming R within that window (`hello_window`). Conflicting `sent` matches leave the address
  unresolved.
`peer_map.csv` lists each mapping and its evidence. The summary notes give resolved and unresolved row counts.
Clock skew larger than the window loses matches. Correct it with `--clock-offsets`.

## Crosscheck scenario (replicated in ONE)

`configs/crosscheck.json`, seeds 1-20. The ONE setup should match these exactly.

| Parameter | Value |
|---|---|
| Nodes | 120 total = 4 stationary gateways (ids 0-3) + 116 walkers |
| Area | 2000 m x 2000 m |
| Walkers | random waypoint: uniform initial position, uniform destination, speed U(0.5, 1.6) m/s drawn per leg, pause 0 s |
| Gateways | fixed at (500, 500), (1500, 500), (500, 1500), (1500, 1500); powered (no battery drain); never store bundles; score 1.0 |
| Radio | unit disc, range 60 m, 1 bundle/s per link (ONE: 1 kB messages, `transmitSpeed = 1k`) |
| Time | 3600 s, 1 s steps (ONE: `Scenario.updateInterval = 1.0`) |
| Traffic | 60 messages at uniform integer times in [0, 1800) s, origin uniform among the 116 walkers, priority P0/P1/P2 with probability 0.5/0.3/0.2, destination = any gateway |
| Store | 200 bundles (ONE: `GatewayAnycast.bufferCapacity = 200`, a bundle count; byte buffer unlimited) |
| Protocol | spec defaults, all switches on (duty cycle: 10 s period, 30%, random per-node phase) |
| Battery | U(0.2, 1.0), capacity 400 units, spec 7 energy model |
| Methods | epidemic, spray_wait (binary, L = 8), prophet, maxprop, direct, resqnet |
| Metrics | spec 7; compare distributions over seeds (the two simulators use different random streams) |

## Reproducing the v1 numbers

The v1 simulator had two flaws that favoured `gossip`: `_should_forward` consulted the global delivered
set (`... or bundle.msg_id in self.delivered and b.acked`, an oracle), and only `gossip` spread delivery
ACKs and duty-cycled. It is kept unchanged in `legacy_v1.py`.

* **Exact regeneration** of `sim/mesh/results/results.json`:
  `python -m sim.mesh.run_experiments --legacy` (5 seeds, 3600 s, 120 nodes, as in the committed file)
  writes `results/paper-mesh/python/legacy_v1/results.json`. Compare with
  `python -c "import json,sys; print(json.load(open(sys.argv[1])) == json.load(open(sys.argv[2])))" results/paper-mesh/python/legacy_v1/results.json sim/mesh/results/results.json`
  (`RESULTS.md` differs only in the wall-time line). `--legacy-out sim/mesh/results` overwrites the
  committed files instead.
* **Within v2**: `legacy_oracle=true` turns the oracle check back on and restricts ACK merge and duty
  cycling to `gossip_v1`, as in v1. The `legacy_oracle` experiment runs `epidemic`, `spray_wait` and
  `gossip_v1` with and without it under v1-like settings (unlimited store and link, no lifetime, battery
  U(0.15, 1)), which shows how much of the v1 comparison came from the bias. It does not reproduce v1 bit
  for bit (v2 applies TTLs to every protocol, draws speeds per leg, and uses different random streams).

## Sanity checks

* Test `test_epidemic_is_an_upper_bound_when_unconstrained`: with unlimited store and link, no deaths,
  always awake and hop limits out of the way, epidemic delivers at least as many bundles as every other
  protocol, and `direct` uses no more transmissions than epidemic.
* Expected in `main`: `direct` has the fewest transmissions; epidemic the most; `spray_wait` and `resqnet`
  far fewer transmissions per delivered bundle than epidemic.
* Expected in `n_gateways`: delivery rises with the number of gateways for every protocol.
* `duplicate_deliveries` > 0 only with several gateways; `delivered <= created` always.
* `ack_removed` is 0 in `resqnet-no_acks`; for `resqnet`, `drops_evicted_p0` > 0 only if a store is full
  of P0 bundles.
* `legacy_oracle`: the `-oracle` variants of epidemic and spray_wait have no ACKs, so they should make
  more transmissions than the fair versions.

## Deviations from SOS_MESH_PROTOCOL_V2

Ambiguities resolved the same way as mesh-core (Kotlin): the gateway rule wins over LOW_BATTERY;
focus compares the peer's pre-contact score with this node's post-update score (tolerance 1e-9);
`priorities` off changes only TTL, lifetime, copy budget and base probability; only `acks` and
`duty_cycle` apply to every protocol; hop TTL applies to relays in every variant (flood_hop: 5);
gateways have score 1.0; received copies = max(1, copies_given); re-planning in a long contact never
resends or redraws. Remaining simulator-specific choices:

1. **Offer summary** is an exact set (no Bloom-filter false positives).
2. **Delivered ids**: the ACK merge takes the peer's 256 most recent ids (`ACK_EXCHANGE_MAX`, the ACKS
   characteristic), not the 64 in HELLO; the "never send what the peer knows delivered" check uses the
   peer's whole delivered set. The merge is repeated during a contact whenever a side learnt new ids (a
   phone re-reading ACKS); the spec only says "at contact".
3. **Baseline buffers**: the store and its capacity are shared, but the eviction policy is per protocol
   (drop oldest; MaxProp drops the highest hop count), since the priority buffer is a ResQNet feature.
4. **MaxProp**: with a single destination class ("any gateway") the cost `1 - gateway score` is the same
   for every bundle of a node, so ordering is by hop count, then age; no hop-count threshold or
   path-likelihood graph.
5. **Wake schedule phase** is a random per-node offset (the spec does not fix one). The schedule is
   evaluated at the start of each second; "carries a P0" uses the real priority.
6. **neighbour_count** (density factor) counts alive nodes in range, awake or not.
7. **Gateways** upload instantly and always succeed, never store bundles, learn delivered ids only from
   their own uploads and ACK merges (no server-side sharing between gateways), and are powered.
8. **Refused transfers** (full receiver) cost TX/RX energy; the sender keeps its copies and does not
   offer that bundle to that peer again in the same contact.
9. **Link capacity** is shared by both directions, alternating, with the starting side flipped every second.
10. **Contact start** is when the nodes come in range (even if asleep); Hello, ACK merge and the score
    update happen at the first second both are awake; `BURST_CONTACT_S` counts from range entry.
11. **No energy for control traffic** (Hello, ACKs): energy is spent only on bundle TX/RX and awake/asleep
    time, as spec 7 lists.
12. **gossip_v1** keeps v1 behaviour (redraw every second, density factor on P0 too, no copy budget), but
    gets the v2 shared rules (TTL for every protocol, lifetime, buffer, ACKs, wake schedule).
13. **Radio**: unit disc, no interference, collisions or MTU fragmentation; a bundle takes one slot of
    `link_capacity` regardless of size.
14. **Battery**: initial level `U(0.2, 1.0) * battery_scale` (`battery_scale` = 1 is the spec); roles are
    re-evaluated once per second.
15. **`priority_aware_baselines`** is an extra, non-spec option (off by default) for a fairness check.

### Latency metrics

`latency_median_s*` and `latency_p90_s*` cover delivered bundles only, so a protocol that delivers fewer, easier bundles can look faster. Protocol comparisons (tests, tables, sweeps) therefore use two censoring-aware metrics computed over all created bundles:

- `latency_rmean_s*`: restricted mean, where an undelivered bundle counts as its remaining run time.
- `latency_t50_s*`: time after creation by which half of the created bundles were delivered. If fewer than half were delivered, it is set to the run length with `latency_t50_censored* = 1`.

The ONE parser computes them the same way.
