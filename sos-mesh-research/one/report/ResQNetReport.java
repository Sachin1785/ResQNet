/*
 * Per-run raw output for the ResQNet SOS mesh experiments (spec section 7 metrics are computed later by
 * sos-mesh-research/one/parse_reports.py from these rows).
 *
 * Output: <Report.reportDir>/<Scenario.name>_ResQNetReport.txt, a CSV file with a record type in the
 * first column. Each record type is preceded by a header row whose first field is "h_<type>":
 *   meta  : key, value           (method, experiment, sweep, seed, end time, ...; last row: complete,1)
 *   msg   : one row per created bundle: msg_id, priority, created, delivered_time, hops, origin, gateway
 *           (delivered_time/hops/gateway empty if never delivered; delivery = first reception by any gateway)
 *   host  : one row per host: energy, battery, death time, awake seconds, mean buffer occupancy, tx/rx and
 *           drop counters by cause
 *   count : name, value          (run totals: transmissions by priority, aborted, drops by cause/priority)
 *
 * Keep MessageStatsReport enabled as well; parse_reports.py cross-checks created/delivered counts.
 *
 * UNSURE ONE API: Report() no-arg construction with init() overriding (same pattern as
 * MessageStatsReport), protected write(String) and getSimTime(), SimScenario.getInstance().getHosts().
 */
package report;

import core.DTNHost;
import core.Message;
import core.MessageListener;
import core.Settings;
import core.SimScenario;
import routing.GatewayAnycastRouter;
import routing.MessageRouter;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

public class ResQNetReport extends Report implements MessageListener {

    private static final class Rec {
        String id;
        int priority;
        double created;
        double delivered = -1;
        int hops = -1;
        int origin;
        int gatewayAddr = -1;
    }

    private Map<String, Rec> msgs;
    private long[] relayedByPrio;
    private long started, aborted, relayed, dropped, removed;

    public ResQNetReport() {
        init();
    }

    @Override
    protected void init() {
        super.init();
        msgs = new LinkedHashMap<String, Rec>();
        relayedByPrio = new long[GatewayAnycastRouter.NPRIO];
        started = 0;
        aborted = 0;
        relayed = 0;
        dropped = 0;
        removed = 0;
    }

    // ---------------------------------------------------------------- MessageListener
    public void newMessage(Message m) {
        Rec r = new Rec();
        r.id = m.getId();
        r.priority = GatewayAnycastRouter.priorityOf(m);
        r.created = m.getCreationTime();
        r.origin = m.getFrom().getAddress();
        msgs.put(r.id, r);
    }

    public void messageTransferStarted(Message m, DTNHost from, DTNHost to) {
        started++;
    }

    public void messageDeleted(Message m, DTNHost where, boolean drop) {
        if (drop) {
            dropped++;
        } else {
            removed++;
        }
    }

    public void messageTransferAborted(Message m, DTNHost from, DTNHost to) {
        aborted++;
    }

    public void messageTransferred(Message m, DTNHost from, DTNHost to, boolean firstDelivery) {
        if (from != to) { // from == to only for a gateway origin uploading its own bundle
            relayed++;
            relayedByPrio[GatewayAnycastRouter.priorityOf(m)]++;
        }
        if (firstDelivery) {
            Rec r = msgs.get(m.getId());
            if (r != null && r.delivered < 0) {
                r.delivered = getSimTime();
                r.hops = m.getHopCount();
                r.gatewayAddr = to.getAddress();
            }
        }
    }

    // ---------------------------------------------------------------- output
    private static String setting(String ns, String key, String def) {
        try {
            Settings s = new Settings(ns);
            return s.contains(key) ? s.getSetting(key).trim() : def;
        } catch (RuntimeException e) {
            return def;
        }
    }

    private static String esc(String v) {
        if (v == null) {
            return "";
        }
        if (v.contains(",") || v.contains("\"")) {
            return "\"" + v.replace("\"", "\"\"") + "\"";
        }
        return v;
    }

    private static String num(double v) {
        if (v == Math.rint(v) && Math.abs(v) < 1e15) {
            return String.valueOf((long) v);
        }
        return String.format(java.util.Locale.ROOT, "%.6f", v);
    }

    private void meta(String k, String v) {
        write("meta," + esc(k) + "," + esc(v));
    }

    private void count(String k, double v) {
        write("count," + k + "," + num(v));
    }

