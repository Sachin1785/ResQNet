/*
 * SOS bundle generator for the ResQNet anycast experiments.
 *
 * Differences from ONE's MessageEventGenerator:
 *   - origin = uniformly random NON-gateway host, chosen when the event fires (so the same settings work
 *     whatever the number of hosts); destination = a random gateway host. The destination is only a
 *     placeholder: GatewayAnycastRouter delivers to ANY gateway.
 *   - each bundle gets a priority (P0/P1/P2) from priorityMix, stored as message property
 *     GatewayAnycastRouter.P_PRIORITY; TTL, lifetime and copy budget follow from it in the router.
 *   - either a fixed number of bundles at uniform integer times in [time0, time1) (like the Python
 *     simulator's crosscheck), or intervals drawn uniformly from [interval0, interval1].
 *   - dead hosts can still be chosen as origin (the message counts as created and is never delivered),
 *     so that the message schedule is identical for every protocol with the same seed.
 *
 * Settings (namespace EventsN):
 *   class = ResQNetMessageGenerator
 *   nrofMessages = 60            (optional; if absent or 0, interval is used)
 *   interval = 60, 120           (seconds, used when nrofMessages is absent)
 *   time = 0, 1800               (creation window; default 0, Scenario.endTime)
 *   priorityMix = 0.5, 0.3, 0.2  (P0, P1, P2 weights)
 *   size = 2000                  (bytes; or three values for P0, P1, P2)
 *   prefix = M
 *   rngSeed = ...                (default: MovementModel.rngSeed, so it follows the run's seed)
 *
 * UNSURE ONE API: ExternalEvent(double) constructor and processEvent(World) signature, World.getHosts(),
 * EventQueue {nextEvent(), nextEventsTime()}; Settings.getSetting resolves run-index arrays.
 */
package input;

import core.DTNHost;
import core.Message;
import core.Settings;
import core.SettingsError;
import core.World;
import routing.GatewayAnycastRouter;
import routing.MessageRouter;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Random;

public class ResQNetMessageGenerator implements EventQueue {

    private final List<CreateEvent> events = new ArrayList<CreateEvent>();
    private int next = 0;
    private final Random hostRng;
    private List<DTNHost> origins = null;
    private List<DTNHost> gateways = null;

    public ResQNetMessageGenerator(Settings s) {
        String prefix = s.contains("prefix") ? s.getSetting("prefix").trim() : "M";
        long seed;
        if (s.contains("rngSeed")) {
            seed = (long) Double.parseDouble(s.getSetting("rngSeed").trim());
        } else {
            Settings mm = new Settings("MovementModel");
            seed = mm.contains("rngSeed") ? (long) Double.parseDouble(mm.getSetting("rngSeed").trim()) : 0;
        }
        Random timeRng = new Random(seed * 7919L + 17);
        Random prioRng = new Random(seed * 7919L + 23);
        this.hostRng = new Random(seed * 7919L + 29);

        double[] mix = csv(s, "priorityMix", new double[] {0.5, 0.3, 0.2});
        double[] sizes = csv(s, "size", new double[] {2000});
        if (sizes.length == 1) {
            sizes = new double[] {sizes[0], sizes[0], sizes[0]};
        }
        double endTime = 0;
        Settings sc = new Settings("Scenario");
        if (sc.contains("endTime")) {
            endTime = Double.parseDouble(sc.getSetting("endTime").trim());
        }
        double[] window = csv(s, "time", new double[] {0, endTime});
        if (window.length < 2) {
            throw new SettingsError("Events time needs two values: start, end");
        }

        List<Double> times = new ArrayList<Double>();
        int n = s.contains("nrofMessages") ? (int) Double.parseDouble(s.getSetting("nrofMessages").trim()) : 0;
        if (n > 0) {
            int lo = (int) Math.ceil(window[0]);
            int hi = (int) Math.ceil(window[1]);
            for (int i = 0; i < n; i++) {
                times.add((double) (lo + timeRng.nextInt(Math.max(1, hi - lo)))); // integer seconds in [lo, hi)
            }
            Collections.sort(times);
        } else {
            double[] iv = csv(s, "interval", new double[] {60, 120});
            double hiI = iv.length > 1 ? iv[1] : iv[0];
            double t = window[0] + iv[0] + (hiI - iv[0]) * timeRng.nextDouble();
            while (t <= window[1]) {
                times.add(t);
                t += iv[0] + (hiI - iv[0]) * timeRng.nextDouble();
            }
        }
        double tot = 0;
        for (double w : mix) {
            tot += w;
        }
        for (int k = 0; k < times.size(); k++) {
            double u = prioRng.nextDouble() * tot;
            int p = 0;
            double acc = 0;
            for (int i = 0; i < mix.length && i < GatewayAnycastRouter.NPRIO; i++) {
                acc += mix[i];
                p = i;
                if (u < acc) {
                    break;
                }
            }
            events.add(new CreateEvent(this, times.get(k), prefix + (k + 1), (int) sizes[Math.min(p, sizes.length - 1)], p));
        }
    }

    private static double[] csv(Settings s, String key, double[] def) {
        if (!s.contains(key)) {
            return def;
        }
        String[] parts = s.getSetting(key).split(",");
        double[] out = new double[parts.length];
        for (int i = 0; i < parts.length; i++) {
            out[i] = Double.parseDouble(parts[i].trim());
        }
        return out;
    }

    public ExternalEvent nextEvent() {
        if (next >= events.size()) {
            return new ExternalEvent(Double.MAX_VALUE);
        }
        return events.get(next++);
    }

    public double nextEventsTime() {
        return next < events.size() ? events.get(next).getTime() : Double.MAX_VALUE;
    }

    private void classifyHosts(World world) {
        origins = new ArrayList<DTNHost>();
        gateways = new ArrayList<DTNHost>();
        boolean anyAnycast = false;
        for (DTNHost h : world.getHosts()) {
            MessageRouter r = h.getRouter();
            if (r instanceof GatewayAnycastRouter) {
                anyAnycast = true;
                if (((GatewayAnycastRouter) r).isGateway()) {
                    gateways.add(h);
                    continue;
                }
            }
            origins.add(h);
        }
        if (!anyAnycast || gateways.isEmpty()) {
            System.err.println("ResQNetMessageGenerator: no gateway hosts found (check GatewayAnycast.gatewayGroups)");
        }
    }

    /** One bundle creation; hosts are picked when it fires. */
    static final class CreateEvent extends ExternalEvent {
        private static final long serialVersionUID = 1L;
        private final transient ResQNetMessageGenerator gen;
        private final String id;
        private final int size;
        private final int priority;

        CreateEvent(ResQNetMessageGenerator gen, double time, String id, int size, int priority) {
            super(time);
            this.gen = gen;
            this.id = id;
            this.size = size;
            this.priority = priority;
        }

        @Override
        public void processEvent(World world) {
            if (gen.origins == null) {
                gen.classifyHosts(world);
            }
            if (gen.origins.isEmpty()) {
                return;
            }
            DTNHost from = gen.origins.get(gen.hostRng.nextInt(gen.origins.size()));
            DTNHost to = gen.gateways.isEmpty() ? from : gen.gateways.get(gen.hostRng.nextInt(gen.gateways.size()));
            Message m = new Message(from, to, id, size);
            m.updateProperty(GatewayAnycastRouter.P_PRIORITY, priority);
            from.createNewMessage(m);
        }

        @Override
        public String toString() {
            return "ResQNetCreate @" + getTime() + " " + id + " P" + priority;
        }
    }
}
