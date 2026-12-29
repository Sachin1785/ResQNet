/*
 * ResQNet SOS mesh, ONE simulator side (docs/SOS_MESH_PROTOCOL_V2.md).
 *
 * Shared base for every protocol compared in spec section 6, so that all of them run under the same
 * rules and only the forwarding decision differs:
 *
 *   - anycast delivery: a bundle is delivered when ANY gateway receives it (ONE's own messages have a
 *     single destination; the destination field is ignored here). The first gateway reception of a
 *     message id in the whole run is reported to MessageListeners with firstDelivery = true, so
 *     MessageStatsReport and ResQNetReport count each message once.
 *   - ACKs (anti-packets, spec 4.2 step 2): delivered ids are merged at contact start when acks are on.
 *   - store: count-based capacity (BUFFER_CAPACITY), lifetime expiry per priority, drop causes
 *     (evicted, expired, rejected_full). Eviction policy is chosen by the subclass.
 *   - gateway score (spec 4.1), tracked for every protocol (PRoPHET/MaxProp/ResQNet use it).
 *   - wake schedule (spec 4.7) and energy/battery model (spec section 7), node death.
 *
 * Settings are read from "<RouterClassSimpleName>.<key>" first, then "GatewayAnycast.<key>", then the
 * spec default. See sos-mesh-research/README.md for the full key list.
 *
 * UNSURE ONE API (check these first if compilation fails; written against akeranen/the-one master, v1.6):
 *   - MessageRouter.removeFromIncomingBuffer(String, DTNHost), isIncomingMessage(String),
 *     addToMessages(Message, boolean), removeFromMessages(String) are assumed protected (same package).
 *   - MessageRouter.init(DTNHost, List<MessageListener>) is assumed public and overridable.
 *   - ActiveRouter.transferDone(Connection) / transferAborted(Connection) assumed protected hooks.
 *   - core.DTNSim.registerForReset(String) + public static reset() idiom for batch runs.
 *   - DTNHost.toString() returns groupId + address (used to find the host's group).
 */
package routing;

import core.Connection;
import core.DTNHost;
import core.DTNSim;
import core.Message;
import core.MessageListener;
import core.Settings;
import core.SettingsError;
import core.SimClock;
import core.SimError;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;

public abstract class GatewayAnycastRouter extends ActiveRouter {

    public static final String NS = "GatewayAnycast";

    /** Message properties (all Integer). */
    public static final String P_PRIORITY = "rq_priority"; // 0 = P0, 1 = P1, 2 = P2
    public static final String P_TTL = "rq_ttl";           // hop limit fixed at creation
    public static final String P_COPIES = "rq_copies";     // remaining copy budget held by this node
    public static final String P_GIVE = "rq_give";         // copies handed to the receiver of the current transfer

    public static final int NPRIO = 3;

    /** Buffer eviction policies. */
    public static final int BUF_FIFO = 0;     // drop the oldest created_at among stored + incoming (incoming oldest: reject)
    public static final int BUF_PRIORITY = 1; // spec 4.6
    public static final int BUF_MAXPROP = 2;  // drop highest hop count (highest cost), ties oldest; may reject incoming

    /** Transfer kinds (sender-side bookkeeping). */
    protected static final int T_GATEWAY = 0;
    protected static final int T_REPLICATE = 1; // sender keeps its copy, copies unchanged
    protected static final int T_SPRAY = 2;     // sender keeps copies - give
    protected static final int T_FOCUS = 3;     // custody moves: sender deletes after success

    // ------------------------------------------------------------------ run-global delivery registry
    private static final Set<String> DELIVERED_GLOBAL = new HashSet<String>();
    private static double registryClock = -1;

    static {
        DTNSim.registerForReset(GatewayAnycastRouter.class.getCanonicalName());
        reset();
    }

    /** Called by ONE between batch runs (DTNSim.registerForReset idiom). */
    public static void reset() {
        DELIVERED_GLOBAL.clear();
        registryClock = -1;
    }

    /** True iff this is the first gateway reception of id in this run. */
    private static boolean registerGlobalDelivery(String id) {
        double now = SimClock.getTime();
        if (now + 1e-9 < registryClock) {
            DELIVERED_GLOBAL.clear(); // defensive: a new run started without reset()
        }
        registryClock = now;
        return DELIVERED_GLOBAL.add(id);
    }

    // ------------------------------------------------------------------ configuration
    /** Immutable configuration shared by the prototype and its replicas. */
    protected static final class Cfg {
        final String ns;
        int[] ttlHops = {12, 6, 3};
        double[] lifetime = {21600, 10800, 3600};
        int[] copyBudgets = {32, 8, 4};
        double[] baseForwardP = {1.0, 0.6, 0.3};
        int densityKnee = 3;
        double batteryRelayMin = 0.20;
        double burstContactS = 30;
        double gwPInit = 0.75, gwBeta = 0.25, gwGamma = 0.98, gwAgingUnitS = 30;
        double focusDelta = 0.10;
        int bufferCapacity = 200;
        int ackCache = 2000;
        int ackExchange = 256; // most recent delivered ids sent in one ACK merge
        int dutyPeriodS = 10;
        double dutyCycleFraction = 0.3;
        double txCost = 1.0, rxCost = 0.4, awakeCost = 0.02, sleepCost = 0.002;
        double batteryCapacity = 400;
        double batteryInitMin = 0.2, batteryInitMax = 1.0;
        boolean gatewaysUseBattery = false;
        boolean acks = true;
        boolean dutyCycle = true;
        boolean perLinkTransfers = false;
        boolean priorityOrder = false; // baselines' send order: false = oldest first (Python), true = priority then oldest
        double[] priorityMix = {0.5, 0.3, 0.2};
        long seed = 0;
        Set<String> gatewayGroups = new HashSet<String>();