    @Override
    public void done() {
        List<DTNHost> hosts = SimScenario.getInstance().getHosts();
        int nGw = 0;
        for (DTNHost h : hosts) {
            MessageRouter r = h.getRouter();
            if (r instanceof GatewayAnycastRouter && ((GatewayAnycastRouter) r).isGateway()) {
                nGw++;
            }
        }
        write("h_meta,key,value");
        meta("format", "resqnet-one-v1");
        meta("method", setting("ResQNet", "method", ""));
        meta("experiment", setting("ResQNet", "experiment", ""));
        meta("sweep_param", setting("ResQNet", "sweepParam", "none"));
        meta("sweep_value", setting("ResQNet", "sweepValue", "default"));
        meta("seed", setting("MovementModel", "rngSeed", ""));
        meta("scenario", setting("Scenario", "name", ""));
        meta("router", setting("Group", "router", ""));
        meta("end_time", setting("Scenario", "endTime", ""));
        meta("sim_time", num(getSimTime()));
        meta("n_hosts", String.valueOf(hosts.size()));
        meta("n_gateways", String.valueOf(nGw));

        write("h_msg,msg_id,priority,created,delivered_time,hops,origin,gateway");
        for (Rec r : msgs.values()) {
            write("msg," + esc(r.id) + ",P" + r.priority + "," + num(r.created) + ","
                    + (r.delivered >= 0 ? num(r.delivered) : "") + ","
                    + (r.hops >= 0 ? String.valueOf(r.hops) : "") + ","
                    + r.origin + "," + (r.gatewayAddr >= 0 ? String.valueOf(r.gatewayAddr) : ""));
        }

        write("h_host,address,name,is_gateway,battery_init,battery_end,energy,death_time,awake_s,"
                + "occupancy_mean,tx_started,tx_done,tx_aborted,tx_refused,rx_done,evicted,expired,rejected_full,ack_removed");
        long[] ev = new long[3], ex = new long[3], rj = new long[3], txp = new long[3];
        long txStarted = 0, txDone = 0, txAborted = 0, txRefused = 0, rx = 0, ackRemoved = 0;
        for (DTNHost h : hosts) {
            MessageRouter mr = h.getRouter();
            if (!(mr instanceof GatewayAnycastRouter)) {
                write("host," + h.getAddress() + "," + esc(h.toString()) + ",,,,,,,,,,,,,,,,");
                continue;
            }
            GatewayAnycastRouter r = (GatewayAnycastRouter) mr;
            long e = 0, x = 0, j = 0;
            for (int p = 0; p < 3; p++) {
                e += r.getEvicted(p);
                x += r.getExpired(p);
                j += r.getRejectedFull(p);
                ev[p] += r.getEvicted(p);
                ex[p] += r.getExpired(p);
                rj[p] += r.getRejectedFull(p);
                txp[p] += r.getTxDoneByPriority(p);
            }
            txStarted += r.getTxStarted();
            txDone += r.getTxDone();
            txAborted += r.getTxAborted();
            txRefused += r.getTxRefused();
            rx += r.getRxDone();
            ackRemoved += r.getAckRemoved();
            write("host," + h.getAddress() + "," + esc(h.toString()) + "," + (r.isGateway() ? 1 : 0) + ","
                    + num(r.getInitialBattery()) + "," + num(r.battery()) + "," + num(r.getEnergy()) + ","
                    + (r.isDead() ? num(r.getDeathTime()) : "") + "," + num(r.getAwakeSeconds()) + ","
                    + num(r.getMeanOccupancy()) + "," + r.getTxStarted() + "," + r.getTxDone() + ","
                    + r.getTxAborted() + "," + r.getTxRefused() + "," + r.getRxDone() + "," + e + "," + x + "," + j + "," + r.getAckRemoved());
        }

        write("h_count,name,value");
        count("tx_started", txStarted);
        count("tx_done", txDone);
        count("tx_aborted", txAborted);
        count("tx_refused", txRefused);
        count("rx_done", rx);
        count("ack_removed", ackRemoved);
        for (int p = 0; p < 3; p++) {
            count("tx_done_P" + p, txp[p]);
            count("evicted_P" + p, ev[p]);
            count("expired_P" + p, ex[p]);
            count("rejected_full_P" + p, rj[p]);
            count("listener_relayed_P" + p, relayedByPrio[p]);
        }
        count("listener_started", started);
        count("listener_relayed", relayed);
        count("listener_aborted", aborted);
        count("listener_dropped", dropped);
        count("listener_removed", removed);
        count("buffer_capacity", hosts.isEmpty() || !(hosts.get(0).getRouter() instanceof GatewayAnycastRouter)
                ? -1 : ((GatewayAnycastRouter) hosts.get(0).getRouter()).getBufferCapacity());
        meta("complete", "1");
        super.done();
    }
}
