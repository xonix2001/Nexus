package org.nexus.mobile;

import java.io.IOException;
import java.net.InetAddress;
import java.net.UnknownHostException;
import java.util.Collections;
import java.util.List;
import okhttp3.Dns;

/** One WebSocket handshake. Never race authenticated upgrades for the same phone slot. */
final class RelayDial implements Dns {
    private static final String HOST = okhttp3.HttpUrl.get(Deployment.RELAY).host();
    private final InetAddress preferred, avoid;
    private final Dns resolver;
    private volatile InetAddress selected;
    private volatile boolean alternate;

    RelayDial(InetAddress preferred, InetAddress avoid, Dns resolver) {
        this.preferred=preferred;
        this.avoid=avoid;
        this.resolver=resolver;
    }
    @Override public List<InetAddress> lookup(String host) throws UnknownHostException {
        List<InetAddress> all=resolver.lookup(host);
        if(!HOST.equalsIgnoreCase(host) || all.isEmpty())return all;
        // Reuse a successful address only while the current DNS answer still includes it.
        InetAddress next=all.contains(preferred)?preferred:all.get(0);
        if(avoid!=null) {
            for(InetAddress addr:all) {
                if(avoid.equals(addr))continue;
                if(next.equals(avoid))next=addr;
                if(addr.getClass()!=avoid.getClass()){ next=addr; break; }
            }
        }
        selected=next;
        for(InetAddress addr:all)if(!addr.equals(next)){alternate=true; break;}
        return Collections.singletonList(next);
    }
    InetAddress address(){return selected;}
    boolean canSwitch(Throwable failure, int httpStatus) {
        if(!alternate || avoid!=null)return false;
        if(httpStatus!=0)return ReadRetry.temporary(httpStatus);
        return failure instanceof IOException && ReadRetry.transientError((IOException)failure);
    }
}