        Cfg(String routerNs) {
            this.ns = routerNs;
            Settings own = new Settings(routerNs);
            Settings shared = new Settings(NS);
            ttlHops = ints(own, shared, "ttlHops", ttlHops);
            lifetime = doubles(own, shared, "lifetime", lifetime);
            copyBudgets = ints(own, shared, "copyBudgets", copyBudgets);
            baseForwardP = doubles(own, shared, "baseForwardP", baseForwardP);
            densityKnee = (int) num(own, shared, "densityKnee", densityKnee);
            batteryRelayMin = num(own, shared, "batteryRelayMin", batteryRelayMin);
            burstContactS = num(own, shared, "burstContactS", burstContactS);
            gwPInit = num(own, shared, "gwPInit", gwPInit);
            gwBeta = num(own, shared, "gwBeta", gwBeta);
            gwGamma = num(own, shared, "gwGamma", gwGamma);
            gwAgingUnitS = num(own, shared, "gwAgingUnitS", gwAgingUnitS);
            focusDelta = num(own, shared, "focusDelta", focusDelta);
            bufferCapacity = (int) num(own, shared, "bufferCapacity", bufferCapacity);
            ackCache = (int) num(own, shared, "ackCache", ackCache);
            ackExchange = (int) num(own, shared, "ackExchange", ackExchange);
            dutyPeriodS = (int) num(own, shared, "dutyPeriodS", dutyPeriodS);
            dutyCycleFraction = num(own, shared, "dutyCycleFraction", dutyCycleFraction);
            txCost = num(own, shared, "txCost", txCost);
            rxCost = num(own, shared, "rxCost", rxCost);
            awakeCost = num(own, shared, "awakeCost", awakeCost);
            sleepCost = num(own, shared, "sleepCost", sleepCost);
            batteryCapacity = num(own, shared, "batteryCapacity", batteryCapacity);
            double[] bi = doubles(own, shared, "batteryInit", new double[] {batteryInitMin, batteryInitMax});
            batteryInitMin = bi[0];
            batteryInitMax = bi.length > 1 ? bi[1] : bi[0];
            gatewaysUseBattery = bool(own, shared, "gatewaysUseBattery", gatewaysUseBattery);
            acks = bool(own, shared, "acks", acks);
            dutyCycle = bool(own, shared, "dutyCycle", dutyCycle);
            perLinkTransfers = bool(own, shared, "perLinkTransfers", perLinkTransfers);
            priorityOrder = bool(own, shared, "priorityOrder", priorityOrder);
            priorityMix = doubles(own, shared, "priorityMix", priorityMix);
            String gg = str(own, shared, "gatewayGroups", "gw");
            for (String g : gg.split(",")) {
                if (g.trim().length() > 0) {
                    gatewayGroups.add(g.trim());
                }
            }
            String seedStr = str(own, shared, "rngSeed", null);
            if (seedStr == null) {
                Settings mm = new Settings("MovementModel");
                seedStr = mm.contains("rngSeed") ? mm.getSetting("rngSeed") : "0";
            }
            seed = (long) Double.parseDouble(seedStr.trim());
        }
    }

    // Settings helpers: own namespace first, then GatewayAnycast, then default. Values are parsed here
    // (not with Settings.getInt etc.) so that default-value overloads of the Settings API are not needed.
    protected static String str(Settings own, Settings shared, String key, String def) {
        if (own != null && own.contains(key)) {
            return own.getSetting(key).trim();
        }
        if (shared != null && shared.contains(key)) {
            return shared.getSetting(key).trim();
        }
        return def;
    }

    protected static double num(Settings own, Settings shared, String key, double def) {
        String v = str(own, shared, key, null);
        if (v == null) {
            return def;
        }
        try {
            return Double.parseDouble(v);
        } catch (NumberFormatException e) {
            throw new SettingsError("Not a number for " + key + ": " + v);
        }
    }

    protected static boolean bool(Settings own, Settings shared, String key, boolean def) {
        String v = str(own, shared, key, null);
        if (v == null) {
            return def;
        }
        v = v.toLowerCase();
        if (v.equals("true") || v.equals("1") || v.equals("on") || v.equals("yes")) {
            return true;
        }
        if (v.equals("false") || v.equals("0") || v.equals("off") || v.equals("no")) {
            return false;
        }
        throw new SettingsError("Not a boolean for " + key + ": " + v);
    }

