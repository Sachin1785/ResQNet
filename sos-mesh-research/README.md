# SOS mesh evaluation in The ONE simulator

This folder holds the ONE side of the ResQNet SOS mesh evaluation: custom Java classes for
[The ONE](https://github.com/akeranen/the-one) (Opportunistic Network Environment, v1.6 on GitHub master),
settings for every scenario and sweep, batch scripts, and Python scripts that turn ONE reports into the
same long-format results as the Python simulator in `sim/mesh/`.

The normative protocol is [`docs/SOS_MESH_PROTOCOL_V2.md`](../docs/SOS_MESH_PROTOCOL_V2.md) (called "the
spec" below). Results: **pending (see GUIDE.md)**. No numbers are reported in this file. The figures in
`docs/SOS_MESH_ALGORITHM_SPEC.md` section 6 come from an earlier, unverified setup and are not used.

> **Status:** written without compiling or running anything (ONE was not checked out where this was
> written). The first job on the test machine is to compile it and fix any API mismatch. The calls most
> likely to need a fix are listed under [ONE API calls to check first](#one-api-calls-to-check-first).

---

## 1. What is compared

ONE messages have one destination host. ResQNet delivers to **any** gateway (a phone with internet). So
that every protocol runs under the same delivery rule, the same ACKs and the same store, all of them
are built on one shared base class, `GatewayAnycastRouter`, and differ only in the forwarding decision:

| Method (spec section 6) | ONE router class | Forwarding to a non-gateway peer |
|---|---|---|
| `epidemic` | `AnycastEpidemicRouter` | every bundle the peer lacks (hop TTL applies) |
| `flood_hop` | `AnycastFloodHopRouter` | epidemic with ttl = 5 for all priorities |
| `spray_wait` | `AnycastSprayAndWaitRouter` | binary spray, L = 8 for all priorities, then wait for a gateway |
| `prophet` | `AnycastProphetRouter` | replicate iff g_peer > g_self (gateway score of spec 4.1) |
| `maxprop` | `AnycastMaxPropRouter` | replicate; order by hop count, then age; drop highest hop count first |
| `direct` | `AnycastDirectDeliveryRouter` | never (origin hands to a gateway only) |
| `gossip_v1` | `GossipV1Router` | v1 rules: priority TTL/probability redrawn every tick, density (P0 too) and battery factors, P2 burst |
| `resqnet` | `ResQNetGossipRouter` | spec 4.1-4.7: roles, burst rule, copy budget (spray and focus), probability, priority buffer |
| `resqnet_no_<switch>` | `ResQNetGossipRouter` | one ablation switch of spec 6.1 off (reported as method `resqnet-no_<switch>`) |

Shared by all of them (`GatewayAnycastRouter`):

- **Anycast delivery.** A bundle is delivered when any gateway receives it. The first gateway reception of
  each id in the run is reported to all `MessageListener`s with `firstDelivery = true`, so ONE's
  `MessageStatsReport` and `ResQNetReport` count each bundle once. Later receptions by other gateways count
  as transmissions only.
- **Gateway peer rule (spec 4.3).** A gateway peer gets every bundle it lacks, regardless of TTL, copies,
  probability, burst rule or the sender's role. This rule applies to every protocol.
- **ACKs (spec 4.2 step 2).** At contact start, each side takes up to 256 most recent delivered ids from the
  other and deletes those bundles. Switch: `acks` (applies to every protocol).
- **Store.** Count-based capacity (`bufferCapacity`, 200 bundles), lifetime expiry per priority, drop causes
  `evicted`, `expired`, `rejected_full`. Baselines drop the oldest bundle (`created_at`) among the stored ones
  and the incoming one (an incoming bundle older than everything stored is refused, as in the Python
  simulator); `maxprop` drops the highest hop count the same way; `resqnet` uses the priority buffer of spec 4.6.
- **Send order.** Baselines send oldest first (`GatewayAnycast.priorityOrder = false`, as the Python
  simulator); `resqnet` and `gossip_v1` always send P0 first, then oldest (spec 4.2 step 4); `maxprop` by
  hop count, then oldest.
- **Gateway score (spec 4.1)**, tracked for every protocol (used by `prophet`, `maxprop` ordering,
  `resqnet` focus phase). A gateway's score is always 1.0.
- **Wake schedule (spec 4.7)**, shared by every protocol. Switch: `dutyCycle`.
- **Energy and battery (spec 7).** TX 1.0, RX 0.4, awake 0.02/s, asleep 0.002/s, capacity 400,
  initial battery U(0.2, 1.0) (the same per node for every protocol with the same seed). A node at 0 is
  dead: no radio, no transfers. Gateways are powered (no drain) and never store bundles.
- **Hop TTL** applies to relay transfers in every protocol (`TTL_HOPS` per priority; `flood_hop` 5).

Consistency rules agreed with the Kotlin (`sos-mesh-app/mesh-core`) and Python (`sim/mesh`) versions:

1. The gateway peer rule wins over everything, including the LOW_BATTERY sender rule.
2. Focus hand-off compares the peer's pre-contact gateway score with this node's score after this
   contact's update, with tolerance 1e-9.
3. `priorities = false` changes only TTL, lifetime, copy budget and base probability (all take P0's
   values). The P0 density exemption, P2 burst rule, transfer order, eviction order and the "carrying a
   P0" wake rule still use the real priority.
4. Only `acks` and `dutyCycle` apply to every protocol. The other switches affect `resqnet` only.
   Baselines have no battery roles, no burst rule, no density factor and no probability.
5. Hop TTL applies to relays in every variant; a gateway receives regardless.
6. A gateway's score is 1.0.
7. Copies on receipt = max(1, copies given).
8. Within one contact, a bundle that was already decided (sent, refused by the peer, or with its
   probability drawn) is not redrawn or resent.

---

## 2. Setup

Requirements: Git, **JDK 17 or 21** (`java` and `javac` on `PATH`), Python 3.12 with the `research`
environment (`uv sync --project research`) for the analysis scripts.

```bash
# from the repository root
git clone https://github.com/akeranen/the-one.git sos-mesh-research/sim   # git-ignored
```

`sos-mesh-research/sim/` is in `.gitignore`. The old v0 run used upstream commit `c973bfb`
(`git -C sos-mesh-research/sim checkout c973bfb`); the v2 classes are written against current master. Record
the commit you use (`git -C sos-mesh-research/sim rev-parse HEAD`) in the paper's reproducibility section.

Build (the batch scripts do this automatically; this is the stand-alone step):

```bash
sos-mesh-research/run_batch.sh --compile-only                                   # Linux / macOS
powershell -ExecutionPolicy Bypass -File sos-mesh-research\run_batch.ps1 -CompileOnly   # Windows
```

This compiles all ONE sources except `src/test/` into `sim/target/` once (marker file
`target/.one_compiled`; delete it to rebuild ONE), then always recompiles the classes in `one/` and the v0
`SosMeshRouter.java` into the same `target/`. It does not use ONE's `compile.sh`/`compile.bat` (older
versions pass `-extdirs`, which JDK 9+ rejects). Classpath: `target` plus `lib/*`.

---

## 3. File layout

```
sos-mesh-research/
  README.md                     this file
  run_batch.sh / run_batch.ps1  compile + run experiments (resume, logs, parallel jobs)
  SosMeshRouter.java            ORIGINAL v0 router (hop-bounded epidemic, unicast), unchanged logic
  sos_mesh_settings.txt         ORIGINAL v0 Helsinki scenario
  reports/                      partial v0 run (stopped at 6,365 of 43,200 s), see section 10
  sim/                          clone of The ONE (git-ignored)
  one/
    routing/GatewayAnycastRouter.java   shared anycast base (delivery, ACKs, store, score, wake, energy)
    routing/ResQNetGossipRouter.java    resqnet (spec v2) with ablation switches
    routing/GossipV1Router.java         gossip_v1
    routing/Anycast*Router.java         epidemic, flood_hop, spray_wait, prophet, maxprop, direct
    input/ResQNetMessageGenerator.java  SOS traffic: priorities, origins = non-gateways
    report/ResQNetReport.java           per-run CSV (messages, hosts, counters)
    settings/common.txt                 shared world, radio, constants, reports
    settings/scenarios/                 crosscheck.txt, helsinki.txt, mumbai.txt
    settings/protocols/                 one file per method and per ablation (generated)
    settings/sweeps/                    nodes, range, gateways, load, buffer (generated)
    experiments.tsv                     experiment -> settings files -> protocols
    gen_settings.py                     regenerates protocols/ and sweeps/ (e.g. --seeds 20)
    parse_reports.py                    reports -> results/paper-mesh/one/<experiment>/raw.csv
    crosscheck_compare.py               Python vs ONE crosscheck table (CSV, Markdown, LaTeX)
```

Java packages follow ONE's: `routing`, `input`, `report` (ONE instantiates `Group.router = X` as
`routing.X`, `Events1.class = X` as `input.X`, `Report.report2 = X` as `report.X`).

---

## 4. Running

```bash
sos-mesh-research/run_batch.sh --list                                    # experiments and run counts
sos-mesh-research/run_batch.sh --experiments crosscheck --protocols resqnet --runs 0   # smoke test
sos-mesh-research/run_batch.sh --experiments crosscheck --jobs 8
sos-mesh-research/run_batch.sh --jobs 8                                  # everything
```

Windows: `powershell -ExecutionPolicy Bypass -File sos-mesh-research\run_batch.ps1 -Experiments crosscheck -Jobs 8`
(options `-Protocols`, `-Runs "0-4"`, `-Force`, `-DryRun`, `-List`, `-NoCompile`, `-Xmx 4g`).

Each run is one JVM: `java -cp target:lib/* core.DTNSim -b i:i common.txt <scenario> [<sweep>]
<protocol> override.txt`, started in `sim/` (map paths such as `data/roads.wkt` are relative to it).
`-b i:i` runs only run index i (1-based in ONE's syntax), so ONE's run-index arrays (`[a; b; c]`) select
the seed and sweep value. The per-run `override.txt` sets `Scenario.name`, `Report.reportDir` and
`ResQNet.experiment`. Rerunning skips completed runs (their report ends with `meta,complete,1`);
`--force` reruns them. Every run is appended to `results/paper-mesh/one/batch.log`.

| Experiment | Settings | Protocols | Runs per protocol |
|---|---|---|---|
| `crosscheck` | scenarios/crosscheck.txt | 8 methods | 20 (seeds 1-20) |
| `helsinki` | scenarios/helsinki.txt | 8 methods | 10 |
| `mumbai` | scenarios/mumbai.txt | 8 methods | 10 |
| `sweep_nodes` | + sweeps/nodes.txt: n_nodes 60, 120, 240, 360, 480 | 8 methods | 50 |
| `sweep_range` | + sweeps/range.txt: 20, 30, 45, 60, 90 m | 8 methods | 50 |
| `sweep_gateways` | + sweeps/gateways.txt: 1, 2, 4, 8, 16 gateways | 8 methods | 50 |
| `sweep_load` | + sweeps/load.txt: 30, 60, 120, 240, 480 bundles | 8 methods | 50 |
| `sweep_buffer` | + sweeps/buffer.txt: 10, 20, 50, 100, 200 bundles (240 bundles load) | 8 methods | 50 |
| `ablation_crosscheck` | scenarios/crosscheck.txt | resqnet + 8 ablations | 20 |
| `ablation_helsinki` | scenarios/helsinki.txt | resqnet + 8 ablations | 10 |

Sweeps run on the crosscheck world. Run index r uses sweep value index r // 10 and seed (r mod 10) + 1.
The sweep values and the reported ablation method names (`resqnet-no_<switch>`; the settings files keep
the `resqnet_no_<switch>.txt` names) are the same as the Python simulator's, so the two can be plotted
together. The Python sweeps start from the simulator's default world, so compare trends, not absolute
values. In the gateway sweep ONE keeps 116 walkers, so the total node count grows with the gateway count.
To change the number of seeds, run `python sos-mesh-research/one/gen_settings.py --seeds N` (sweeps) and
edit the `MovementModel.rngSeed` array and `ResQNet.nrofRuns` in the scenario files.

**Mumbai** needs `sim/maps/mumbai.wkt`, produced by the map script in `sim/maps/` on the test machine (not
in git). Before running, set `MovementModel.worldSize` in `scenarios/mumbai.txt` to at least the map's
extent in metres (the placeholder is 10000, 10000; ONE refuses a map larger than the world).

### Runtime estimates (estimates only, not measured)

| Experiment | Runs | Estimated time per run | Estimated total, 1 job |
|---|---|---|---|
| crosscheck | 160 | 5-30 s | 15-80 min |
| each sweep | 320-400 | 5-60 s (480 nodes is the slowest) | 0.5-4 h |
| helsinki | 80 | 1-5 min | 1.5-7 h |
| mumbai | 80 | 2-10 min (depends on map size) | 3-13 h |
| ablation_crosscheck / ablation_helsinki | 180 / 90 | as crosscheck / helsinki | 15-90 min / 1.5-8 h |

Runs are independent, so `--jobs` (number of CPU cores, with `--xmx` times jobs below RAM) divides the
wall time almost linearly. Measure the smoke test first and update these numbers in GUIDE.md.

---

## 5. Outputs and parsing

Per run, in `results/paper-mesh/one/<experiment>/runs/<method>/run<NNN>/`:
`<scenario>_ResQNetReport.txt` (CSV, see below), `<scenario>_MessageStatsReport.txt` (ONE standard),
`run.log`, `override.txt`, `settings_files.txt`. Nothing under `results/` is committed.

`ResQNetReport` rows (first column = record type, each type preceded by an `h_<type>` header row):
`meta` (method, experiment, sweep_param, sweep_value, seed, ...), `msg` (`msg_id, priority, created,
delivered_time, hops, origin, gateway`, one row per created bundle), `host` (energy, battery, death time,
awake seconds, mean occupancy, tx/rx/drop counters per host), `count` (run totals: transmissions by
priority, refused and aborted transfers, drops by cause and priority).

```bash
python sos-mesh-research/one/parse_reports.py                       # all experiments
python sos-mesh-research/one/parse_reports.py --experiments crosscheck
```

writes `results/paper-mesh/one/<experiment>/raw.csv` with columns
`experiment, config_hash, sweep_param, sweep_value, seed, method, metric, value` (no sweep:
`sweep_param = none`, `sweep_value = default`), plus `latencies.csv` (one row per created bundle, same columns as the Python simulator's),
`runs.csv` (one row per run) and `sanity.txt`. `config_hash` = SHA-1 of experiment, method, sweep
parameter and value and the settings files' contents (12 hex digits; equal for all seeds of one config).

Metric names are identical to the Python simulator's (`sim/mesh/simulator.py`, `Simulation.metrics`), so both
simulators' `raw.csv` files can be analysed and compared with the same code. Per-priority suffixes are `_p0/_p1/_p2`:
`created`, `delivered`, `delivery_ratio`, `latency_median_s`, `latency_p90_s` (numpy-style linear percentile; rows
omitted when nothing was delivered), `hops_mean` and `hops_mean_p0` (first delivered copy), `transmissions` and
`transmissions_p0` (completed bundle transmissions, including hand-offs to gateways), `tx_per_delivered`,
`tx_per_delivered_p0` (P0 transmissions / delivered P0), `energy_mean_per_node`, `energy_max_per_node` and
`energy_per_delivered` (non-gateway nodes), `lifetime_10_s`, `lifetime_50_s` with `_censored` flags (right-censored at
the end time), `dead_fraction_end`, `battery_mean_end`, `buffer_occupancy_mean`, `buffer_occupancy_frac`,
`drops_evicted`, `drops_expired`, `drops_rejected_full` (each also `_p0`), `ack_removed`, and `latency_mean_s[_pk]`.
Python-only: `duplicate_deliveries`, `drops_dead`, `origin_dead`, `contacts`, `contact_duration_mean_s`, `hellos`.
`research/stats.py` works directly on `raw.csv`.

Crosscheck against the Python simulator:

```bash
uv run --project research python sos-mesh-research/one/crosscheck_compare.py \
  --python <python crosscheck raw.csv> --one results/paper-mesh/one/crosscheck/raw.csv \
  --out results/paper-mesh/crosscheck_compare
```

gives per method and metric: both means with 95% bootstrap CIs, ONE - Python difference, whether the
CIs overlap and a Mann-Whitney U p-value, as `compare.csv`, `compare.md`, `compare.tex`.

CI overlap and a non-significant Mann-Whitney test do not show agreement. The claims for the paper are:
- **Equivalence (TOST):** Welch two one-sided tests within a margin fixed in advance: +-0.05 absolute for
  ratio metrics, +-10% of the Python mean otherwise. Set them with `--abs-margin` and `--rel-margin`
  *before* looking at the results, and report the margin.
- **Ranking agreement:** Kendall's tau between the two simulators' method orderings per metric
  (`ranking.csv`). This supports "the simulators rank the protocols the same way" even where levels
  differ.

---

## 6. Crosscheck configuration (must equal the Python simulator's)

| Item | Value |
|---|---|
| Nodes | 120: 4 stationary gateways (host ids 0-3) at (500,500), (1500,500), (500,1500), (1500,1500), then 116 walkers |
| World, movement | 2000 x 2000 m, random waypoint, uniform start/destination, speed per leg U(0.5, 1.6) m/s, no pause, no warm-up |
| Radio | unit disc 60 m; bundle 1000 B at 1000 B/s = 1 bundle per second per link; several links per node at once (`perLinkTransfers = true`) |
| Time | 3600 s, 1 s ticks |
| Traffic | 60 bundles at uniform integer times in [0, 1800), origin uniform among walkers, priority mix 0.5 / 0.3 / 0.2 |
| Store | 200 bundles |
| Protocol | spec defaults, all switches on; duty cycle period 10 s, 30 %, random phase per node |
| Battery | U(0.2, 1.0), capacity 400, spec 7 costs; hello/ACK free; a refused transfer costs the sender TX energy |
| Seeds | 1-20 |

---

## 7. Sanity checks

`parse_reports.py` checks and writes to `sanity.txt`:

- delivered never exceeds created (overall and per priority);
- `MessageStatsReport` created/delivered equal `ResQNetReport`'s (anycast first deliveries are counted once);
- listener-counted relays equal the routers' completed transmissions;
- the same number of bundles is created for every method with the same seed and sweep value (identical
  traffic schedule across protocols);
- how often another method beats `epidemic` on delivery in paired runs. With 200-bundle buffers and light
  load, epidemic should be an upper bound or close to it; it is not guaranteed under link contention and
  duty cycling, so investigate only if this happens often.

Further checks worth doing by hand on the smoke test: `direct` has hop count 1 for every delivery;
`resqnet` evicts no P0 for a P1/P2 (`drops_evicted_P0` only from P0 arrivals); with `acks` off,
transmissions rise; `dead_fraction` is 0 or close to it in the 1 h crosscheck.

---

## 8. ONE API calls to check first

Written against akeranen/the-one master (v1.6) from memory of its API. If compilation fails, look here:

1. `MessageRouter.removeFromIncomingBuffer(String, DTNHost)`, `isIncomingMessage(String)`,
   `addToMessages(Message, boolean)`, `removeFromMessages(String)`: assumed `protected` (accessed from the
   `routing` package, also on the peer's router).
2. `MessageRouter.init(DTNHost, List<MessageListener>)`: assumed public and overridable; the base keeps
   the listener list from it because it replaces `messageTransferred` entirely.
3. `ActiveRouter.transferDone(Connection)`, `transferAborted(Connection)`, `isTransferring()`,
   `startTransfer(Message, Connection)`, `changedConnection(Connection)`: assumed overridable / callable.
4. `MessageRouter.DENIED_UNSPECIFIED`, `DENIED_OLD`, `DENIED_NO_SPACE`, `TRY_LATER_BUSY`, `RCV_OK` constants.
5. `Message.setReceiveTime(double)`, `getHopCount()`, `getHops()`, `updateProperty(String, Object)`.
6. `core.DTNSim.registerForReset(String)` with a `public static void reset()` (clears the run-global
   delivery registry between batch runs; there is also a defensive clear if the clock goes back).
7. `DTNHost.toString()` = group id + address, set before the router's `init` (used to recognise gateway
   groups). Alternative: `GroupN.gateway = true` in the group settings is also honoured.
8. `input.ExternalEvent(double)` constructor (non-abstract), `processEvent(World)`, `World.getHosts()`,
   `EventQueue {nextEvent(), nextEventsTime()}`.
9. `report.Report`: no-arg constructor plus overridden `init()` (same pattern as `MessageStatsReport`),
   protected `write(String)` and `getSimTime()`; `SimScenario.getInstance().getHosts()`.
10. `StationaryMovement` key `nodeLocation`; `RandomWaypoint` speed drawn per leg; `Settings` run-index
    arrays `[a; b]` indexed by run index modulo length, and `core.DTNSim -b first:last` range syntax.
11. `default_settings.txt` in `sim/` is loaded as defaults. All group keys that it sets for Group1-6 are
    set explicitly in the scenario files; check `run.log` for unexpected groups or interfaces.

Quick runtime checks after the first run: the `meta,seed` row equals the expected seed for the run index
(proves `-b i:i` and the arrays work); host rows show 4 gateways in the crosscheck; `meta,complete,1` exists.

---

## 9. Deviations from SOS_MESH_PROTOCOL_V2

> **Transmission counting differs from the Python simulator.** Python counts a transfer the receiver refuses because its store is full as a transmission (the bytes were sent). Here ONE refuses before the transfer starts, so it is not counted, though the sender is still charged TX energy. The two counts differ only when stores fill up. That never happens in `crosscheck` (60 messages, 200-bundle stores), but it does in the `buffer` sweep and in congestion scenarios. Take this into account before comparing `transmissions` across simulators there.

ONE-specific modelling choices, and differences from the Python simulator's crosscheck model:

1. **Link model.** A ONE connection carries one transfer at a time and both directions share it; who sends
   next is decided by ONE's (randomised) host update order, not by strict alternation per second as in the
   Python simulator. `perLinkTransfers = true` (custom `isTransferring` override) lets a node use several
   links at once, matching Python's per-link capacity; `false` gives ONE's usual one-transfer-per-node.
2. **Hello is instantaneous and free** (no airtime, no energy). It runs once per contact at the first tick
   in which both nodes are awake and alive. The ACK merge carries the 256 most recent ids each way (spec 5
   HELLO carries 64; the ACKS characteristic 256). Contact duration for the P2 burst rule counts from range
   entry (connection up), as in Python.
3. **Eviction happens at transfer start** (ONE's receiver accepts at the start of a transfer). If the
   transfer then aborts, the evicted bundle is lost anyway.
4. **Energy timing.** TX and RX are charged when a transfer completes; aborted transfers cost nothing; a
   refused transfer costs the sender TX energy but is not counted in `transmissions`. Awake/asleep costs
   are charged per 1 s tick from the state at that tick.
5. **Gateways** are powered, store nothing and remember uploaded ids. With `acks` on, the sender deletes
   its copy as soon as a hand-off to a gateway completes (the gateway's ACK is taken to arrive within the
   same contact; spec 4.4 says "keeps its copies until the ACK arrives"). With `acks` off the sender keeps
   it, and the gateway's own uploaded-id set still stops it from being re-sent to that same gateway.
6. **Wake schedule** evaluated per whole second with a random phase per node; the "carrying a P0" rule
   uses the real priority.
7. **Dead origins.** Origins are drawn among all walkers, dead or alive, so the traffic schedule is the same
   for every protocol; a bundle created on a dead node counts as created and is never delivered.
8. **Per-link spray guard.** With per-link transfers, a bundle whose spray or focus transfer is in flight
   on one link is not offered on another link until that transfer ends (prevents spending copies twice).
9. **MaxProp** is MaxProp-style, not full MaxProp: under anycast the per-destination cost is the same for
   every bundle at a node, so ordering is by hop count (ties: oldest), and the drop rule is highest hop
   count first (ties: oldest). No per-destination meeting vectors, no adaptive hop threshold.
10. **PRoPHET** uses the spec 4.1 gateway score (P_init 0.75, beta 0.25, gamma 0.98 per 30 s) instead of
    ONE's `ProphetRouter` defaults.
11. **No ONE applications or request/response messages** in the anycast routers (`messageTransferred` is
    replaced; none are configured).
12. **Helsinki and Mumbai gateways** are phones on the map with 30-60 min waits (mostly stationary,
    always on reachable map points), not fixed coordinates.
13. **Priority of messages from ONE's standard `MessageEventGenerator`** (not used in the experiments) is a
    deterministic hash of the id with `GatewayAnycast.priorityMix`.
14. **ACK merge once per contact.** Delivered ids are merged at Hello only (plus the sender learning its own
    gateway hand-off, item 5). The Python simulator repeats the merge during a contact whenever either side
    learnt new ids, so in long contacts Python spreads ACKs slightly faster. Same rule for every protocol
    within each simulator.
15. **Link turn-taking.** A transfer started by A at tick t is finalised in A's update at t+1, after which A
    can start the next one before B's update sees the link free; so a side with a backlog tends to keep the
    link until it runs out, instead of the strict per-second alternation of the Python simulator. Same for
    every protocol; it can shift per-direction latency in the crosscheck.
16. **MaxProp path rule.** `AnycastMaxPropRouter` never sends a bundle back to a node on its path; the Python
    simulator does not track paths (it only skips peers that hold the bundle). Differs only after evictions.

---

## 10. Original v0 router and the partial report

`SosMeshRouter.java` and `sos_mesh_settings.txt` are the original v0 setup (hop-bounded epidemic towards
ONE's single destination, `ttl = 10`, Helsinki, 12 h). They are kept unchanged in logic and still compile
(the batch scripts compile `SosMeshRouter.java` too). To rerun the v0 scenario after building:

```bash
cd sos-mesh-research/sim
java -cp "target:lib/*" core.DTNSim -b 1 default_settings.txt ../sos_mesh_settings.txt   # Windows: "target;lib/*"
```

(or the old way: copy the two files into `sim/src/routing/` and `sim/`, then `compile.sh` and
`one.sh -b 1 default_settings.txt sos_mesh_settings.txt`).

> **Note:** `reports/default_sos_mesh_scenario_MessageStatsReport.txt` comes from a partial v0 run that
> stopped at `sim_time: 6365.0` of `43200`. It is not comparable with the v2 experiments (unicast, no
> anycast, no ACKs, no energy model) and is kept only as a record. `SosMeshRouter.java` checks a
> `delivered` message property but never sets it, and does not model the app's 60 s per-MAC cooldown.
