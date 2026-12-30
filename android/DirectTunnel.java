package org.nexus.mobile;

import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.SystemClock;
import okhttp3.WebSocket;
import org.json.*;

import javax.crypto.*;
import javax.crypto.spec.*;
import java.io.*;
import java.math.BigInteger;
import java.net.*;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.interfaces.ECPublicKey;
import java.security.spec.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;

/**
 * Encrypted IPv6/IPv4 UDP direct tunnel negotiated over the authenticated Nexus WebSocket.
 * Uses P-256 ECDH + HKDF-SHA256 + AES-256-GCM (zero external dependencies, API 29+).
 */
final class DirectTunnel implements ChatRequests.Tunnel {
    private static final byte VERSION = 0x4E; // 'N'
    private static final byte DIR_C2S = 1;
    private static final byte DIR_S2C = 2;
    private static final int HEADER_LEN = 26;
    private static final int TAG_LEN = 16;
    private static final int MAX_FRAG = 1100;
    private static final int MAX_FRAGS = 1024;
    private static final byte LANE_CTRL = 0;
    private static final byte LANE_FILE = 1;
    private static final byte LANE_HTTP = 2;
    private static final byte TYPE_PUNCH = 0x01;
    private static final byte TYPE_PUNCH_ACK = 0x02;
    private static final byte TYPE_KEEPALIVE = 0x03;
    private static final byte TYPE_KEEPALIVE_ACK = 0x04;
    private static final byte TYPE_MSG_FRAG = 0x10;
    private static final byte TYPE_MSG_ACK = 0x11;
    private static final byte TYPE_FILE_DATA = 0x20;
    private static final byte TYPE_FILE_ACK = 0x21;
    private static final int STUN_COOKIE = 0x2112A442;
    private final LinkPolicy policy = new LinkPolicy();
    private volatile long attempt;
    private volatile String sessionId;
    private volatile boolean negotiating;
    private long readyAt;
    private ScheduledFuture<?> timeout;

    interface Listener {
        void onDirectReady(long rttMs, String peer);
        void onDirectRtt(long rttMs);
        void onDirectMessage(String json);
        void onDirectFileStart(String request, int fileId, String name, long size, int totalChunks);
        void onDirectFileChunk(String request, int fileId, int chunkIdx, int totalChunks, byte[] data);
        void onDirectFileError(String request, String error);
        void onDirectClosed(String reason);
    }

    private static final class ReplayWindow {
        private long maxSeq;
        private final long[] bits = new long[8];
        private boolean init;

        synchronized void reset() {
            init = false;
            maxSeq = 0;
            Arrays.fill(bits, 0L);
        }

        synchronized boolean checkAndMark(long seq) {
            if (seq <= 0) return false;
            if (!init) {
                init = true;
                maxSeq = seq;
                bits[0] = 1L;
                return true;
            }
            if (Long.compareUnsigned(seq, maxSeq) > 0) {
                long shift = seq - maxSeq;
                if (shift >= 512) {
                    Arrays.fill(bits, 0L);
                } else {
                    int s = (int) shift;
                    int words = s / 64, rem = s % 64;
                    long[] next = new long[8];
                    for (int i = 7; i >= words; i--) {
                        long v = bits[i - words] << rem;
                        if (rem > 0 && i - words - 1 >= 0) {
                            v |= bits[i - words - 1] >>> (64 - rem);
                        }
                        next[i] = v;
                    }
                    System.arraycopy(next, 0, bits, 0, 8);
                }
                maxSeq = seq;
                bits[0] |= 1L;
                return true;
            }
            long diff = maxSeq - seq;
            if (diff >= 512) return false;
            int w = (int) (diff / 64);
            long mask = 1L << (diff % 64);
            if ((bits[w] & mask) != 0) return false;
            bits[w] |= mask;
            return true;
        }
    }

    private static final class OutFrag {
        final byte[] payload;
        volatile boolean acked;
        volatile long sentAt;
        OutFrag(byte[] payload, long sentAt) { this.payload = payload; this.sentAt = sentAt; }
    }

    private static final class OutMsg {
        final byte lane;
        final int msgId;
        final OutFrag[] frags;
        volatile int tries;
        final long created=SystemClock.elapsedRealtime();
        OutMsg(byte lane, int msgId, OutFrag[] frags) { this.lane = lane; this.msgId = msgId; this.frags = frags; }
    }

    private static final class InMsg {
        final byte lane;
        final int msgId;
        final int fragCnt;
        final byte[][] frags;
        int got;
        long lastAck;
        InMsg(byte lane, int msgId, int fragCnt, long now) {
            this.lane = lane; this.msgId = msgId; this.fragCnt = fragCnt;
            this.frags = new byte[fragCnt][]; this.lastAck = now;
        }
    }

    private static final class FileState {
        final String request;
        final int fileId;
        final int totalChunks;
        int cumIdx;
        long lastAckAt;
        final TreeMap<Integer, byte[]> pending = new TreeMap<>();
        FileState(String request, int fileId, int totalChunks) {
            this.request = request; this.fileId = fileId; this.totalChunks = totalChunks;
        }
    }