    protected static double[] doubles(Settings own, Settings shared, String key, double[] def) {
        String v = str(own, shared, key, null);
        if (v == null) {
            return def.clone();
        }
        String[] parts = v.split(",");
        double[] out = new double[parts.length];
        for (int i = 0; i < parts.length; i++) {
            out[i] = Double.parseDouble(parts[i].trim());
        }
        if (def.length == NPRIO && out.length == 1) {
            return new double[] {out[0], out[0], out[0]};
        }
        return out;
    }

    protected static int[] ints(Settings own, Settings shared, String key, int[] def) {
        double[] d = doubles(own, shared, key, toDoubles(def));
        int[] out = new int[d.length];
        for (int i = 0; i < d.length; i++) {
            out[i] = (int) Math.round(d[i]);
        }
        return out;
    }

    private static double[] toDoubles(int[] a) {
        double[] d = new double[a.length];
        for (int i = 0; i < a.length; i++) {
            d[i] = a[i];
        }
        return d;
    }

    // ------------------------------------------------------------------ per-contact state
    protected static final class ContactState {
        final double start;
        boolean helloDone = false;
        final Map<String, Boolean> draws = new HashMap<String, Boolean>(); // spec 4.5: once per bundle per contact
        // bundles already decided in this contact (sent, or refused by the peer): not resent this contact
        final Set<String> refused = new HashSet<String>();
        double peerPreScore = 0;  // peer's gateway score before this contact's update (spec 4.1)
        double selfPostScore = 0; // this node's score right after this contact's update

        ContactState(double start) {
            this.start = start;
        }
    }

    /** One planned transfer. */
    protected static final class Transfer {
        final int kind;
        final int give;

        Transfer(int kind, int give) {
            this.kind = kind;
            this.give = give;
        }
    }

    // ------------------------------------------------------------------ fields
    protected final Cfg cfg;
    protected final boolean groupGatewayFlag; // GroupN.gateway = true
    protected int bufferPolicy = BUF_FIFO;

    private List<MessageListener> listeners;
    private boolean gateway;
    private double battery0 = 1.0;
    private double energyUsed = 0;
    private boolean dead = false;
    private double deathTime = -1;
    private double gw = 0, gwT = 0;
    private LinkedHashSet<String> delivered;
    private Map<Connection, ContactState> contacts;
    private Map<String, Transfer> pending;
    protected Random rng;
    private double lastTick = 0;
    private int wakePhase = 0; // random per node, in [0, DUTY_PERIOD_S)
    private final Set<String> copyLocked = new HashSet<String>(); // bundles with a copy-changing transfer in flight

    // cached store summary (recomputed when dirty)
    private boolean storeDirty = true;
    private int cachedSize = -1;
    private boolean cachedHasP0 = false;
    private double cachedNextExpiry = Double.MAX_VALUE;

    // statistics
    private long created = 0, txStarted = 0, txDone = 0, txAborted = 0, txRefused = 0, rxDone = 0, ackRemoved = 0;
    private final long[] txDoneByPrio = new long[NPRIO];
    private final long[] evicted = new long[NPRIO];
    private final long[] expired = new long[NPRIO];
    private final long[] rejectedFull = new long[NPRIO];
    private double awakeSeconds = 0, occupancyIntegral = 0, firstTick = -1;

    // ------------------------------------------------------------------ construction
    public GatewayAnycastRouter(Settings s) {
        super(s);
        this.cfg = new Cfg(getClass().getSimpleName());
        boolean g = false;
        try {
            if (s.contains("gateway")) {
                String v = s.getSetting("gateway").trim().toLowerCase();
                g = v.equals("true") || v.equals("1");
            }
        } catch (SettingsError e) {
            g = false;
        }
        this.groupGatewayFlag = g;
    }

    protected GatewayAnycastRouter(GatewayAnycastRouter r) {
        super(r);
        this.cfg = r.cfg;
        this.groupGatewayFlag = r.groupGatewayFlag;
        this.bufferPolicy = r.bufferPolicy;
    }

    @Override
    public void init(DTNHost host, List<MessageListener> mListeners) {
        super.init(host, mListeners);
        this.listeners = mListeners;
        this.gateway = groupGatewayFlag || cfg.gatewayGroups.contains(groupIdOf(host));
        int addr = host.getAddress();
        Random br = new Random(mixSeed(cfg.seed, addr, 1)); // same battery for every protocol
        this.battery0 = cfg.batteryInitMin + (cfg.batteryInitMax - cfg.batteryInitMin) * br.nextDouble();
        this.rng = new Random(mixSeed(cfg.seed, addr, 2));
        this.wakePhase = new Random(mixSeed(cfg.seed, addr, 4)).nextInt(Math.max(1, cfg.dutyPeriodS));
        this.energyUsed = 0;
        this.dead = false;
        this.deathTime = -1;
        this.gw = gateway ? 1.0 : 0.0;
        this.gwT = SimClock.getTime();
        this.delivered = new LinkedHashSet<String>();
        this.contacts = new HashMap<Connection, ContactState>();
        this.pending = new HashMap<String, Transfer>();
        this.lastTick = SimClock.getTime();
        this.firstTick = SimClock.getTime();
    }

