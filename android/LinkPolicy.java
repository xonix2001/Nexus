package org.nexus.mobile;

import java.util.Arrays;

/** All timestamps use the phone's monotonic clock. Owned by DirectTunnel's monitor. */
final class LinkPolicy {
    static final long OFFER_MS = 12000;
    static final long PROBE_MS = 8000;
    private final long[] direct = new long[4], relay = new long[3], sent = new long[3];
    private final long[] degraded = new long[3];
    private int samples, failures, seq, replies, slow, unanswered;
    private long sampleAt, readyAt = -1, retryAt, lastProof, lastKeep, initialRtt;
    private long batchAt, lastPing, lastPong, lastSlow, lastSent;
    private boolean compare;
    private String endpoint;

    boolean canProbe(long now) { return now >= retryAt; }
    long retryIn(long now) { return Math.max(0, retryAt-now); }
    void reset() { failures=0; retryAt=0; begin(false); }
    void begin(boolean enabled) {
        compare=enabled;
        samples=seq=replies=slow=unanswered=0;
        sampleAt=readyAt=batchAt=lastPing=lastPong=lastSent=-1;
        endpoint=null;
    }

    // Three small echoes on this session's WebSocket. Repeat only when
    // direct looks unhealthy. No desktop, account or model traffic.
    int ping(long now) {
        if (!compare) return 0;
        if (seq%3==0) {
            if (seq>0) {
                if (readyAt<0 || now-batchAt<3000) return 0;
                boolean missing=unanswered>=2 && batchAt<lastProof;
                boolean slower=slow>=2 && (batchAt<readyAt || now-batchAt>=15000);
                if (!missing && !slower) return 0;
            }
            batchAt=now;
            replies=0;
            Arrays.fill(sent,-1);
        }
        if (lastPing>=0 && now-lastPing<300) return 0;
        sent[seq%3]=lastPing=now;
        return ++seq;
    }

    void pong(long now,int id) {
        if (id<=0 || id>seq || (seq-1)/3!=(id-1)/3) return;
        int i=(id-1)%3;
        long at=sent[i];
        if (at<0 || now<at || now-at>(readyAt<0 ? PROBE_MS : 3000)) return;
        sent[i]=-1;
        relay[replies++]=Math.max(1,now-at);
        lastPong=now;
    }
    private long relayMedian() {
        long[] sorted=relay.clone();
        Arrays.sort(sorted);
        return sorted[1];
    }

    boolean sample(long now,long rtt,String peer) {
        if (readyAt>=0) return true;
        if (samples>0 && now-sampleAt<=900 && !peer.equals(endpoint)) return false;
        if (rtt<0 || rtt>450) { samples=0; return false; }
        // ACK spacing alone cannot distinguish a burst of delayed probes
        // from clean delivery. Also check the original send times.
        long at=now-rtt;
        if (samples>0 && (at-lastSent<180 || now-sampleAt<150)) return false;
        if (!peer.equals(endpoint) || at-lastSent>530) {
            samples=0;
            endpoint=peer;
        }
        sampleAt=now;
        lastSent=at;
        if (samples==direct.length) {
            samples--;
            System.arraycopy(direct,1,direct,0,samples);
        }
        direct[samples++]=Math.max(1,rtt);
        if (samples<direct.length) return false;
        long[] window=direct.clone();
        Arrays.sort(window);
        long median=(window[1]+window[2])/2;
        if (window[3]-window[0]>Math.max(65,median/2)) return false;
        if (compare) {
            long baseline;
            if (replies==3) baseline=relayMedian();
            else {
                // During initial selection only, an outstanding echo has
                // already taken at least this long. Never use that bound to
                // claim a healthy standby, or to drop an established path.
                if (seq!=3 || replies==0 || now-lastPing<3000) return false;
                long[] bounds=Arrays.copyOf(relay,3);
                int pos=replies;
                for(long start:sent)if(start>=0)bounds[pos++]=now-start;
                Arrays.sort(bounds);
                baseline=bounds[1];
            }
            // Small gains do not pay for a change in transport.
            if (window[3]+Math.max(15,baseline/8)>baseline) return false;
        }
        initialRtt=median;
        lastKeep=lastProof=readyAt=now;
        return true;
    }

    void proof(long now) { lastProof=now; unanswered=0; }
    void keepAck(long now,long rtt) {
        proof(now);
        // Ignore clustered responses when counting sustained degradation.
        if (rtt<initialRtt+Math.max(70,initialRtt/3)) { slow=0; return; }
        if (slow>0 && now-lastSlow<1000) return;
        if (slow==0 || now-lastSlow>6000) slow=0;
        lastSlow=now;
        if (slow==3) System.arraycopy(degraded,1,degraded,0,2);
        else slow++;
        degraded[slow-1]=rtt;
    }
    boolean keep(long now) {
        if (now-lastKeep < (unanswered>0 ? 650 : 1800)) return false;
        lastKeep=now;
        unanswered++;
        return true;
    }

    boolean fallback(long now,long rtt,boolean transferring) {
        long quiet=now-lastProof;
        if (unanswered>=3 && quiet>=Math.min(12000L,Math.max(6500L,rtt*8))) return true;
        if (transferring || !compare || lastPong<0 || now-lastPong>3500) return false;
        // A healthy relay must answer *during* the outage. Never infer
        // failure from a single late packet or a suspended Android timer.
        if (unanswered>=3 && now-lastKeep>=500 && quiet>=Math.max(3500L,8*rtt)
                && batchAt>lastProof && lastPong>=batchAt) return true;
        if (slow<3 || replies<3 || now-lastSlow>3000 || batchAt<readyAt) return false;
        long baseline=relayMedian();
        return Math.min(degraded[0],Math.min(degraded[1],degraded[2]))>baseline+Math.max(45,baseline/4);
    }

    void failed(long now) {
        if (readyAt>=0 && now-readyAt>=120000) failures=0;
        retryAt=now+Math.min(300000L,60000L<<Math.min(failures,3));
        failures=Math.min(failures+1,3);
        begin(false);
    }
    // A truncated holes list only covers the prefix through its last entry.
    static int ackEnd(int total, int count, int last) {
        return count>=32 ? Math.min(total,last+1) : total;
    }
}