    private final ConnectivityManager cm;
    private final Listener listener;
    private volatile WebSocket ws;
    private volatile DatagramSocket socket;
    private volatile KeyPair keyPair;
    private volatile byte[] sid;
    private volatile SecretKeySpec c2sKey, s2cKey;
    private volatile boolean supportsChat;
    private volatile List<InetSocketAddress> candidates = Collections.emptyList();
    private volatile InetSocketAddress remoteAddr;
    private volatile boolean ready;
    private volatile boolean closed;
    private volatile long rttMs = 60;
    private volatile long lastReportedRtt = -1;
    private volatile long startedAtMs;
    private volatile String stunAddr;
    private volatile byte[] stunTx;
    private final AtomicLong writeSeq = new AtomicLong(0);
    private final AtomicInteger nextHttpId = new AtomicInteger(1);
    private final ReplayWindow replay = new ReplayWindow();
    private final Object stateLock = new Object();
    private final int[] nextOutId = new int[3];
    private final int[] nextInId = new int[3];
    private final Map<Long, OutMsg> outMsgs = new HashMap<>();
    private final Map<Long, InMsg> inPartial = new HashMap<>();
    private final Map<Long, byte[]> inReady = new HashMap<>();
    private final Map<Integer, FileState> filesById = new ConcurrentHashMap<>();
    private final Map<Integer, ChatRequests.Receiver> httpListeners = new ConcurrentHashMap<>();
    private final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor();
    private volatile Thread reader;
    private volatile ScheduledFuture<?> tickFuture;
    private final ExecutorService dispatch = Executors.newSingleThreadExecutor();
    private final ExecutorService sender = Executors.newSingleThreadExecutor();

    DirectTunnel(ConnectivityManager cm, Listener listener) {
        this.cm = cm;
        this.listener = listener;
    }

    private static long msgKey(byte lane, int id) { return ((long) (lane & 0xFF) << 32) | (id & 0xFFFFFFFFL); }

    boolean isReady() { return !closed && ready && remoteAddr != null; }
    boolean supportsChat() { return isReady() && supportsChat; }
    long rttMs() { return rttMs; }
    String peerHost() {
        InetSocketAddress a = remoteAddr;
        return a == null || a.getAddress() == null ? "" : a.getAddress().getHostAddress();
    }
    String peerKind() {
        InetSocketAddress a = remoteAddr;
        if (a == null || a.getAddress() == null) return "";
        return a.getAddress() instanceof Inet6Address ? "IPv6" : "IPv4";
    }

    synchronized boolean probing(){return negotiating;}
    synchronized long retryIn(){return policy.retryIn(SystemClock.elapsedRealtime());}
    synchronized void resetNetwork(){policy.reset();}
    synchronized boolean inUse(){return !httpListeners.isEmpty() || !filesById.isEmpty();}
    synchronized void pong(WebSocket source,String id,int seq) {
        if(source==ws && id.equals(sessionId))policy.pong(SystemClock.elapsedRealtime(),seq);
    }
    synchronized void lost(WebSocket source,String id) {
        if(source==ws && id.equals(sessionId))closeQuietly(true);
    }
    synchronized void fallback() { closeQuietly(true); }
    private synchronized void failed(long generation) {
        if (attempt==generation && !closed && !ready) closeQuietly(true);
    }
    synchronized void startOffer(WebSocket socketWs,boolean manual) {
        if (ready || negotiating || timer.isShutdown()) return;
        if (!manual && !policy.canProbe(SystemClock.elapsedRealtime())) return;
        policy.begin(false);
        final long generation=++attempt;
        negotiating=true;
        timeout=timer.schedule(()->{
            synchronized(this){if(tickFuture==null)failed(generation);}
        },LinkPolicy.OFFER_MS,TimeUnit.MILLISECONDS);
        rttMs=60;
        lastReportedRtt=-1;
        this.ws = socketWs;
        this.closed = false;
        this.ready = false;
        this.remoteAddr = null;
        this.supportsChat = false;
        this.stunAddr = null;
        this.writeSeq.set(0);
        this.startedAtMs = SystemClock.elapsedRealtime();
        sender.execute(() -> {
            try {
                if (closed || attempt!=generation || this.ws != socketWs) return;
                KeyPairGenerator kpg = KeyPairGenerator.getInstance("EC");
                kpg.initialize(new ECGenParameterSpec("secp256r1"));
                KeyPair kp = kpg.generateKeyPair();
                DatagramSocket s = new DatagramSocket(null);
                s.setReuseAddress(true);
                s.bind(new InetSocketAddress(0));
                s.setReceiveBufferSize(4 * 1024 * 1024);
                s.setSendBufferSize(2 * 1024 * 1024);
                s.setSoTimeout(250);
                synchronized(this){
                    if(closed || attempt!=generation){s.close();return;}
                    this.keyPair = kp;
                    this.socket = s;
                    startReader(s);
                }
                int localPort = s.getLocalPort();
                JSONArray addrs = collectCandidates(localPort);
                // Only block briefly on STUN when no global IPv6 is available (IPv4-only Wi-Fi).
                if (addrs.length() == 0) {
                    probeStun(s);
                    addrs = collectCandidates(localPort);
                }
                if (closed || attempt!=generation || this.ws != socketWs) return;
                // Even without a STUN mapping, outbound punches can establish
                // a return path to the relay's advertised public endpoints.
                JSONObject offer = new JSONObject()
                    .put("type", "directOffer").put("probe",true).put("attempt",generation)
                    .put("pub", android.util.Base64.encodeToString(encodeP256Public((ECPublicKey) kp.getPublic()), android.util.Base64.NO_WRAP))
                    .put("addrs", addrs);
                synchronized(this) {
                    if(attempt==generation && !closed && !socketWs.send(offer.toString()))failed(generation);
                }
            } catch (Exception ignored) {
                failed(generation);
            }
        });
    }