    private static String groupIdOf(DTNHost host) {
        String name = host.toString();
        String addr = String.valueOf(host.getAddress());
        if (name.endsWith(addr)) {
            return name.substring(0, name.length() - addr.length());
        }
        return name;
    }

    private static long mixSeed(long seed, int addr, int stream) {
        long x = seed * 0x9E3779B97F4A7C15L + addr * 0xC2B2AE3D27D4EB4FL + stream * 0x165667B19E3779F9L;
        x ^= (x >>> 33);
        x *= 0xFF51AFD7ED558CCDL;
        x ^= (x >>> 33);
        return x;
    }

    // ------------------------------------------------------------------ protocol hooks
    /**
     * Priority class used for the per-priority PARAMETERS only: TTL_HOPS, LIFETIME_S, COPY_BUDGET and
     * BASE_FORWARD_P (ResQNet with priorities off returns 0 = P0's values). The P0 density exemption, P2
     * burst rule, transfer order, eviction order and the wake rule always use the real priority.
     */
    protected int effPriority(Message m) {
        return priorityOf(m);
    }

    /** Hop limit for a new bundle of effective priority p. */
    protected int ttlFor(int p) {
        return cfg.ttlHops[p];
    }

    /** Initial copy budget for a new bundle of effective priority p (only meaningful for copy-based protocols). */
    protected int initialCopies(int p) {
        return cfg.copyBudgets[p];
    }

    /**
     * Forwarding decision towards a NON-gateway peer that lacks the bundle (gateway peers are handled
     * here in the base class for every protocol). Return null to not send.
     */
    protected abstract Transfer plan(Message m, GatewayAnycastRouter peer, ContactState cs, double now);

    /**
     * Send order for this node's store. Baselines: oldest created_at first (as in the Python simulator),
     * or priority first with priorityOrder = true. ResQNetGossipRouter (and GossipV1Router) override this
     * with the spec 4.2 step 4 order; AnycastMaxPropRouter with its hop-count order.
     */
    protected Comparator<Message> sendOrder() {
        return cfg.priorityOrder ? priorityThenOldest() : oldestFirst();
    }

    /** Real priority (P0 first), then oldest created_at, then id. */
    protected static Comparator<Message> priorityThenOldest() {
        return new Comparator<Message>() {
            public int compare(Message a, Message b) {
                int c = Integer.compare(priorityOf(a), priorityOf(b));
                if (c != 0) {
                    return c;
                }
                c = Double.compare(a.getCreationTime(), b.getCreationTime());
                return c != 0 ? c : a.getId().compareTo(b.getId());
            }
        };
    }

    /** Oldest created_at first, then id. */
    protected static Comparator<Message> oldestFirst() {
        return new Comparator<Message>() {
            public int compare(Message a, Message b) {
                int c = Double.compare(a.getCreationTime(), b.getCreationTime());
                return c != 0 ? c : a.getId().compareTo(b.getId());
            }
        };
    }

    /** Wake rule override: true = this node keeps the radio on regardless of schedule (besides P0/gateway). */
    protected boolean alwaysAwake() {
        return !cfg.dutyCycle;
    }

    // ------------------------------------------------------------------ public accessors (reports)
    public boolean isGateway() {
        return gateway;
    }

    public boolean isDead() {
        return dead;
    }

    public double getDeathTime() {
        return deathTime;
    }

    public double getEnergy() {
        return energyUsed;
    }

    public double getInitialBattery() {
        return battery0;
    }

    public double battery() {
        if (gateway && !cfg.gatewaysUseBattery) {
            return 1.0;
        }
        return Math.max(0.0, battery0 - energyUsed / cfg.batteryCapacity);
    }

    public double getAwakeSeconds() {
        return awakeSeconds;
    }

    public double getMeanOccupancy() {
        double span = SimClock.getTime() - firstTick;
        return span > 0 ? occupancyIntegral / span : 0.0;
    }

    public long getCreatedCount() {
        return created;
    }

    public long getTxStarted() {
        return txStarted;
    }

    public long getTxDone() {
        return txDone;
    }

    public long getTxDoneByPriority(int p) {
        return txDoneByPrio[p];
    }

    public long getTxRefused() {
        return txRefused;
    }

    public long getTxAborted() {
        return txAborted;
    }

    public long getRxDone() {
        return rxDone;
    }

    public long getAckRemoved() {
        return ackRemoved;
    }

    public long getEvicted(int p) {
        return evicted[p];
    }

    public long getExpired(int p) {
        return expired[p];
    }

    public long getRejectedFull(int p) {
        return rejectedFull[p];
    }

    public int getBufferCapacity() {
        return cfg.bufferCapacity;
    }

    /** Real priority of a message (0..2); messages without the property count as P0. */
    public static int priorityOf(Message m) {
        Object o = m.getProperty(P_PRIORITY);
        if (o instanceof Integer) {
            int p = (Integer) o;
            return Math.max(0, Math.min(NPRIO - 1, p));
        }
        return 0;
    }

