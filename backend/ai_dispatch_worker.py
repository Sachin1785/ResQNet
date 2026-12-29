"""ResQNet AI dispatch worker.

Every POLL_INTERVAL_SECONDS:
  1. load active incidents that are *dispatchable* (trust gate) and still have open slots
     (slots are filled by dispatched/accepted/en_route/on_scene/completed assignments, so a
     completed unit never causes a re-dispatch)
  2. load available units
  3. allocate with ResQNet module2 (multi-round Hungarian + optional neural scorer + MCFP
     guidance) or, if that stack cannot be imported, GreedyFallbackAllocator
  4. skip (incident, unit) pairs declined in the last DECLINE_COOLDOWN_MINUTES or already served
  5. create assignments in one BEGIN IMMEDIATE transaction
  6. after commit, emit personnel_assigned / personnel_status_updated / incident_updated
     (Redis message queue if REDIS_URL, else POST /internal/emit with INTERNAL_EMIT_SECRET)

Run: uv run python ai_dispatch_worker.py   (module2 stack: run from resqnet-module2's env)
"""
import logging
import math
import os
import sys
import threading
import time

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
MODULE2_PATH = os.path.abspath(os.path.join(BACKEND_DIR, "..", "resqnet-module2"))

from config import Config  # noqa: E402
from database import db, write_txn  # noqa: E402
from dispatch.fallback import GreedyFallbackAllocator, haversine_km  # noqa: E402
from dispatch.slots import canonical_type, open_slots, role_to_agency, target_team  # noqa: E402
from domain.states import SLOT_FILLING_ASSIGNMENT_STATES  # noqa: E402
from services import assignments, realtime  # noqa: E402

log = logging.getLogger("ai_dispatch")

POLL_INTERVAL_SECONDS = float(os.getenv("DISPATCH_POLL_SECONDS", "3.0"))
STRATEGIC_PERIOD_SECONDS = 60.0
MAX_ROUNDS = int(os.getenv("RESQNET_MAX_ROUNDS", "3"))
# The live worker only knows straight-line distances, so it asks for the "knn" domain. The scorer
# loads only if train.py validated that domain (manifest.json "domains").
SCORER_DOMAIN = os.getenv("RESQNET_SCORER_DOMAIN", "knn")
IDLE_RESET_CYCLES = 10


def load_module2():
    """Import the ResQNet allocator stack. Returns a dict of callables or None (with reason)."""
    if os.getenv("RESQNET_DISABLE_MODULE2") == "1":
        return None, "disabled by RESQNET_DISABLE_MODULE2"
    if MODULE2_PATH not in sys.path:
        sys.path.insert(0, MODULE2_PATH)
    try:
        from resqnet.core.dispatch_rounds import solve_rounds
        from resqnet.core.scoring import analytic_pair_score
        from resqnet.inference.neural_scorer import NeuralScorer
        from resqnet.middle_loop.hlp_agent import HighLevelPlanner
        from resqnet.middle_loop.marl_controller import MARLController
    except Exception as exc:  # torch / scipy / torch_geometric missing
        return None, f"import failed: {exc}"
    return {
        "solve_rounds": solve_rounds,
        "analytic_pair_score": analytic_pair_score,
        "NeuralScorer": NeuralScorer,
        "HighLevelPlanner": HighLevelPlanner,
        "MARLController": MARLController,
    }, "ok"