    private void probeStun(DatagramSocket s) {
        try {
            if(Deployment.STUN.isEmpty())return;
            InetAddress stunIp = InetAddress.getByName(Deployment.STUN);
            ByteBuffer pkt = ByteBuffer.allocate(20);
            pkt.putShort((short) 0x0001).putShort((short) 0).putInt(STUN_COOKIE);
            byte[] tx = new byte[12];
            new SecureRandom().nextBytes(tx);
            pkt.put(tx);
            if(s!=socket||closed)return;
            stunTx=tx;
            s.send(new DatagramPacket(pkt.array(), 20, stunIp, 3478));
            long deadline = SystemClock.elapsedRealtime() + 800;
            while (SystemClock.elapsedRealtime() < deadline && stunAddr == null && !closed) {
                Thread.sleep(40);
            }
        } catch (Exception ignored) {}
    }

    private void handleStun(byte[] data, int len) {
        byte[] tx=stunTx;
        if (len < 20 || tx==null || !Arrays.equals(tx,Arrays.copyOfRange(data,8,20))) return;
        ByteBuffer b = ByteBuffer.wrap(data, 0, len);
        if ((b.getShort(0) & 0xFFFF) != 0x0101 || b.getInt(4) != STUN_COOKIE) return;
        int off = 20;
        while (off + 4 <= len) {
            int typ = b.getShort(off) & 0xFFFF;
            int ln = b.getShort(off + 2) & 0xFFFF;
            off += 4;
            if (off + ln > len) return;
            if (typ == 0x0020 && ln >= 8 && (data[off + 1] & 0xFF) == 1) {
                int port = (b.getShort(off + 2) & 0xFFFF) ^ 0x2112;
                int ip = b.getInt(off + 4) ^ STUN_COOKIE;
                stunAddr = ((ip >>> 24) & 0xFF) + "." + ((ip >>> 16) & 0xFF) + "." +
                    ((ip >>> 8) & 0xFF) + "." + (ip & 0xFF) + ":" + port;
                return;
            }
            off += (ln + 3) & ~3;
        }
    }

    private JSONArray collectCandidates(int port) {
        JSONArray out = new JSONArray();
        Set<String> seen = new LinkedHashSet<>();
        Network net = cm.getActiveNetwork();
        if (net != null) {
            LinkProperties lp = cm.getLinkProperties(net);
            if (lp != null) {
                for (LinkAddress la : lp.getLinkAddresses()) {
                    InetAddress addr = la.getAddress();
                    if (addr instanceof Inet6Address && isGlobalIPv6((Inet6Address) addr)) {
                        String host = addr.getHostAddress();
                        int zone = host.indexOf('%');
                        if (zone >= 0) host = host.substring(0, zone);
                        String cand = "[" + host + "]:" + port;
                        if (seen.add(cand)) out.put(cand);
                    }
                }
            }
        }
        String st = stunAddr;
        if (st != null && seen.add(st)) out.put(st);
        return out;
    }

    private static boolean isGlobalIPv6(Inet6Address addr) {
        if (addr.isLoopbackAddress() || addr.isLinkLocalAddress() || addr.isMulticastAddress() || addr.isAnyLocalAddress()) return false;
        byte[] b = addr.getAddress();
        if ((b[0] & 0xFE) == 0xFC) return false; // ULA fc00::/7
        return (b[0] & 0xE0) == 0x20; // global unicast 2000::/3
    }