    // ------------------------------------------------------------------ battery, energyUsed, wake
    private void charge(double units, double now) {
        if (dead) {
            return;
        }
        energyUsed += units;
        checkDeath(now);
    }

    private void checkDeath(double now) {
        if (!dead && (!gateway || cfg.gatewaysUseBattery) && battery() <= 0.0) {
            dead = true;
            deathTime = now;
        }
    }

    public boolean isLowBattery() {
        return !gateway && battery() < cfg.batteryRelayMin;
    }

    /** Spec 4.7. */
    public boolean isAwake(double now) {
        if (dead) {
            return false;
        }
        if (gateway || alwaysAwake()) {
            return true;
        }
        refreshStoreCache();
        if (cachedHasP0) {
            return true;
        }
        int period = Math.max(1, cfg.dutyPeriodS);
        int on = Math.max(1, (int) Math.floor(period * cfg.dutyCycleFraction * (0.5 + 0.5 * battery())));
        long t = (long) Math.floor(now + 1e-9);
        return ((t + wakePhase) % period) < on;
    }

    protected boolean canExchangeNow(double now) {
        return !dead && isAwake(now);
    }

    // ------------------------------------------------------------------ gateway score (spec 4.1)
    public double agedScore(double now) {
        if (gateway) {
            return 1.0;
        }
        if (now > gwT) {
            gw = gw * Math.pow(cfg.gwGamma, (now - gwT) / cfg.gwAgingUnitS);
            gwT = now;
        }
        return gw;
    }

    private void updateScoreOnContact(boolean peerIsGateway, double peerScore) {
        if (gateway) {
            gw = 1.0;
            return;
        }
        if (peerIsGateway) {
            gw = gw + (1 - gw) * cfg.gwPInit;
        } else {
            gw = Math.max(gw, gw + (1 - gw) * peerScore * cfg.gwBeta);
        }
    }

    // ------------------------------------------------------------------ ACK set
    private void addDelivered(String id) {
        if (delivered.add(id) && delivered.size() > cfg.ackCache) {
            Iterator<String> it = delivered.iterator();
            it.next();
            it.remove();
        }
    }

    /** Up to ackExchange most recently added delivered ids (what one Hello/ACKS read carries). */
    private List<String> recentDelivered() {
        List<String> all = new ArrayList<String>(delivered);
        int n = Math.max(0, cfg.ackExchange);
        return all.size() <= n ? all : new ArrayList<String>(all.subList(all.size() - n, all.size()));
    }

    public boolean knowsDelivered(String id) {
        return delivered.contains(id);
    }

    private void mergeAcks(Collection<String> ids) {
        for (String id : ids) {
            addDelivered(id);
            if (hasMessage(id)) {
                deleteMessage(id, false);
                ackRemoved++;
            }
        }
    }

    // ------------------------------------------------------------------ store bookkeeping
    @Override
    protected void addToMessages(Message m, boolean newMessage) {
        super.addToMessages(m, newMessage);
        storeDirty = true;
    }

    @Override
    protected Message removeFromMessages(String id) {
        storeDirty = true;
        return super.removeFromMessages(id);
    }

    private void refreshStoreCache() {
        int n = getNrofMessages();
        if (!storeDirty && n == cachedSize) {
            return;
        }
        boolean p0 = false;
        double next = Double.MAX_VALUE;
        for (Message m : getMessageCollection()) {
            if (priorityOf(m) == 0) {
                p0 = true;
            }
            next = Math.min(next, m.getCreationTime() + cfg.lifetime[effPriority(m)]);
        }
        cachedHasP0 = p0;
        cachedNextExpiry = next;
        cachedSize = n;
        storeDirty = false;
    }

    protected boolean isExpired(Message m, double now) {
        return now - m.getCreationTime() >= cfg.lifetime[effPriority(m)] - 1e-9;
    }

    protected int hopTtl(Message m) {
        Object o = m.getProperty(P_TTL);
        return (o instanceof Integer) ? (Integer) o : ttlFor(effPriority(m));
    }

    /** hop_count < ttl (spec 2). */
    protected boolean hopOk(Message m) {
        return m.getHopCount() < hopTtl(m);
    }

    protected int copiesOf(Message m) {
        Object o = m.getProperty(P_COPIES);
        return (o instanceof Integer) ? (Integer) o : 1;
    }

    private void purgeExpired(double now) {
        refreshStoreCache();
        if (now + 1e-9 < cachedNextExpiry) {
            return;
        }
        for (Message m : new ArrayList<Message>(getMessageCollection())) {
            if (isExpired(m, now)) {
                expired[priorityOf(m)]++;
                deleteMessage(m.getId(), true);
            }
        }
    }

    private boolean isBeingSent(String id) {
        for (Connection c : getConnections()) {
            Message onFly = c.getMessage();
            if (onFly != null && onFly.getId().equals(id)) {
                return true;
            }
        }
        return false;
    }

