"""Turn phone field-trial logs into the SOS mesh metrics and simulator parameters.

Usage (repo root; the core is standard-library only):

    python -m sim.mesh.analyze_field_logs <log_folder> [--out results/paper-mesh/field/]
        [--clock-offsets offsets.json] [--session-gap-s 1800]
        [--rssi-at-1m -59] [--path-loss-exp 2.5]
    uv run --project research python -m sim.mesh.analyze_field_logs <log_folder> --plots   # adds PDFs

Input: every ``*.csv`` under the folder (recursive). One row per event, header required, columns
(docs/SOS_MESH_PROTOCOL_V2.md section 9):

    ts_ms, node, event, peer, msg_id, priority, bytes, rssi, battery, protocol, detail

``event`` is one of created, contact_start, contact_end, hello, sent, received, rejected, evicted,
expired, uploaded, server_ack, ack_merged, battery. Unknown events are counted and ignored. Blank
fields are allowed. A file may hold one node or many. ``detail`` is free text; ``key=value`` pairs
separated by ``;``, ``,`` or spaces are parsed (keys used: ``session``, ``status``, ``hops``,
``reason``). ``battery`` is a fraction 0..1 (values > 1 are read as percent). ``rssi`` is dBm.

Clocks: phones are not synchronised. Timestamps are used as logged, plus an optional per-node
offset from ``--clock-offsets`` (JSON ``{"node": offset_ms}``, added to ``ts_ms``). Latency uses the
origin's ``created`` time and the gateway's delivery time, so it carries the skew between those two
clocks; negative latencies are counted in ``latency_negative_count``.

Peer identity (best effort): the app names a peer by node id once it read a HELLO from it, else
``tag:<6 hex>`` (advertisement node tag) or, for bundles received on its GATT server, ``addr:<mac>``
(Android connects from a different random address than it advertises with). Before any analysis:
- ``tag:`` peers are rewritten to the node id whose tag (first 3 bytes of SHA-256(node id), spec 10.9) matches,
  among every node id in the logs (``node`` column, and ``peer`` and ``detail node=`` values). Tags shared by
  two ids stay as they are.
- ``addr:`` peers of an observer R are rewritten to node S when the logs show who it was: S has a ``sent``
  row to R with the same msg_id within ``--match-window-s`` (default 60 s) of R's row (strong evidence), or,
  failing that, S is the only node with a ``hello`` row naming R within that window (weak evidence). If the
  strong votes name more than one node, the address is left unresolved.
The rewrite makes both phones' views of a contact use the same pair of ids. ``peer_map.csv`` lists every
mapping with its evidence. The counts are in the summary notes. The original label is kept in
``row['peer_raw']``.

Sessions: rows of a node that logged ``session=<id>`` in ``detail`` belong to that session until the
node logs another ``session=``. Other rows are grouped per protocol and split into sessions wherever
no node logged anything for more than ``--session-gap-s`` seconds (ids ``<protocol>-s01`` ...). The
unit of analysis is (session, protocol).

Definitions (same names and meaning as the simulator, spec section 7):
- created[_pN]: distinct msg_ids with a ``created`` event (priority from that row, else any row).
- delivered[_pN]: created msg_ids with a ``server_ack`` whose status is stored|merged|duplicate;
  if the session has no ``server_ack`` rows at all, an ``uploaded`` row counts instead.
  ``delivered_unknown_origin``: delivered ids that have no ``created`` row in the session.
- delivery_ratio[_pN] = delivered / created.
- latency_{median,p90,mean}_s[_pN] = first delivery ts - created ts, delivered bundles only.
- hops_mean: ``hops=N`` of the first delivery event (or of an ``uploaded`` row of that id).
- transmissions[_p0]: number of ``sent`` rows; tx_per_delivered[_p0] = transmissions / delivered.
- duplicate_deliveries: delivery events beyond the first per msg_id.
- drops_evicted / drops_expired: ``evicted`` / ``expired`` rows; drops_rejected_full: ``rejected`` rows
  whose reason is not ``duplicate``; rejected_total: all ``rejected`` rows.
- battery_drop_per_hour: per node (first - last battery sample) / hours between them, from
  ``battery`` rows spanning >= 60 s; mean over nodes. A battery fraction, NOT the simulator's energy units.
- Contacts: per observer, ``contact_start`` opens (node, peer) and ``contact_end`` closes it; a start
  never closed is closed at that node's last event (``contacts_unclosed``). Both phones' intervals of
  an unordered pair are merged where they overlap into one contact. contacts, contact_duration_mean_s.
- Distributions (distributions.csv): contact_duration_s; inter_contact_s (gap between consecutive
  contacts of the same pair); rssi_dbm (contact_start, hello and received rows);
  throughput_bundles_per_s and bytes_per_s per contact of >= 1 s (``sent`` rows between the two
  endpoints inside the contact / duration).

Outputs in --out: metrics.csv (long format read by sim/mesh/analyze.py), distributions.csv, peer_map.csv,
field_params.json (``params`` is merged into simulator configs by ``--field-params``), summary.md,
and with --plots plots/*.pdf.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import glob
import hashlib
import json
import math
import os
import re
import statistics
from collections import Counter, defaultdict

KNOWN_EVENTS = {"created", "contact_start", "contact_end", "hello", "sent", "received", "rejected", "evicted",
                "expired", "uploaded", "server_ack", "ack_merged", "battery"}
OK_ACK = {"stored", "merged", "duplicate"}
PRIOS = ("P0", "P1", "P2")
METRIC_COLS = ["experiment", "config_hash", "sweep_param", "sweep_value", "seed", "method", "metric", "value"]
_KV = re.compile(r"([A-Za-z_][\w.-]*)\s*=\s*([^;,\s]+)")


# ------------------------------------------------------------------------------------------ helpers
def quantile(xs, q):
    """Linear-interpolation quantile (numpy's default); None for empty input."""
    if not xs:
        return None
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def describe(xs):
    return {"mean": statistics.fmean(xs) if xs else None, "median": quantile(xs, 0.5),
            "p90": quantile(xs, 0.9), "n": len(xs)}


def _float(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def parse_detail(text):
    d = {k.lower(): v for k, v in _KV.findall(text or "")}
    word = (text or "").strip().lower()
    if "status" not in d and word in OK_ACK | {"rejected"}:
        d["status"] = word  # detail may hold just the server status
    return d


# ------------------------------------------------------------------------------------------ reading
def read_logs(folder, offsets):
    files = sorted(glob.glob(os.path.join(folder, "**", "*.csv"), recursive=True))
    rows, unknown, bad = [], Counter(), 0
    for path in files:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for raw in csv.DictReader(fh):
                r = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
                ts = _float(r.get("ts_ms"))
                ev = r.get("event", "").lower()
                if ts is None or not r.get("node"):
                    bad += 1
                    continue
                if ev not in KNOWN_EVENTS:
                    unknown[ev or "<blank>"] += 1
                    continue
                node = r["node"]
                batt = _float(r.get("battery"))
                if batt is not None and batt > 1.0:
                    batt /= 100.0
                prio = r.get("priority", "").upper()
                rows.append({"ts": (ts + float(offsets.get(node, 0))) / 1000.0, "node": node, "event": ev,
                             "peer": r.get("peer", ""), "msg_id": r.get("msg_id", ""),
                             "priority": prio if prio in PRIOS else "", "bytes": _float(r.get("bytes")),
                             "rssi": _float(r.get("rssi")), "battery": batt,
                             "protocol": (r.get("protocol") or "unknown").lower(),
                             "detail": parse_detail(r.get("detail"))})
    rows.sort(key=lambda r: (r["ts"], r["node"]))
    return files, rows, unknown, bad


# ------------------------------------------------------------------------------------------ peer identity
def node_tag(node_id):
    """Advertisement node tag of a node id: first 3 bytes of SHA-256(UTF-8 id) as 6 hex digits (spec 10.9)."""
    return hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:6]


def _is_label(peer):
    return peer.startswith("tag:") or peer.startswith("addr:")


def resolve_peers(rows, window_s=60.0):
    """Rewrites ``tag:`` and ``addr:`` peers to node ids where the logs allow (see module docstring).

    Returns (stats dict, list of mapping rows for peer_map.csv). Keeps the original label in ``peer_raw``.
    """
    ids = {r["node"] for r in rows}
    ids |= {r["peer"] for r in rows if r["peer"] and not _is_label(r["peer"])}
    ids |= {r["detail"]["node"] for r in rows if r["detail"].get("node")}
    by_tag = defaultdict(set)
    for i in ids:
        by_tag[node_tag(i)].add(i)
    tag_map = {t: next(iter(s)) for t, s in by_tag.items() if len(s) == 1}
    stats = Counter()
    mapping = []
    used_tags = {}
    for r in rows:
        r["peer_raw"] = r["peer"]
        if r["peer"].startswith("tag:"):
            t = r["peer"][4:].lower()
            named = r["detail"].get("node")  # contact_end names the node once a HELLO identified it
            if t in tag_map or (named and node_tag(named) == t):
                r["peer"] = tag_map.get(t) or named
                stats["tag_rows_resolved"] += 1
                used_tags[t] = r["peer"]
            else:
                stats["tag_rows_unresolved"] += 1
    for t, i in sorted(used_tags.items()):
        mapping.append({"observer": "*", "label": "tag:" + t, "node": i, "evidence": "node_tag"})

    # addr: peers. Index the senders' view: sent rows by (receiver, msg_id) and successful hello rows by peer.
    sent_by = defaultdict(list)
    hello_by = defaultdict(list)
    for r in rows:
        if r["event"] == "sent" and r["peer"] and r["msg_id"]:
            sent_by[(r["peer"], r["msg_id"])].append((r["ts"], r["node"]))
        elif r["event"] == "hello" and r["peer"] and not _is_label(r["peer"]) and "error" not in r["detail"]:
            hello_by[r["peer"]].append((r["ts"], r["node"]))
    for v in hello_by.values():
        v.sort()
    strong, weak = defaultdict(Counter), defaultdict(set)
    for r in rows:
        if not r["peer"].startswith("addr:"):
            continue
        obs, key = r["node"], (r["node"], r["peer"])
        if r["msg_id"]:
            for ts, sender in sent_by.get((obs, r["msg_id"]), ()):
                if sender != obs and abs(ts - r["ts"]) <= window_s:
                    strong[key][sender] += 1
        hs = hello_by.get(obs, [])
        lo = bisect.bisect_left(hs, (r["ts"] - window_s, ""))
        hi = bisect.bisect_right(hs, (r["ts"] + window_s, "\uffff"))
        weak[key] |= {sender for _, sender in hs[lo:hi] if sender != obs}
    addr_map = {}
    for key in set(strong) | set(weak):
        if strong.get(key):
            if len(strong[key]) == 1:
                addr_map[key] = (next(iter(strong[key])), "sent_match")
            else:
                stats["addr_ambiguous"] += 1
        elif len(weak.get(key, ())) == 1:
            addr_map[key] = (next(iter(weak[key])), "hello_window")
    for r in rows:
        if r["peer"].startswith("addr:"):
            hit = addr_map.get((r["node"], r["peer"]))
            if hit:
                r["peer"] = hit[0]
                stats["addr_rows_resolved"] += 1
            else:
                stats["addr_rows_unresolved"] += 1
    for (obs, label), (node, how) in sorted(addr_map.items()):
        mapping.append({"observer": obs, "label": label, "node": node, "evidence": how})
    return stats, mapping


def assign_sessions(rows, gap_s):
    """Sets row['session']; returns sorted list of (session, protocol) keys."""
    tag = {}
    untagged = defaultdict(list)
    for r in rows:  # rows are time-sorted, so a node's tag carries forward in time
        if "session" in r["detail"]:
            tag[r["node"]] = r["detail"]["session"]
        if r["node"] in tag:
            r["session"] = tag[r["node"]]
        else:
            untagged[r["protocol"]].append(r)
    for proto, rs in untagged.items():
        k, last = 1, None
        for r in rs:
            if last is not None and r["ts"] - last > gap_s:
                k += 1
            last = r["ts"]
            r["session"] = f"{proto}-s{k:02d}"
    return sorted({(r["session"], r["protocol"]) for r in rows})


# ------------------------------------------------------------------------------------------ contacts
def build_contacts(rows):
    """Merged contacts per unordered pair: list of dicts (a, b, start, end, unclosed)."""
    last_ts = defaultdict(float)
    for r in rows:
        last_ts[r["node"]] = max(last_ts[r["node"]], r["ts"])
    open_, per_pair, orphan_ends = {}, defaultdict(list), 0
    for r in rows:
        if r["event"] not in ("contact_start", "contact_end") or not r["peer"]:
            continue
        key = (r["node"], r["peer"])
        pair = tuple(sorted(key))
        if r["event"] == "contact_start":
            if key in open_:  # restart without end: close the previous one here
                per_pair[pair].append([open_[key], r["ts"], False])
            open_[key] = r["ts"]
        elif key in open_:
            per_pair[pair].append([open_.pop(key), r["ts"], False])
        else:
            orphan_ends += 1
    for (node, peer), start in open_.items():
        per_pair[tuple(sorted((node, peer)))].append([start, max(start, last_ts[node]), True])
    contacts = []
    for (a, b), ivs in per_pair.items():
        ivs.sort()
        merged = []
        for s, e, u in ivs:
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
                merged[-1][2] = merged[-1][2] and u  # closed if either side saw the end
            else:
                merged.append([s, e, u])
        contacts += [{"a": a, "b": b, "start": s, "end": e, "unclosed": u} for s, e, u in merged]
    return contacts, orphan_ends


def contact_distributions(contacts, rows):
    sends = defaultdict(list)
    for r in rows:
        if r["event"] == "sent" and r["peer"]:
            sends[tuple(sorted((r["node"], r["peer"])))].append(r)
    dur, inter, thr, bps, thr_multi = [], [], [], [], []
    by_pair = defaultdict(list)
    for c in contacts:
        d = c["end"] - c["start"]
        dur.append(d)
        by_pair[(c["a"], c["b"])].append(c)
        if d >= 1.0:
            inside = [r for r in sends[(c["a"], c["b"])] if c["start"] <= r["ts"] <= c["end"]]
            thr.append(len(inside) / d)
            bps.append(sum(r["bytes"] or 0.0 for r in inside) / d)
            if len(inside) >= 2:
                thr_multi.append(len(inside) / d)
    for cs in by_pair.values():
        cs.sort(key=lambda c: c["start"])
        inter += [n["start"] - p["end"] for p, n in zip(cs, cs[1:]) if n["start"] > p["end"]]
    return {"contact_duration_s": dur, "inter_contact_s": inter, "throughput_bundles_per_s": thr,
            "bytes_per_s": bps}, thr_multi


def battery_drops(rows):
    per_node = defaultdict(list)
    for r in rows:
        if r["event"] == "battery" and r["battery"] is not None:
            per_node[r["node"]].append((r["ts"], r["battery"]))
    out = []
    for samples in per_node.values():
        (t0, b0), (t1, b1) = samples[0], samples[-1]
        if len(samples) >= 2 and t1 - t0 >= 60:
            out.append((b0 - b1) / ((t1 - t0) / 3600.0))
    return out


# ------------------------------------------------------------------------------------------ metrics
def session_metrics(rows):
    m = {}
    prio, created = {}, {}
    for r in rows:
        if r["msg_id"] and r["priority"]:
            prio.setdefault(r["msg_id"], r["priority"])
    for r in rows:
        if r["event"] == "created" and r["msg_id"]:
            if r["msg_id"] not in created:
                created[r["msg_id"]] = r["ts"]
            if r["priority"]:
                prio[r["msg_id"]] = r["priority"]
    has_ack = any(r["event"] == "server_ack" for r in rows)
    deliveries = defaultdict(list)
    hops_any = {}
    for r in rows:
        mid = r["msg_id"]
        if not mid:
            continue
        if r["event"] in ("uploaded", "server_ack", "received") and "hops" in r["detail"]:
            hops_any.setdefault((mid, r["event"]), _float(r["detail"]["hops"]))
        ok = (r["event"] == "server_ack" and r["detail"].get("status", "").lower() in OK_ACK) or \
             (not has_ack and r["event"] == "uploaded")
        if ok:
            deliveries[mid].append(r)
    first = {mid: min(evs, key=lambda r: r["ts"]) for mid, evs in deliveries.items()}
    m["created"] = len(created)
    delivered = [mid for mid in created if mid in first]
    m["delivered"] = len(delivered)
    m["delivered_unknown_origin"] = sum(1 for mid in first if mid not in created)
    m["duplicate_deliveries"] = sum(len(v) - 1 for v in deliveries.values())

    def lat_block(ids, suffix):
        lat = [first[mid]["ts"] - created[mid] for mid in ids]
        m["latency_median_s" + suffix] = quantile(lat, 0.5)
        m["latency_p90_s" + suffix] = quantile(lat, 0.9)
        m["latency_mean_s" + suffix] = statistics.fmean(lat) if lat else None
        return lat

    m["delivery_ratio"] = len(delivered) / len(created) if created else None
    lat_all = lat_block(delivered, "")
    m["latency_negative_count"] = sum(1 for x in lat_all if x < 0)
    for p in PRIOS:
        s = "_" + p.lower()
        c_ids = [mid for mid in created if prio.get(mid) == p]
        d_ids = [mid for mid in c_ids if mid in first]
        m["created" + s], m["delivered" + s] = len(c_ids), len(d_ids)
        m["delivery_ratio" + s] = len(d_ids) / len(c_ids) if c_ids else None
        lat_block(d_ids, s)
    hops = []
    for mid in delivered:
        h = _float(first[mid]["detail"].get("hops"))
        if h is None:
            h = hops_any.get((mid, "uploaded"))
        if h is not None:
            hops.append(h)
    m["hops_mean"] = statistics.fmean(hops) if hops else None
    sent = [r for r in rows if r["event"] == "sent"]
    m["transmissions"] = len(sent)
    m["transmissions_p0"] = sum(1 for r in sent if (r["priority"] or prio.get(r["msg_id"])) == "P0")
    m["tx_per_delivered"] = m["transmissions"] / m["delivered"] if m["delivered"] else None
    m["tx_per_delivered_p0"] = m["transmissions_p0"] / m["delivered_p0"] if m["delivered_p0"] else None
    ev = Counter(r["event"] for r in rows)
    rejected = [r for r in rows if r["event"] == "rejected"]
    m["drops_evicted"], m["drops_expired"] = ev["evicted"], ev["expired"]
    m["rejected_total"] = len(rejected)
    m["drops_rejected_full"] = sum(1 for r in rejected if r["detail"].get("reason", "").lower() != "duplicate")
    drops = battery_drops(rows)
    m["battery_drop_per_hour"] = statistics.fmean(drops) if drops else None
    contacts, _ = build_contacts(rows)
    m["contacts"] = len(contacts)
    m["contacts_unclosed"] = sum(1 for c in contacts if c["unclosed"])
    m["contact_duration_mean_s"] = statistics.fmean([c["end"] - c["start"] for c in contacts]) if contacts else None
    m["nodes"] = len({r["node"] for r in rows})
    return m


# ------------------------------------------------------------------------------------------ outputs
def fit_params(all_rows, all_dists, thr_multi, args, notes):
    params = {}
    if len(thr_multi) >= 5:
        params["link_capacity"] = quantile(thr_multi, 0.5)
        notes.append(f"link_capacity = median bundles/s over {len(thr_multi)} contacts with >= 2 sends.")
    else:
        notes.append(f"link_capacity omitted: {len(thr_multi)} contacts with >= 2 sends (need >= 5).")
    start_rssi = [r["rssi"] for r in all_rows if r["event"] == "contact_start" and r["rssi"] is not None]
    if len(start_rssi) >= 10:
        p10 = quantile(start_rssi, 0.1)
        params["ble_range"] = 10 ** ((args.rssi_at_1m - p10) / (10 * args.path_loss_exp))
        notes.append(f"ble_range is an ESTIMATE from a log-distance path-loss model: d = 10^((RSSI_1m - RSSI_p10)/"
                     f"(10 n)) with RSSI_1m = {args.rssi_at_1m} dBm, n = {args.path_loss_exp}, RSSI_p10 = {p10:.1f} dBm "
                     f"(10th percentile of {len(start_rssi)} contact_start RSSI values). Calibrate RSSI_1m per phone model "
                     "and check against measured distances before using it in the paper.")
    else:
        notes.append(f"ble_range omitted: {len(start_rssi)} contact_start rows with RSSI (need >= 10).")
    return params


def write_plots(out, dists):
    import matplotlib  # lazy: only with --plots
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    pdir = os.path.join(out, "plots")
    os.makedirs(pdir, exist_ok=True)
    for kind, xlabel in (("contact_duration_s", "Contact duration (s)"), ("inter_contact_s", "Inter-contact time (s)"),
                         ("throughput_bundles_per_s", "Throughput (bundles/s)")):
        fig, ax = plt.subplots(figsize=(4.5, 3.2))
        for method, by_kind in sorted(dists.items()):
            xs = sorted(by_kind.get(kind, []))
            if xs:
                ax.step(xs, [(i + 1) / len(xs) for i in range(len(xs))], where="post", label=method)
        ax.set_xlabel(xlabel)
        ax.set_ylabel("CDF")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(os.path.join(pdir, f"{kind}_cdf.pdf"))
        plt.close(fig)
    fig, ax = plt.subplots(figsize=(4.5, 3.2))
    for method, by_kind in sorted(dists.items()):
        if by_kind.get("rssi_dbm"):
            ax.hist(by_kind["rssi_dbm"], bins=30, alpha=0.5, label=method)
    ax.set_xlabel("RSSI (dBm)")
    ax.set_ylabel("Count")
    ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(pdir, "rssi_hist.pdf"))
    plt.close(fig)