    synchronized void handleAnswer(WebSocket source, String rawJson) {
        if(source!=ws || !negotiating || closed)return;
        final long generation=attempt;
        sender.execute(() -> {
          synchronized(this) {
            if(source!=ws || attempt!=generation || closed || sessionId!=null)return;
            try {
                KeyPair kp = this.keyPair;
                DatagramSocket s = this.socket;
                if (closed || kp == null || s == null) return;
                JSONObject ans = new JSONObject(rawJson);
                if(ans.optLong("attempt",-1)!=generation)return;
                sessionId=ans.getString("sid");
                byte[] nextSid = android.util.Base64.decode(ans.getString("sid"), android.util.Base64.NO_WRAP);
                byte[] pubBytes = android.util.Base64.decode(ans.getString("pub"), android.util.Base64.NO_WRAP);
                if (nextSid.length != 16 || pubBytes.length != 65 || pubBytes[0] != 0x04) return;
                ECPublicKey serverPub = decodeP256Public(pubBytes, ((ECPublicKey) kp.getPublic()).getParams());
                KeyAgreement ka = KeyAgreement.getInstance("ECDH");
                ka.init(kp.getPrivate());
                ka.doPhase(serverPub, true);
                byte[] shared = ka.generateSecret();
                this.sid = nextSid;
                this.c2sKey = new SecretKeySpec(hkdf(nextSid, shared, "nexus-direct-c2s-v1"), "AES");
                this.s2cKey = new SecretKeySpec(hkdf(nextSid, shared, "nexus-direct-s2c-v1"), "AES");
                this.supportsChat = ans.optBoolean("chat", false);
                List<InetSocketAddress> cands = new ArrayList<>();
                JSONArray arr = ans.getJSONArray("addrs");
                for (int i = 0; i < arr.length() && cands.size() < 8; i++) {
                    InetSocketAddress parsed = parseAddrPort(arr.getString(i));
                    if (parsed != null) cands.add(parsed);
                }
                if (cands.isEmpty()) { failed(generation); return; }
                this.candidates = cands;
                this.ready = false;
                this.remoteAddr = null;
                this.startedAtMs = SystemClock.elapsedRealtime();
                this.lastPunchMs = this.startedAtMs;
                policy.begin(ans.optBoolean("compare",false));
                this.replay.reset();
                synchronized (stateLock) {
                    Arrays.fill(nextOutId, 0);
                    Arrays.fill(nextInId, 0);
                    outMsgs.clear();
                    inPartial.clear();
                    inReady.clear();
                }
                for (InetSocketAddress c : cands) sendPunch(c);
                // A slow WSS offer must not consume the UDP sampling window.
                timeout.cancel(false);
                timeout=timer.schedule(()->failed(generation),LinkPolicy.PROBE_MS,TimeUnit.MILLISECONDS);
                if (tickFuture != null) tickFuture.cancel(false);
                tickFuture = timer.scheduleWithFixedDelay(()->tick(generation), 20, 20, TimeUnit.MILLISECONDS);
            } catch (Exception ignored) {
                failed(generation);
            }
          }
        });
    }

    private static InetSocketAddress parseAddrPort(String raw) {
        try {
            if (raw.startsWith("[")) {
                int end = raw.indexOf("]:");
                if (end < 0) return null;
                String ip = raw.substring(1, end);
                int port = Integer.parseInt(raw.substring(end + 2));
                if (port <= 0 || port > 65535) return null;
                return new InetSocketAddress(InetAddress.getByName(ip), port);
            }
            int sep = raw.lastIndexOf(':');
            if (sep < 0) return null;
            int port = Integer.parseInt(raw.substring(sep + 1));
            if (port <= 0 || port > 65535) return null;
            return new InetSocketAddress(InetAddress.getByName(raw.substring(0, sep)), port);
        } catch (Exception e) {
            return null;
        }
    }

    private void startReader(DatagramSocket s) {
        Thread t = new Thread(() -> {
            byte[] buf = new byte[2048];
            while (!closed && socket == s) {
                DatagramPacket p = new DatagramPacket(buf, buf.length);
                try {
                    s.receive(p);
                } catch (SocketTimeoutException e) {
                    continue;
                } catch (IOException e) {
                    break;
                }
                if (closed || socket!=s) return;
                int len = p.getLength();
                if (len >= 20 && buf[0] == 0x01 && buf[1] == 0x01 && ByteBuffer.wrap(buf, 4, 4).getInt() == STUN_COOKIE) {
                    handleStun(buf, len);
                    continue;
                }
                if (len < HEADER_LEN + TAG_LEN + 1 || buf[0] != VERSION || buf[1] != DIR_S2C) continue;
                byte[] curSid = this.sid;
                SecretKeySpec key = this.s2cKey;
                if (curSid == null || key == null) continue;
                boolean match = true;
                for (int i = 0; i < 16; i++) if (buf[2 + i] != curSid[i]) { match = false; break; }
                if (!match) continue;
                handlePacket(buf, len, (InetSocketAddress) p.getSocketAddress(), key);
            }
        }, "nexus-direct-rx");
        t.setDaemon(true);
        reader = t;
        t.start();
    }