    /**
     * Victim selection when the store is full. Returns the message to evict, or null if the incoming
     * bundle must be rejected. 'incoming' may already be in the store (own new message) and may itself be
     * returned as the victim (which then means rejected).
     */
    private Message chooseVictim(Message incoming) {
        Message best = null;
        for (Message m : getMessageCollection()) {
            if (m == incoming || isBeingSent(m.getId())) {
                continue;
            }
            if (best == null || worseThan(m, best)) {
                best = m;
            }
        }
        if (bufferPolicy == BUF_PRIORITY) {
            // spec 4.6: evict only if victim priority is the same as or lower than the incoming one
            if (best == null || priorityOf(best) < priorityOf(incoming)) {
                return null;
            }
        } else if (best == null || worseThan(incoming, best)) {
            // drop-oldest / MaxProp drop over stored + incoming, as the Python simulator: if the incoming
            // bundle is itself the one to drop, it is rejected and nothing is evicted
            return null;
        }
        return best;
    }

    /** True if a should be evicted before b. */
    private boolean worseThan(Message a, Message b) {
        if (bufferPolicy == BUF_PRIORITY) {
            int pa = priorityOf(a), pb = priorityOf(b);
            if (pa != pb) {
                return pa > pb; // lowest priority class first (P2 > P1 > P0 numerically)
            }
        } else if (bufferPolicy == BUF_MAXPROP) {
            int ha = a.getHopCount(), hb = b.getHopCount();
            if (ha != hb) {
                return ha > hb; // highest cost first
            }
        }
        if (a.getCreationTime() != b.getCreationTime()) {
            return a.getCreationTime() < b.getCreationTime(); // oldest created_at
        }
        return a.getId().compareTo(b.getId()) < 0;
    }

    /** Make room for an incoming bundle (receiver side). False = rejected_full. */
    private boolean admit(Message incoming, double now) {
        purgeExpired(now);
        if (getNrofMessages() < cfg.bufferCapacity) {
            return true;
        }
        while (getNrofMessages() >= cfg.bufferCapacity) {
            Message v = chooseVictim(incoming);
            if (v == null) {
                return false;
            }
            evicted[priorityOf(v)]++;
            deleteMessage(v.getId(), true);
        }
        return true;
    }

    // ------------------------------------------------------------------ message creation
    @Override
    public boolean createNewMessage(Message m) {
        double now = SimClock.getTime();
        if (m.getProperty(P_PRIORITY) == null) {
            m.updateProperty(P_PRIORITY, hashPriority(m.getId()));
        }
        int p = effPriority(m);
        m.updateProperty(P_TTL, ttlFor(p));
        m.updateProperty(P_COPIES, initialCopies(p));
        boolean ok = super.createNewMessage(m); // stores it and notifies newMessage
        if (!ok) {
            return false;
        }
        created++;
        if (gateway) {
            // a gateway origin uploads directly (the generator never picks gateways as origins)
            boolean first = registerGlobalDelivery(m.getId());
            addDelivered(m.getId());
            deleteMessage(m.getId(), false);
            if (first) {
                for (MessageListener ml : listeners) {
                    ml.messageTransferred(m, getHost(), getHost(), true);
                }
            }
            return true;
        }
        purgeExpired(now);
        while (getNrofMessages() > cfg.bufferCapacity) {
            Message v = chooseVictim(m);
            if (v == null) {
                rejectedFull[priorityOf(m)]++;
                deleteMessage(m.getId(), true);
                break;
            }
            evicted[priorityOf(v)]++;
            deleteMessage(v.getId(), true);
        }
        return true;
    }

    /** Deterministic priority for messages created by ONE's standard MessageEventGenerator. */
    private int hashPriority(String id) {
        long h = mixSeed(cfg.seed, id.hashCode(), 3);
        double u = ((h >>> 11) & ((1L << 53) - 1)) / (double) (1L << 53);
        double sum = 0, tot = 0;
        for (double w : cfg.priorityMix) {
            tot += w;
        }
        for (int i = 0; i < cfg.priorityMix.length && i < NPRIO; i++) {
            sum += cfg.priorityMix[i] / tot;
            if (u < sum) {
                return i;
            }
        }
        return NPRIO - 1;
    }

    // ------------------------------------------------------------------ receiving
    @Override
    public boolean isTransferring() {
        if (!cfg.perLinkTransfers) {
            return super.isTransferring(); // ONE default: one transfer per node at a time
        }
        List<Connection> cons = getConnections();
        if (cons.isEmpty()) {
            return false;
        }
        for (Connection c : cons) {
            if (c.isReadyForTransfer()) {
                return false;
            }
        }
        return true;
    }

    @Override
    public int receiveMessage(Message m, DTNHost from) {
        double now = SimClock.getTime();
        if (!canExchangeNow(now)) {
            return DENIED_UNSPECIFIED; // radio off (asleep or dead)
        }
        String id = m.getId();
        if (hasMessage(id) || isIncomingMessage(id)) {
            return DENIED_OLD;
        }
        if (delivered.contains(id) && (gateway || cfg.acks)) {
            return DENIED_OLD;
        }
        if (isExpired(m, now)) {
            return DENIED_OLD;
        }
        if (isTransferring()) {
            return TRY_LATER_BUSY;
        }
        if (!gateway && !admit(m, now)) {
            rejectedFull[priorityOf(m)]++;
            return DENIED_NO_SPACE;
        }
        return super.receiveMessage(m, from);
    }