class AIDispatchWorker:
    def __init__(self, start_strategic=True, use_module2=True):
        self.m2, reason = load_module2() if use_module2 else (None, "not requested")
        self.fallback = GreedyFallbackAllocator()
        self.neural = None
        self.marl_controller = None
        self.mcfp_flows = None
        self.mcfp_lock = threading.Lock()
        self.idle_cycles = 0
        lat_min, lng_min, lat_max, lng_max = Config.DISPATCH_BBOX
        self.bbox = (lat_min, lng_min, lat_max, lng_max)
        self.grid_size = 3
        self.num_regions = self.grid_size ** 2

        if self.m2:
            weights_dir = os.path.join(MODULE2_PATH, "weights")
            self.neural = self.m2["NeuralScorer"].try_load(weights_dir, domain=SCORER_DOMAIN)
            if start_strategic:
                self.marl_controller = self.m2["MARLController"]()
                threading.Thread(target=self.run_strategic_loop, daemon=True).start()
        self.decision_layer = "resqnet-mwm" if self.m2 else GreedyFallbackAllocator.name
        log.info(
            "dispatch worker ready",
            extra={
                "allocator": self.decision_layer,
                "module2": reason,
                "neural_scorer": "ENABLED" if self.neural else f"DISABLED (domain={SCORER_DOMAIN})",
                "strategic_loop": bool(self.marl_controller),
                "bbox": self.bbox,
            },
        )

    # ---------------------------------------------------------------- strategic loop
    def get_region_id(self, lat, lng):
        if lat is None or lng is None:
            return -1
        lat_min, lng_min, lat_max, lng_max = self.bbox
        ln = max(0.0, min(1.0, (lat - lat_min) / (lat_max - lat_min)))
        gn = max(0.0, min(1.0, (lng - lng_min) / (lng_max - lng_min)))
        row = min(self.grid_size - 1, int(ln * self.grid_size))
        col = min(self.grid_size - 1, int(gn * self.grid_size))
        return row * self.grid_size + col

    def run_strategic_loop(self):
        hlp = self.m2["HighLevelPlanner"](num_regions=self.num_regions)
        while True:
            try:
                self.compute_strategic_flows(hlp)
            except Exception:
                log.exception("strategic loop error")
            time.sleep(STRATEGIC_PERIOD_SECONDS)

    def compute_strategic_flows(self, hlp):
        import numpy as np

        incidents, people = self.snapshot()
        demands, supplies = np.zeros(self.num_regions), np.zeros(self.num_regions)
        for inc in incidents:
            r = self.get_region_id(inc.get("lat"), inc.get("lng"))
            if r >= 0:
                demands[r] += 1
        for p in people:
            r = self.get_region_id(p.get("lat"), p.get("lng"))
            if r >= 0:
                supplies[r] += 1
        costs = np.zeros((self.num_regions, self.num_regions))
        for i in range(self.num_regions):
            for j in range(self.num_regions):
                if i != j:
                    costs[i, j] = math.hypot(i // 3 - j // 3, i % 3 - j % 3)
        flows = hlp.solve_mcfp(supplies, demands, costs)
        with self.mcfp_lock:
            self.mcfp_flows = flows

    # ---------------------------------------------------------------- data
    def get_dispatchable_incidents(self, conn):
        rows = conn.execute(
            """SELECT id, title, type, severity, lat, lng, created_at, trust_state FROM incidents
               WHERE status = 'active' AND dispatchable = 1
               ORDER BY CASE severity WHEN 'critical' THEN 1 WHEN 'high' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END,
                        created_at ASC"""
        ).fetchall()
        marks = ",".join("?" * len(SLOT_FILLING_ASSIGNMENT_STATES))
        roles = {}
        for r in conn.execute(
            f"""SELECT a.incident_id, p.role FROM assignments a JOIN personnel p ON p.id = a.personnel_id
                WHERE a.state IN ({marks})""",
            SLOT_FILLING_ASSIGNMENT_STATES,
        ):
            roles.setdefault(r["incident_id"], []).append(role_to_agency(r["role"]))
        out = []
        for r in rows:
            inc = dict(r)
            inc["assigned_agencies"] = roles.get(inc["id"], [])
            if sum(open_slots(target_team(inc["type"], inc["severity"]), inc["assigned_agencies"]).values()) > 0:
                out.append(inc)
        return out

    def get_available_personnel(self, conn):
        people = []
        for r in conn.execute(
            "SELECT id, user_id, name, role, status, lat, lng FROM personnel WHERE status = 'available' AND assigned_incident_id IS NULL"
        ):
            p = dict(r)
            p["agency"] = role_to_agency(p["role"])
            people.append(p)
        return people

    def snapshot(self):
        with db() as conn:
            return self.get_dispatchable_incidents(conn), self.get_available_personnel(conn)

    # ---------------------------------------------------------------- allocation
    def allocate(self, incidents, people, excluded):
        if not self.m2:
            return self.fallback.allocate(incidents, people, excluded)
        score_pair = self.m2["analytic_pair_score"]

        def score_fn(person, incident, _present):
            d = haversine_km(person.get("lat"), person.get("lng"), incident.get("lat"), incident.get("lng"))
            d = 5.0 if d is None else d
            person.setdefault("_d_km", {})[incident["id"]] = d
            if (incident["id"], person["id"]) in excluded:
                return -1e6
            return score_pair(d, person.get("role", ""), incident["type"], incident.get("severity", "medium"))

        canon = [dict(i, type=canonical_type(i["type"])) for i in incidents]
        with self.mcfp_lock:
            flows = self.mcfp_flows
        try:
            emb, dist = self._embeddings(people, canon)
            matches = self.m2["solve_rounds"](
                canon, people, score_fn, max_rounds=MAX_ROUNDS, neural_scorer=self.neural if emb is not None else None,
                gcn_embeddings=emb, strategic_controller=self.marl_controller, mcfp_flows=flows, pair_dist_km=dist,
            )
        except Exception:
            log.exception("module2 allocation failed; using fallback")
            return self.fallback.allocate(incidents, people, excluded)
        by_id = {i["id"]: i for i in incidents}
        out = []
        for m in matches:
            if (m["incident"]["id"], m["personnel"]["id"]) in excluded:
                continue
            m["incident"] = by_id[m["incident"]["id"]]
            m["dist_km"] = m["personnel"].get("_d_km", {}).get(m["incident"]["id"])
            out.append(m)
        return out

    def _embeddings(self, people, incidents):
        """GCN embeddings for (units..., incidents...) with the training featurizer, or (None, None)."""
        if not self.neural or not people or not incidents:
            return None, None
        try:
            import torch
            from resqnet.core.dispatch_rounds import straight_line_km
            from resqnet.inference import featurize

            dist = straight_line_km(people, incidents)
            opn = {i["id"]: open_slots(target_team(i["type"], i["severity"]), i.get("assigned_agencies", [])) for i in incidents}
            with torch.no_grad():
                # the GCN may be on CUDA (NeuralScorer.try_load); the featurizer builds CPU tensors
                try:
                    dev = next(self.neural.gcn.parameters()).device
                except (AttributeError, StopIteration, TypeError):
                    dev = "cpu"
                return featurize.embeddings(self.neural.gcn, people, incidents, dist, opn, device=dev), dist
        except Exception:
            log.exception("embedding failed; dispatching without the neural scorer")
            return None, None

    # ---------------------------------------------------------------- dispatch
    def dispatch(self, matches):
        events, count = [], 0
        for attempt in range(3):
            try:
                with write_txn() as conn:
                    for m in matches:
                        inc, person = m["incident"], m["personnel"]
                        meta = {person["id"]: {
                            "dist_km": m.get("dist_km"), "score": float(m.get("score", 0)),
                            "round": m.get("round"), "marginal_synergy": float(m.get("marginal_synergy", 0)),
                            "neural_term": float(m.get("neural_term", 0)), "decision_layer": self.decision_layer,
                            "trust_state": inc.get("trust_state"),
                        }}
                        try:
                            _, ev = assignments.create(conn, inc["id"], [person["id"]], "ai",
                                                       decision_layer=self.decision_layer, meta=meta)
                        except assignments.AssignmentError:
                            continue  # unit taken or incident closed since the snapshot
                        events += ev
                        count += 1
                break
            except Exception as exc:
                if "locked" in str(exc).lower() and attempt < 2:
                    time.sleep(0.2 * 2 ** attempt)
                    events, count = [], 0
                    continue
                raise
        for name, payload in events:
            realtime.emit(name, payload, audience="ops")
        return count

    def run_cycle(self):
        try:
            incidents, people = self.snapshot()
            if not incidents:
                self.idle_cycles += 1
                if self.idle_cycles >= IDLE_RESET_CYCLES and self.neural:
                    self.neural.reset_episode()
                return 0
            self.idle_cycles = 0
            if not people:
                return 0
            with db() as conn:
                excluded = assignments.recently_declined_pairs(conn, Config.DECLINE_COOLDOWN_MINUTES)
                excluded |= assignments.served_pairs(conn)
            matches = self.allocate(incidents, people, excluded)
            n = self.dispatch(matches) if matches else 0
            if n:
                log.info("dispatched units", extra={"count": n, "incidents": len(incidents)})
            return n
        except Exception:
            log.exception("dispatch cycle error")
            return 0

    def start_loop(self):
        log.info("listening", extra={"poll_seconds": POLL_INTERVAL_SECONDS})
        try:
            while True:
                self.run_cycle()
                time.sleep(POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            log.info("stopped")


if __name__ == "__main__":
    from logging_setup import configure_logging

    configure_logging()
    AIDispatchWorker().start_loop()