def _fmt(v, d=3):
    return "--" if v is None else (f"{v:.{d}f}" if isinstance(v, float) else str(v))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--out", default=os.path.join("results", "paper-mesh", "field"))
    ap.add_argument("--clock-offsets", help="JSON {node: offset_ms} added to ts_ms")
    ap.add_argument("--session-gap-s", type=float, default=1800.0)
    ap.add_argument("--rssi-at-1m", type=float, default=-59.0)
    ap.add_argument("--path-loss-exp", type=float, default=2.5)
    ap.add_argument("--match-window-s", type=float, default=60.0,
                    help="time window for mapping addr: peers to the sender's sent/hello rows")
    ap.add_argument("--plots", action="store_true", help="write CDF PDFs (needs matplotlib)")
    args = ap.parse_args(argv)

    offsets = json.load(open(args.clock_offsets, encoding="utf-8")) if args.clock_offsets else {}
    files, rows, unknown, bad = read_logs(args.folder, offsets)
    if not rows:
        raise SystemExit(f"no usable rows in {len(files)} CSV files under {args.folder}")
    peer_stats, peer_map = resolve_peers(rows, args.match_window_s)
    keys = assign_sessions(rows, args.session_gap_s)
    notes = ["Phone clocks are not synchronised; latencies include clock skew between origin and gateway"
             + (" (per-node offsets applied from --clock-offsets)." if offsets else ".")]
    if peer_stats:
        notes.append("Peer labels (best effort, see peer_map.csv): "
                     f"tag: rows resolved {peer_stats['tag_rows_resolved']}, unresolved {peer_stats['tag_rows_unresolved']}; "
                     f"addr: rows resolved {peer_stats['addr_rows_resolved']}, unresolved {peer_stats['addr_rows_unresolved']}"
                     + (f"; {peer_stats['addr_ambiguous']} addresses left unresolved because the sent rows named "
                        "several senders" if peer_stats["addr_ambiguous"] else "") + ".")
    if unknown:
        notes.append("Ignored unknown events: " + ", ".join(f"{k} x{v}" for k, v in sorted(unknown.items())))
    if bad:
        notes.append(f"Skipped {bad} rows without a numeric ts_ms or a node.")
    os.makedirs(args.out, exist_ok=True)

    metric_rows, dist_rows, summary_rows = [], [], []
    by_method_dists = defaultdict(lambda: defaultdict(list))
    all_thr_multi, orphan_total = [], 0
    for idx, (session, proto) in enumerate(keys):
        rs = [r for r in rows if r["session"] == session and r["protocol"] == proto]
        m = session_metrics(rs)
        summary_rows.append((session, proto, m))
        for name, val in m.items():
            if val is not None:
                metric_rows.append(["field", session, "session", session, idx, proto, name, val])
        contacts, orphans = build_contacts(rs)
        orphan_total += orphans
        dists, thr_multi = contact_distributions(contacts, rs)
        all_thr_multi += thr_multi
        dists["rssi_dbm"] = [r["rssi"] for r in rs if r["rssi"] is not None
                             and r["event"] in ("contact_start", "hello", "received")]
        for kind, vals in dists.items():
            by_method_dists[proto][kind] += vals
            dist_rows += [[session, proto, kind, v] for v in vals]
    if orphan_total:
        notes.append(f"{orphan_total} contact_end rows had no matching contact_start and were ignored.")

    with open(os.path.join(args.out, "metrics.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(METRIC_COLS)
        w.writerows(metric_rows)
    with open(os.path.join(args.out, "distributions.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["session", "method", "kind", "value"])
        w.writerows(dist_rows)
    with open(os.path.join(args.out, "peer_map.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["observer", "label", "node", "evidence"])
        w.writeheader()
        w.writerows(peer_map)

    pooled = defaultdict(list)
    for by_kind in by_method_dists.values():
        for kind, vals in by_kind.items():
            pooled[kind] += vals
    params = fit_params(rows, pooled, all_thr_multi, args, notes)
    observed = {k: describe(pooled.get(k, [])) for k in
                ("contact_duration_s", "inter_contact_s", "rssi_dbm", "throughput_bundles_per_s")}
    observed["battery_drop_per_hour"] = describe(battery_drops(rows))
    fp = {"schema": "resqnet-field-params/1",
          "source": {"folder": os.path.abspath(args.folder), "files": len(files), "sessions": len(keys),
                     "nodes": len({r["node"] for r in rows})},
          "params": params, "observed": observed, "notes": notes}
    with open(os.path.join(args.out, "field_params.json"), "w", encoding="utf-8") as fh:
        json.dump(fp, fh, indent=2)

    cols = [("created", 0), ("delivered", 0), ("delivery_ratio", 3), ("delivery_ratio_p0", 3),
            ("latency_median_s", 1), ("latency_p90_s", 1), ("transmissions", 0), ("tx_per_delivered", 2),
            ("battery_drop_per_hour", 3), ("contacts", 0), ("contact_duration_mean_s", 1)]
    lines = ["# Field-trial summary", "", f"Generated by `sim/mesh/analyze_field_logs.py` from {len(files)} files, "
             f"{len(rows)} events, {fp['source']['nodes']} nodes, {len(keys)} session(s).", "",
             "## Per session", "", "| Session | Protocol | " + " | ".join(c for c, _ in cols) + " |",
             "|---|---|" + "---|" * len(cols)]
    for session, proto, m in summary_rows:
        lines.append(f"| {session} | {proto} | " + " | ".join(_fmt(m.get(c), d) for c, d in cols) + " |")
    lines += ["", "## Observed distributions (all sessions pooled)", "", "| Quantity | n | mean | median | p90 |",
              "|---|---|---|---|---|"]
    for k, v in observed.items():
        lines.append(f"| {k} | {v['n']} | {_fmt(v['mean'])} | {_fmt(v['median'])} | {_fmt(v['p90'])} |")
    lines += ["", "## Fitted simulator parameters", "", "```json", json.dumps(params, indent=2), "```", "", "## Notes", ""]
    lines += [f"- {n}" for n in notes]
    with open(os.path.join(args.out, "summary.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    if args.plots:
        write_plots(args.out, by_method_dists)
    print(f"wrote {args.out}: metrics.csv ({len(metric_rows)} rows), distributions.csv ({len(dist_rows)} rows), "
          f"field_params.json, peer_map.csv, summary.md" + (", plots/" if args.plots else ""))


if __name__ == "__main__":
    main()