    /**
     * Replaces MessageRouter/ActiveRouter.messageTransferred so that delivery is anycast: reception by any
     * gateway is a delivery, and only the first one per id in the run is reported as firstDelivery.
     * Applications and ONE's request/response messages are not supported here (none are configured).
     */
    @Override
    public Message messageTransferred(String id, DTNHost from) {
        Message incoming = removeFromIncomingBuffer(id, from);
        if (incoming == null) {
            throw new SimError("No message with ID " + id + " in the incoming buffer of " + getHost());
        }
        double now = SimClock.getTime();
        incoming.setReceiveTime(now);
        rxDone++;
        charge(cfg.rxCost, now);
        boolean first = false;
        if (gateway) {
            first = registerGlobalDelivery(id); // upload to the server
            addDelivered(id);
        } else {
            Object give = incoming.getProperty(P_GIVE);
            incoming.updateProperty(P_COPIES, Math.max(1, (give instanceof Integer) ? (Integer) give : 1));
            if (!hasMessage(id)) {
                addToMessages(incoming, false);
                onReceived(incoming, now);
            }
        }
        for (MessageListener ml : listeners) {
            ml.messageTransferred(incoming, from, getHost(), first);
        }
        return incoming;
    }

    /** Hook after a bundle has been stored at a non-gateway receiver. */
    protected void onReceived(Message m, double now) {
    }

    // ------------------------------------------------------------------ sending
    private static String key(String id, DTNHost peer) {
        return id + "@" + peer.getAddress();
    }

    @Override
    protected void transferDone(Connection con) {
        Message sent = con.getMessage();
        if (sent == null) {
            return;
        }
        double now = SimClock.getTime();
        DTNHost peer = con.getOtherNode(getHost());
        Transfer t = pending.remove(key(sent.getId(), peer));
        copyLocked.remove(sent.getId());
        txDone++;
        txDoneByPrio[priorityOf(sent)]++;
        charge(cfg.txCost, now);
        Message mine = getMessage(sent.getId());
        if (t == null || mine == null) {
            return;
        }
        switch (t.kind) {
            case T_GATEWAY:
                if (cfg.acks) { // the gateway's upload ACK arrives in the same contact
                    addDelivered(mine.getId());
                    deleteMessage(mine.getId(), false);
                    ackRemoved++;
                }
                break;
            case T_SPRAY:
                mine.updateProperty(P_COPIES, Math.max(1, copiesOf(mine) - t.give));
                break;
            case T_FOCUS:
                deleteMessage(mine.getId(), false); // custody moved
                break;
            default:
                break;
        }
    }

    @Override
    protected void transferAborted(Connection con) {
        Message m = con.getMessage();
        if (m != null) {
            pending.remove(key(m.getId(), con.getOtherNode(getHost())));
            copyLocked.remove(m.getId());
        }
        txAborted++;
    }

    @Override
    public void changedConnection(Connection con) {
        super.changedConnection(con);
        if (con.isUp()) {
            contactState(con, SimClock.getTime());
        } else {
            contacts.remove(con);
        }
    }

    private ContactState contactState(Connection con, double now) {
        ContactState cs = contacts.get(con);
        if (cs == null) {
            cs = new ContactState(now);
            contacts.put(con, cs);
        }
        return cs;
    }

    protected static GatewayAnycastRouter peerRouter(DTNHost peer) {
        MessageRouter r = peer.getRouter();
        return (r instanceof GatewayAnycastRouter) ? (GatewayAnycastRouter) r : null;
    }

    /**
     * Neighbour count for the density factor: current contacts with live nodes, awake or not (as the
     * Python simulator, which counts alive nodes in range). Dead nodes keep their ONE radio interface and
     * connections, so they are excluded here.
     */
    protected int neighbourCount() {
        int n = 0;
        for (Connection c : getConnections()) {
            if (!c.isUp()) {
                continue;
            }
            GatewayAnycastRouter p = peerRouter(c.getOtherNode(getHost()));
            if (p == null || !p.isDead()) {
                n++;
            }
        }
        return n;
    }

    /** Spec 4.2 steps 1-3, run once per contact when both sides can exchange. */
    private void hello(Connection con, ContactState cs, GatewayAnycastRouter peer, double now) {
        ContactState pcs = peer.contactState(con, now);
        cs.helloDone = true;
        pcs.helloDone = true;
        if (cfg.acks && peer.cfg.acks) {
            List<String> mine = recentDelivered();
            List<String> theirs = peer.recentDelivered();
            mergeAcks(theirs);
            peer.mergeAcks(mine);
        }
        double gA = agedScore(now);
        double gB = peer.agedScore(now);
        updateScoreOnContact(peer.gateway, gB);
        peer.updateScoreOnContact(gateway, gA);
        cs.peerPreScore = gB;
        pcs.peerPreScore = gA;
        cs.selfPostScore = agedScore(now);
        pcs.selfPostScore = peer.agedScore(now);
    }