    private void encryptAndSend(InetSocketAddress to, byte[] plain) {
        DatagramSocket s = this.socket;
        byte[] curSid = this.sid;
        SecretKeySpec key = this.c2sKey;
        if (closed || s == null || to == null || curSid == null || key == null) return;
        try {
            long seq = writeSeq.incrementAndGet();
            byte[] header = new byte[HEADER_LEN];
            header[0] = VERSION;
            header[1] = DIR_C2S;
            System.arraycopy(curSid, 0, header, 2, 16);
            ByteBuffer.wrap(header, 18, 8).putLong(seq);
            byte[] nonce = new byte[12];
            nonce[0] = DIR_C2S;
            ByteBuffer.wrap(nonce, 4, 8).putLong(seq);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key, new GCMParameterSpec(128, nonce));
            cipher.updateAAD(header);
            byte[] ct = cipher.doFinal(plain);
            byte[] wire = new byte[HEADER_LEN + ct.length];
            System.arraycopy(header, 0, wire, 0, HEADER_LEN);
            System.arraycopy(ct, 0, wire, HEADER_LEN, ct.length);
            s.send(new DatagramPacket(wire, wire.length, to));
        } catch (Exception ignored) {}
    }

    private void sendPunch(InetSocketAddress to) {
        ByteBuffer p = ByteBuffer.allocate(9);
        p.put(TYPE_PUNCH).putLong(SystemClock.elapsedRealtimeNanos());
        encryptAndSend(to, p.array());
    }

    private long lastPunchMs;

    private synchronized void tick(long generation) {
        if (closed || attempt!=generation) return;
        long now = SystemClock.elapsedRealtime();
        List<byte[]> toSend = new ArrayList<>();
        InetSocketAddress addr = remoteAddr;
        int probe=policy.ping(now);
        if (probe>0) ws.send("{\"type\":\"directPing\",\"sid\":\""+sessionId+"\",\"seq\":"+probe+"}");
        if (!ready) {
            if (now - lastPunchMs >= 300) {
                lastPunchMs = now;
                for (InetSocketAddress c : candidates) sendPunch(c);
            }
            return;
        }
        if (policy.fallback(now,rttMs,inUse() || !outMsgs.isEmpty() || !inPartial.isEmpty() || !inReady.isEmpty())) {
            closeQuietly(true);
            return;
        }
        if (addr!=null && policy.keep(now)) {
            ByteBuffer p = ByteBuffer.allocate(9);
            p.put(TYPE_KEEPALIVE).putLong(SystemClock.elapsedRealtimeNanos());
            toSend.add(p.array());
        }
        boolean dead = false;
        long rto = Math.max(120L, Math.min(1200L, rttMs * 3L));
        synchronized (stateLock) {
            Iterator<Map.Entry<Long, OutMsg>> it = outMsgs.entrySet().iterator();
            while (it.hasNext()) {
                OutMsg m = it.next().getValue();
                boolean allAcked = true, retried = false;
                for (OutFrag f : m.frags) {
                    if (f.acked) continue;
                    allAcked = false;
                    if (f.sentAt == 0 || now - f.sentAt >= rto) {
                        retried = true;
                        f.sentAt = now;
                        toSend.add(f.payload);
                    }
                }
                if (allAcked) it.remove();
                else if (retried && ++m.tries > 10 && now-m.created>=3000 && m.lane == LANE_CTRL) { dead = true; break; }
            }
            for (InMsg im : inPartial.values()) {
                if (now - im.lastAck >= 40) {
                    im.lastAck = now;
                    toSend.add(buildMsgAck(im.lane, im.msgId, im.fragCnt, im.frags));
                }
            }
        }
        for (FileState fs : filesById.values()) {
            if (now - fs.lastAckAt >= 80 && addr != null) {
                fs.lastAckAt = now;
                toSend.add(buildFileAck(fs));
            }
        }
        if (dead) {
            closeQuietly(true);
            return;
        }
        if (addr != null) {
            for (byte[] pkt : toSend) encryptAndSend(addr, pkt);
        }
    }

    private synchronized void handlePacket(byte[] wire, int len, InetSocketAddress from, SecretKeySpec key) {
        if(closed || key!=s2cKey)return;
        byte[] plain;
        long seq;
        try {
            byte[] header = Arrays.copyOfRange(wire, 0, HEADER_LEN);
            seq = ByteBuffer.wrap(header, 18, 8).getLong();
            byte[] nonce = new byte[12];
            nonce[0] = DIR_S2C;
            System.arraycopy(header, 18, nonce, 4, 8);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, nonce));
            cipher.updateAAD(header);
            plain = cipher.doFinal(wire, HEADER_LEN, len - HEADER_LEN);
        } catch (Exception e) {
            return;
        }
        if (plain.length < 1 || !replay.checkAndMark(seq)) return;
        long now = SystemClock.elapsedRealtime();
        // Late handshakes on an alternate path cannot steal the selected route.
        if (ready && (plain[0]==TYPE_PUNCH_ACK || plain[0]==TYPE_PUNCH) && !from.equals(remoteAddr)) return;
        remoteAddr = from;
        byte ptype = plain[0];
        boolean becameReady = false;
        boolean rttUpdated = false;
        switch (ptype) {
            case TYPE_PUNCH:
                if (plain.length == 9) {
                    byte[] ack = Arrays.copyOf(plain, 9);
                    ack[0] = TYPE_PUNCH_ACK;
                    encryptAndSend(from, ack);

                }
                break;
            case TYPE_PUNCH_ACK:
                if (!ready && plain.length == 9) {
                    long sent = ByteBuffer.wrap(plain, 1, 8).getLong();
                    long diff = (SystemClock.elapsedRealtimeNanos() - sent) / 1_000_000L;
                    if (diff >= 0 && diff < 5000) {
                        rttMs = Math.max(1, diff);
                        rttUpdated = Math.abs(rttMs - lastReportedRtt) >= 2;
                    }
                    if (policy.sample(now,diff,from.toString())) {
                        if(!ws.send("{\"type\":\"directUse\",\"sid\":\""+sessionId+"\"}")){
                            closeQuietly(true);return;
                        }
                        readyAt=now;
                        negotiating=false;
                        ready = true;
                        becameReady = true;
                        if(timeout!=null)timeout.cancel(false);
                    }
                }
                break;
            case TYPE_KEEPALIVE:
                if (plain.length == 9) {
                    byte[] ack = Arrays.copyOf(plain, 9);
                    ack[0] = TYPE_KEEPALIVE_ACK;
                    encryptAndSend(from, ack);
                }
                break;
            case TYPE_KEEPALIVE_ACK:
                if (plain.length == 9) {
                    long sent = ByteBuffer.wrap(plain, 1, 8).getLong();
                    long diff = (SystemClock.elapsedRealtimeNanos() - sent) / 1_000_000L;
                    if (diff >= 0 && diff < 5000) {
                        policy.keepAck(now,diff);
                        rttMs = (rttMs * 3 + Math.max(1, diff)) / 4;
                        rttUpdated = Math.abs(rttMs - lastReportedRtt) >= 2;
                    }
                }
                break;
            case TYPE_MSG_FRAG:
                handleMsgFrag(plain, from, now);
                break;
            case TYPE_MSG_ACK:
                handleMsgAck(plain, from, now);
                break;
            case TYPE_FILE_DATA:
                handleFileData(plain, from, now);
                break;
        }
        if (becameReady) {
            long r = rttMs;
            lastReportedRtt = r;
            String host = from.getAddress().getHostAddress();
            dispatch.execute(() -> listener.onDirectReady(r, host));
        } else if (rttUpdated && ready) {
            long r = rttMs;
            lastReportedRtt = r;
            dispatch.execute(() -> listener.onDirectRtt(r));
        }
    }

    private void handleMsgFrag(byte[] plain, InetSocketAddress from, long now) {
        if (plain.length < 10) return;
        byte lane = plain[1];
        int msgId = ByteBuffer.wrap(plain, 2, 4).getInt();
        int fragIdx = ByteBuffer.wrap(plain, 6, 2).getShort() & 0xFFFF;
        int fragCnt = ByteBuffer.wrap(plain, 8, 2).getShort() & 0xFFFF;
        if (lane < 0 || lane > 2 || fragCnt < 1 || fragCnt > MAX_FRAGS || fragIdx >= fragCnt || msgId <= 0) return;
        List<byte[]> readyMsgs = new ArrayList<>();
        byte[] ackPkt = null;
        synchronized (stateLock) {
            if (msgId <= nextInId[lane]) {
                ackPkt = okAck(lane, msgId, fragCnt);
            } else {
                long k = msgKey(lane, msgId);
                if (inReady.containsKey(k)) {
                    ackPkt = okAck(lane, msgId, fragCnt);
                } else {
                    InMsg im = inPartial.get(k);
                    if (im == null) {
                        if (inPartial.size() >= 64) return;
                        im = new InMsg(lane, msgId, fragCnt, now);
                        inPartial.put(k, im);
                    }
                    if (im.fragCnt == fragCnt && im.frags[fragIdx] == null) {
                        im.frags[fragIdx] = Arrays.copyOfRange(plain, 10, plain.length);
                        im.got++;
                    }
                    if (im.got == im.fragCnt) {
                        ByteArrayOutputStream bos = new ByteArrayOutputStream();
                        for (byte[] f : im.frags) bos.write(f, 0, f.length);
                        inPartial.remove(k);
                        ackPkt = okAck(lane, msgId, fragCnt);
                        inReady.put(k, bos.toByteArray());
                        while (true) {
                            int next = nextInId[lane] + 1;
                            byte[] full = inReady.remove(msgKey(lane, next));
                            if (full == null) break;
                            nextInId[lane] = next;
                            readyMsgs.add(full);
                        }
                    }
                }
            }
        }
        if (ackPkt != null) encryptAndSend(from, ackPkt);
        for (byte[] data : readyMsgs) {
            final byte ln = lane;
            long generation=attempt;
            dispatch.execute(() -> {if(attempt==generation)deliver(ln, data);});
        }
    }

    private void handleMsgAck(byte[] plain, InetSocketAddress from, long now) {
        if (plain.length < 9) return;
        byte lane = plain[1];
        int msgId = ByteBuffer.wrap(plain, 2, 4).getInt();
        int missingCnt = plain[8] & 0xFF;
        if (plain.length < 9 + 2 * missingCnt) return;
        List<byte[]> retx = new ArrayList<>();
        synchronized (stateLock) {
            long k = msgKey(lane, msgId);
            OutMsg m = outMsgs.get(k);
            if (m == null) return;
            policy.proof(now);
            if (missingCnt == 0) {
                outMsgs.remove(k);
                return;
            }
            Set<Integer> miss = new HashSet<>();
            for (int i = 0; i < missingCnt; i++) {
                int idx = ByteBuffer.wrap(plain, 9 + 2 * i, 2).getShort() & 0xFFFF;
                miss.add(idx);
                if (idx < m.frags.length && !m.frags[idx].acked) {
                    m.frags[idx].sentAt = now;
                    retx.add(m.frags[idx].payload);
                }
            }
            int last=ByteBuffer.wrap(plain,7+2*missingCnt,2).getShort() & 0xFFFF;
            int end=LinkPolicy.ackEnd(m.frags.length,missingCnt,last);
            for (int i = 0; i < end; i++) if (!miss.contains(i)) m.frags[i].acked = true;
        }
        for (byte[] pkt : retx) encryptAndSend(from, pkt);
    }

    private void handleFileData(byte[] plain, InetSocketAddress from, long now) {
        if (plain.length < 13) return;
        ByteBuffer b = ByteBuffer.wrap(plain);
        int fileId = b.getInt(1);
        int chunkIdx = b.getInt(5);
        int totalChunks = b.getInt(9);
        FileState fs = filesById.get(fileId);
        if (fs == null || chunkIdx < 0 || chunkIdx >= fs.totalChunks || fs.totalChunks != totalChunks) return;
        List<Map.Entry<Integer, byte[]>> flush = new ArrayList<>();
        boolean advanced = false;
        boolean finished = false;
        synchronized (fs) {
            if (chunkIdx >= fs.cumIdx && !fs.pending.containsKey(chunkIdx)) {
                fs.pending.put(chunkIdx, Arrays.copyOfRange(plain, 13, plain.length));
            }
            while (fs.pending.containsKey(fs.cumIdx)) {
                byte[] chunk = fs.pending.remove(fs.cumIdx);
                flush.add(new AbstractMap.SimpleImmutableEntry<>(fs.cumIdx, chunk));
                fs.cumIdx++;
                advanced = true;
            }
            if (fs.cumIdx >= fs.totalChunks) finished = true;
        }
        if (advanced || chunkIdx % 16 == 0 || finished) {
            fs.lastAckAt = now;
            encryptAndSend(from, buildFileAck(fs));
        }
        if (finished) filesById.remove(fileId);
        if (!flush.isEmpty()) {
            final FileState target = fs;
            dispatch.execute(() -> {
                for (Map.Entry<Integer, byte[]> e : flush) {
                    listener.onDirectFileChunk(target.request, target.fileId, e.getKey(), target.totalChunks, e.getValue());
                }
            });
        }
    }

    private static byte[] buildFileAck(FileState fs) {
        byte[] pkt = new byte[41];
        ByteBuffer b = ByteBuffer.wrap(pkt);
        b.put(TYPE_FILE_ACK);
        synchronized (fs) {
            int cum = fs.cumIdx;
            b.putInt(fs.fileId).putInt(cum);
            long[] words = new long[4];
            for (Integer idx : fs.pending.keySet()) {
                int k = idx - (cum + 1);
                if (k >= 0 && k < 256) words[k / 64] |= 1L << (k % 64);
            }
            for (long w : words) b.putLong(w);
        }
        return pkt;
    }

    private static byte[] okAck(byte lane, int msgId, int fragCnt) {
        byte[] pkt = new byte[9];
        ByteBuffer.wrap(pkt).put(TYPE_MSG_ACK).put(lane).putInt(msgId).putShort((short) fragCnt).put((byte) 0);
        return pkt;
    }

    private static byte[] buildMsgAck(byte lane, int msgId, int fragCnt, byte[][] frags) {
        List<Integer> missing = new ArrayList<>();
        for (int i = 0; i < fragCnt && missing.size() < 32; i++) if (frags[i] == null) missing.add(i);
        byte[] pkt = new byte[9 + 2 * missing.size()];
        ByteBuffer b = ByteBuffer.wrap(pkt);
        b.put(TYPE_MSG_ACK).put(lane).putInt(msgId).putShort((short) fragCnt).put((byte) missing.size());
        for (int m : missing) b.putShort((short) m);
        return pkt;
    }

    private void deliver(byte lane, byte[] data) {
        if (closed) return;
        String text = new String(data, StandardCharsets.UTF_8);
        try {
            if (lane == LANE_CTRL) {
                listener.onDirectMessage(text);
            } else if (lane == LANE_FILE) {
                JSONObject m = new JSONObject(text);
                String op = m.optString("op");
                String req = m.optString("request");
                if ("start".equals(op)) {
                    int fid = m.getInt("fileId");
                    long size = m.getLong("size");
                    int chunks = m.getInt("chunks");
                    String name = m.getString("name");
                    if (chunks > 0) filesById.put(fid, new FileState(req, fid, chunks));
                    listener.onDirectFileStart(req, fid, name, size, chunks);
                } else if ("error".equals(op)) {
                    listener.onDirectFileError(req, m.optString("error", "下载失败"));
                }
            } else if (lane == LANE_HTTP) {
                JSONObject m = new JSONObject(text);
                int id = m.optInt("id");
                ChatRequests.Receiver hl = httpListeners.get(id);
                if (hl == null) return;
                String op = m.optString("op");
                if ("res".equals(op)) hl.onResponse(m.getInt("status"), m.optString("retryAfter", ""));
                else if ("data".equals(op)) hl.onData(m.optString("chunk", ""));
                else if ("end".equals(op)) { httpListeners.remove(id); hl.onEnd(); }
                else if ("err".equals(op)) { httpListeners.remove(id); hl.onError(m.optString("message", "请求失败"), m.optBoolean("connected", false)); }
            }
        } catch (Exception ignored) {}
    }

    boolean sendCtrl(String json) { return sendMsg(LANE_CTRL, json.getBytes(StandardCharsets.UTF_8)); }

    @Override public synchronized int startHttp(String method, String path, Map<String, String> headers, String body, ChatRequests.Receiver hl) {
        if (!supportsChat()) return -1;
        int id = nextHttpId.getAndIncrement();
        try {
            httpListeners.put(id, hl);
            JSONObject h = new JSONObject();
            for (Map.Entry<String, String> e : headers.entrySet()) h.put(e.getKey(), e.getValue());
            JSONObject req = new JSONObject()
                .put("id", id).put("op", "req").put("method", method).put("path", path)
                .put("headers", h).put("body", body == null ? "" : body);
            if (!sendMsg(LANE_HTTP, req.toString().getBytes(StandardCharsets.UTF_8))) {
                httpListeners.remove(id);
                return -1;
            }
            return id;
        } catch (Exception e) {
            httpListeners.remove(id);
            return -1;
        }
    }

    @Override public void cancelHttp(int id) {
        if (id <= 0) return;
        httpListeners.remove(id);
        try {
            JSONObject msg = new JSONObject().put("id", id).put("op", "cancel");
            sendMsg(LANE_HTTP, msg.toString().getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {}
    }

    private synchronized boolean sendMsg(byte lane, byte[] payload) {
        InetSocketAddress addr = remoteAddr;
        if (!isReady() || addr == null) return false;
        int fragCnt = Math.max(1, (payload.length + MAX_FRAG - 1) / MAX_FRAG);
        if (fragCnt > MAX_FRAGS) return false;
        List<byte[]> toSend = new ArrayList<>(fragCnt);
        long now = SystemClock.elapsedRealtime();
        synchronized (stateLock) {
            if (outMsgs.size() > 512) return false;
            int msgId = ++nextOutId[lane];
            OutFrag[] frags = new OutFrag[fragCnt];
            for (int i = 0; i < fragCnt; i++) {
                int lo = i * MAX_FRAG, hi = Math.min(lo + MAX_FRAG, payload.length);
                byte[] pkt = new byte[10 + (hi - lo)];
                ByteBuffer b = ByteBuffer.wrap(pkt);
                b.put(TYPE_MSG_FRAG).put(lane).putInt(msgId).putShort((short) i).putShort((short) fragCnt);
                b.put(payload, lo, hi - lo);
                frags[i] = new OutFrag(pkt, now);
                toSend.add(pkt);
            }
            outMsgs.put(msgKey(lane, msgId), new OutMsg(lane, msgId, frags));
        }
        long generation=attempt;
        sender.execute(() -> {
            for (byte[] pkt : toSend) {
                synchronized(this) {
                    if(closed || generation!=attempt)return;
                    encryptAndSend(addr,pkt);
                }
            }
        });
        return true;
    }

    void close() { closeQuietly(false); }

    synchronized void shutdown() {
        closeQuietly(false);
        timer.shutdownNow();
        dispatch.shutdownNow();
        sender.shutdownNow();
    }

    private synchronized void closeQuietly(boolean notify) {
        if(closed)return;
        boolean wasReady = ready;
        long now=SystemClock.elapsedRealtime();
        if(notify || wasReady && now-readyAt<60000)policy.failed(now);
        if(notify && ws!=null && sessionId!=null)
            ws.send("{\"type\":\"directStop\",\"sid\":\""+sessionId+"\"}");
        if(timeout!=null){timeout.cancel(false);timeout=null;}
        long generation=++attempt;
        closed = true;
        negotiating=false;
        stunTx=null;
        ws=null; sessionId=null; sid=null; keyPair=null; c2sKey=s2cKey=null;
        ready = false;
        remoteAddr = null;
        if (tickFuture != null) { tickFuture.cancel(false); tickFuture = null; }
        DatagramSocket s = socket;
        socket = null;
        if (s != null) try { s.close(); } catch (Exception ignored) {}
        filesById.clear();
        List<ChatRequests.Receiver> pendingHttp = new ArrayList<>(httpListeners.values());
        httpListeners.clear();
        for (ChatRequests.Receiver hl : pendingHttp) dispatch.execute(() -> hl.onError("直连中断", false));
        synchronized (stateLock) { outMsgs.clear(); inPartial.clear(); inReady.clear(); }
        if (notify) dispatch.execute(() -> {
            if(attempt==generation)listener.onDirectClosed(wasReady?"fallback":"probe");
        });
    }

    private static byte[] hkdf(byte[] salt, byte[] secret, String info) throws Exception {
        Mac m = Mac.getInstance("HmacSHA256");
        m.init(new SecretKeySpec(salt, "HmacSHA256"));
        byte[] prk = m.doFinal(secret);
        m.init(new SecretKeySpec(prk, "HmacSHA256"));
        m.update(info.getBytes(StandardCharsets.UTF_8));
        m.update((byte) 1);
        return m.doFinal();
    }

    private static byte[] encodeP256Public(ECPublicKey pub) {
        byte[] out = new byte[65];
        out[0] = 0x04;
        copyFixed32(pub.getW().getAffineX(), out, 1);
        copyFixed32(pub.getW().getAffineY(), out, 33);
        return out;
    }

    private static void copyFixed32(BigInteger v, byte[] dst, int off) {
        byte[] b = v.toByteArray();
        int srcPos = b.length > 32 ? b.length - 32 : 0;
        int len = Math.min(32, b.length);
        System.arraycopy(b, srcPos, dst, off + (32 - len), len);
    }

    private static ECPublicKey decodeP256Public(byte[] raw, ECParameterSpec spec) throws Exception {
        byte[] x = Arrays.copyOfRange(raw, 1, 33);
        byte[] y = Arrays.copyOfRange(raw, 33, 65);
        ECPoint pt = new ECPoint(new BigInteger(1, x), new BigInteger(1, y));
        return (ECPublicKey) KeyFactory.getInstance("EC").generatePublic(new ECPublicKeySpec(pt, spec));
    }
}
