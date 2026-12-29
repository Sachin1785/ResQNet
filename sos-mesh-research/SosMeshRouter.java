package routing;

import core.Connection;
import core.DTNHost;
import core.Message;
import core.Settings;
import core.SimClock;

import java.util.ArrayList;
import java.util.List;

/**
 * SosMeshRouter: ORIGINAL v0 ROUTER (kept unchanged for reproducing the old run in reports/).
 *
 * Hop-bounded epidemic forwarding (!delivered && hop_count < ttl) towards ONE's single message
 * destination. It does not implement docs/SOS_MESH_PROTOCOL_V2.md and is not used in the v2 comparison:
 * see one/routing/ (ResQNetGossipRouter, AnycastFloodHopRouter = the v2 "flood_hop" variant) and README.md.
 */
public class SosMeshRouter extends ActiveRouter {
    
    public static final String SOS_MESH_ROUTER_NS = "SosMeshRouter";
    
    // We can define custom settings if needed, like base TTL
    public static final String TTL_SETTING = "ttl";
    
    private int defaultTtl;

    public SosMeshRouter(Settings s) {
        super(s);
        Settings sosSettings = new Settings(SOS_MESH_ROUTER_NS);
        if (sosSettings.contains(TTL_SETTING)) {
            this.defaultTtl = sosSettings.getInt(TTL_SETTING);
        } else {
            this.defaultTtl = 10; // default ttl used in Android app if none specified
        }
    }

    protected SosMeshRouter(SosMeshRouter r) {
        super(r);
        this.defaultTtl = r.defaultTtl;
    }

    @Override
    public MessageRouter replicate() {
        return new SosMeshRouter(this);
    }
    
    @Override
    public boolean createNewMessage(Message m) {
        // When a message is created at the source, set its property
        m.addProperty("hop_count", 0);
        m.addProperty("ttl", defaultTtl);
        return super.createNewMessage(m);
    }

    @Override
    public void changedConnection(Connection con) {
        super.changedConnection(con);
        
        if (con.isUp()) {
            DTNHost peer = con.getOtherNode(getHost());
            List<Message> relayable = filterRelayableMessages(new ArrayList<>(getMessageCollection()));
            
            for (Message m : relayable) {
                // If the peer does not have the message, start transfer
                if (!peer.getRouter().hasMessage(m.getId())) {
                    startTransfer(m, con);
                }
            }
        }
    }
    
    @Override
    protected void transferDone(Connection con) {
        super.transferDone(con);
    }
    
    @Override
    public Message messageTransferred(String id, DTNHost from) {
        Message m = super.messageTransferred(id, from);
        if (m != null) {
            // Android: BleScanner increments hop when it receives a message
            int currentHop = 0;
            if (m.getProperty("hop_count") != null) {
                currentHop = (Integer) m.getProperty("hop_count");
            }
            m.updateProperty("hop_count", currentHop + 1);
        }
        return m;
    }

    @Override
    public void update() {
        super.update();
        if (isTransferring() || !canStartTransfer()) {
            return;
        }
        
        if (exchangeDeliverableMessages() != null) {
            return;
        }
        
        tryOtherMessages();
    }
    
    private void tryOtherMessages() {
        List<Connection> connections = getConnections();
        if (connections.isEmpty()) {
            return;
        }
        
        List<Message> relayable = filterRelayableMessages(new ArrayList<>(getMessageCollection()));
        
        for (Connection con : connections) {
            DTNHost peer = con.getOtherNode(getHost());
            for (Message m : relayable) {
                if (!peer.getRouter().hasMessage(m.getId())) {
                    if (startTransfer(m, con) == RCV_OK) {
                        return;
                    }
                }
            }
        }
    }
    
    /**
     * Mirrors the exact logic in Android's GossipEngine.kt:
     * fun filterRelayableMessages(messages: List<SosMessage>): List<SosMessage> {
     *     return messages.filter { !it.isDelivered && it.hop < it.ttl }
     * }
     */
    private List<Message> filterRelayableMessages(List<Message> messages) {
        List<Message> relayable = new ArrayList<>();
        for (Message m : messages) {
            boolean isDelivered = false;
            if (m.getProperty("delivered") != null) {
                isDelivered = (Boolean) m.getProperty("delivered");
            }
            
            int hop = 0;
            if (m.getProperty("hop_count") != null) {
                hop = (Integer) m.getProperty("hop_count");
            }
            
            int ttl = defaultTtl;
            if (m.getProperty("ttl") != null) {
                ttl = (Integer) m.getProperty("ttl");
            }
            
            if (!isDelivered && hop < ttl) {
                relayable.add(m);
            }
        }
        return relayable;
    }
}