    /** Base eligibility for sending m to peer (spec 4.3 "never send" rules). */
    private boolean eligible(Message m, GatewayAnycastRouter peer, ContactState cs, double now) {
        String id = m.getId();
        if (cs.refused.contains(id) || delivered.contains(id) || isExpired(m, now)) {
            return false;
        }
        if (peer.hasMessage(id) || peer.isIncomingMessage(id)) {
            return false; // in the peer's offer summary
        }
        if (peer.delivered.contains(id)) {
            // the peer knows it delivered (a gateway: it uploaded it). Same check as the Python simulator
            // (peer's delivered set); without it ONE would try, get DENIED_OLD and charge TX energy.
            return false;
        }
        return true;
    }

    @Override
    public void update() {
        super.update(); // ActiveRouter: finalizes finished transfers (transferDone) and aborted ones
        double now = SimClock.getTime();
        tick(now);
        if (dead || !isAwake(now)) {
            return;
        }
        List<Connection> cons = new ArrayList<Connection>(getConnections());
        for (Connection con : cons) {
            if (!con.isUp()) {
                continue;
            }
            GatewayAnycastRouter peer = peerRouter(con.getOtherNode(getHost()));
            if (peer == null) {
                continue;
            }
            ContactState cs = contactState(con, now);
            if (!cs.helloDone && peer.canExchangeNow(now)) {
                hello(con, cs, peer, now);
            }
        }
        if (getNrofMessages() == 0 || cons.isEmpty()) {
            return;
        }
        if (isTransferring()) {
            return;
        }
        tryForwarding(cons, now);
    }

    private void tick(double now) {
        if (firstTick < 0) {
            firstTick = now;
        }
        double dt = now - lastTick;
        lastTick = now;
        purgeExpired(now);
        if (dt <= 0) {
            return;
        }
        occupancyIntegral += getNrofMessages() * dt;
        if (dead) {
            return;
        }
        boolean awake = isAwake(now);
        if (awake) {
            awakeSeconds += dt;
        }
        charge(dt * (awake ? cfg.awakeCost : cfg.sleepCost), now);
    }

    private void tryForwarding(List<Connection> cons, double now) {
        // gateway peers first (delivery happens there), otherwise keep ONE's connection order
        List<Connection> ordered = new ArrayList<Connection>(cons.size());
        for (Connection c : cons) {
            GatewayAnycastRouter p = peerRouter(c.getOtherNode(getHost()));
            if (p != null && p.gateway) {
                ordered.add(c);
            }
        }
        for (Connection c : cons) {
            GatewayAnycastRouter p = peerRouter(c.getOtherNode(getHost()));
            if (p != null && !p.gateway) {
                ordered.add(c);
            }
        }
        List<Message> store = null;
        for (Connection con : ordered) {
            if (!con.isUp() || !con.isReadyForTransfer()) {
                continue;
            }
            GatewayAnycastRouter peer = peerRouter(con.getOtherNode(getHost()));
            ContactState cs = contacts.get(con);
            if (peer == null || cs == null || !cs.helloDone || !peer.canExchangeNow(now)) {
                continue;
            }
            if (store == null) {
                store = new ArrayList<Message>(getMessageCollection());
                java.util.Collections.sort(store, sendOrder());
            }
            boolean started = false;
            for (Message m : store) {
                if (!hasMessage(m.getId()) || !eligible(m, peer, cs, now)) {
                    continue;
                }
                if (copyLocked.contains(m.getId())) {
                    continue; // a spray/focus of this bundle is in flight on another link
                }
                Transfer t = peer.gateway ? new Transfer(T_GATEWAY, copiesOf(m)) : plan(m, peer, cs, now);
                if (t == null) {
                    continue;
                }
                m.updateProperty(P_GIVE, t.give);
                int r = startTransfer(m, con);
                if (r == RCV_OK) {
                    pending.put(key(m.getId(), con.getOtherNode(getHost())), t);
                    cs.refused.add(m.getId()); // decided for this contact
                    if (t.kind == T_SPRAY || t.kind == T_FOCUS) {
                        copyLocked.add(m.getId());
                    }
                    txStarted++;
                    started = true;
                    break;
                }
                if (r > 0) {
                    break; // TRY_LATER_BUSY: try the next connection
                }
                cs.refused.add(m.getId()); // denied (old, full, ...): not again in this contact
                txRefused++;
                charge(cfg.txCost, now); // a refused transfer still costs the sender TX energy
            }
            if (started && !cfg.perLinkTransfers) {
                return;
            }
        }
    }

    // ------------------------------------------------------------------ helpers for subclasses
    protected Transfer tReplicate() {
        return new Transfer(T_REPLICATE, 1);
    }

    protected Transfer tSpray(int give) {
        return new Transfer(T_SPRAY, give);
    }

    protected Transfer tFocus() {
        return new Transfer(T_FOCUS, 1);
    }

    protected Cfg cfg() {
        return cfg;
    }
}
