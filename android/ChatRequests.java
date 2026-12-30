package org.nexus.mobile;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executor;
import okhttp3.*;

/** One independent delivery queue per chat. No POST replay after dispatch. */
final class ChatRequests {
    static final int LIMIT = 4;

    static final String DEFAULT_BASE = Deployment.RELAY+"/v1";
    static final String PAIR_HINT = "请在连接设置中绑定远程设备后再使用默认聊天服务";

    static final class Route {
        final String base, api, phone;
        final boolean local;

        Route(String base, String api, String phone, boolean local) {
            this.base = base;
            this.api = api;
            this.phone = DEFAULT_BASE.equals(base) ? phone : "";
            this.local = DEFAULT_BASE.equals(base) && local && !Deployment.GATEWAY.isEmpty();
        }

        Request.Builder request(String sub) {
            if (!DEFAULT_BASE.equals(base)) {
                return new Request.Builder().url(base + sub).header("Authorization", "Bearer " + api);
            }
            if (phone.isEmpty()) throw new IllegalStateException(PAIR_HINT);
            String op;
            switch (sub) {
                case "/models": op = "models"; break;
                case "/responses": op = "responses"; break;
                case "/chat/completions": op = "chat"; break;
                default: throw new IllegalArgumentException("Unsupported chat operation");
            }
            String endpoint = Deployment.RELAY+"/ws";
            return new Request.Builder().url(endpoint + "?mobile=" + op)
                .header("Authorization", "Bearer " + phone).header("X-Api-Key", api);
        }

        Call call(OkHttpClient client, Request req) {
            if (!local) return client.newCall(req);
            // Never resolve a paired hotspot request through public DNS, even on a network change.
            return client.newBuilder().proxy(java.net.Proxy.NO_PROXY)
                .dns(host -> java.util.Collections.singletonList(java.net.InetAddress.getByName(Deployment.GATEWAY)))
                .build().newCall(req);
        }
    }

    interface Receiver {
        void onResponse(int status, String retryAfter);
        void onData(String chunk);
        void onEnd();
        void onError(String message, boolean connected);
    }

    interface Tunnel {
        int startHttp(String method, String path, Map<String, String> headers, String body, Receiver receiver);
        void cancelHttp(int id);
    }

    interface Sink {
        void accept(String id, String event, String value);
    }

    private final OkHttpClient client;
    private final Executor ui;
    private final Sink sink;
    private final ConcurrentHashMap<String, Stream> active = new ConcurrentHashMap<>();
    private boolean closed;

    ChatRequests(OkHttpClient client, Executor ui, Sink sink) {
        this.client = client;
        this.ui = ui;
        this.sink = sink;
    }

    synchronized boolean start(String id, Route route, String sub, String body, Tunnel tunnel) {
        if (closed || id == null || !id.matches("[0-9]{1,20}") || active.size() >= LIMIT || active.containsKey(id)) {
            return false;
        }
        Stream stream = new Stream(id, tunnel);
        active.put(id, stream);
        try {
            if (tunnel != null) {
                Map<String,String> headers = new HashMap<>();
                headers.put("Authorization", "Bearer " + route.api);
                headers.put("Content-Type", "application/json");
                headers.put("Accept", "text/event-stream");
                stream.directId = tunnel.startHttp("POST", "/v1" + sub, headers, body, stream);
                // Only a synchronous rejection means nothing was queued. A lost
                // ACK or a tunnel closing before headers cannot establish that.
                if (stream.directId > 0 || stream.terminal) return true;
            }
            Request req = route.request(sub)
                .header("Accept", "text/event-stream").header("Accept-Encoding", "identity")
                .post(RequestBody.create(MediaType.parse("application/json"), body)).build();
            stream.http = route.call(client, req);
            stream.http.enqueue(stream);
        } catch (RuntimeException ex) {
            stream.post("error", "无法启动请求，请检查连接设置");
        }
        return true;
    }

    synchronized void stop(String id) {
        Stream s = active.remove(id);
        if (s == null) return;
        if (s.http != null) s.http.cancel();
        if (s.directId > 0) s.tunnel.cancelHttp(s.directId);
    }

    boolean running(){return !active.isEmpty();}

    synchronized void shutdown() {
        closed = true;
        for (String id : active.keySet()) stop(id);
    }

    private final class Stream implements Receiver, Callback {
        final String id;
        final Tunnel tunnel;
        final StringBuilder tail = new StringBuilder();
        int directId = -1;
        Call http;
        volatile boolean terminal;
        boolean receivedHeaders;
        ArrayList<String> pending;
        int pendingSize;

        Stream(String id, Tunnel tunnel) {
            this.id = id;
            this.tunnel = tunnel;
        }

        synchronized void post(String event, String value) {
            if (terminal || active.get(id) != this) return;
            if ("data".equals(event)) {
                // The input parser has already split the stream on LF. Group
                // nearby lines into a single WebView crossing, without adding
                // a timer to the first token or mixing separate conversations.
                if (pending != null && pending.size() < 48 && pendingSize + value.length() <= 65536) {
                    pending.add(value);
                    pendingSize += value.length();
                    return;
                }
                ArrayList<String> batch = new ArrayList<>();
                batch.add(value);
                pending=batch;
                pendingSize=value.length();
                ui.execute(() -> {
                    synchronized (Stream.this) {
                        if (pending == batch) pending=null;
                    }
                    if (active.get(id) != this) return;
                    if (batch.size()==1) sink.accept(id, "data", batch.get(0));
                    else sink.accept(id, "batch", String.join("\n",batch));
                });
                return;
            }
            terminal = true;
            // Remove only when the UI reaches this event. Earlier deltas may
            // still be queued, even after a fast response has completely ended.
            ui.execute(() -> {
                if (!active.remove(id, this)) return;
                sink.accept(id, event, value);
            });
        }

        private void line(String s) {
            if (s.startsWith("data:")) post("data", s.substring(5).trim());
            else if (s.startsWith("{")) post("data", s);
        }

        @Override public synchronized void onResponse(int status, String retryAfter) {
            receivedHeaders = true;
            if (status < 200 || status >= 300) {
                String hint = status == 429 ? "，请求受限，请稍后再试" :
                    ReadRetry.temporary(status) ? "，服务暂时不可用" : "，请检查密钥、模型及思考强度";
                post("error", "请求失败 HTTP " + status + hint);
            }
        }

        @Override public synchronized void onData(String chunk) {
            if (terminal || !receivedHeaders) return;
            tail.append(chunk);
            int start = 0, end;
            while ((end = tail.indexOf("\n", start)) >= 0) {
                line(tail.substring(start, end).trim());
                start = end + 1;
            }
            if (start > 0) tail.delete(0, start);
        }

        @Override public synchronized void onEnd() {
            if (!receivedHeaders) { onError("", false); return; }
            if (tail.length() > 0) line(tail.toString().trim());
            post("end", "");
        }

        @Override public void onError(String message, boolean connected) {
            post("error", "直连中断，未自动重发");
        }

        @Override public void onFailure(Call call, IOException err) {
            post("error", "连接失败 · " + ReadRetry.reason(err));
        }

        @Override public void onResponse(Call call, Response response) {
            try (Response resp = response) {
                if (resp.code() == 401 && "required".equals(resp.header("Nexus-Pairing")) &&
                        call.request().header("X-Api-Key") != null) {
                    post("error", PAIR_HINT);
                    return;
                }
                onResponse(resp.code(), resp.header("Retry-After"));
                if (terminal) return;
                okio.BufferedSource reader = resp.body().source();
                String s;
                while (active.get(id) == this && (s = reader.readUtf8Line()) != null) line(s.trim());
                onEnd();
            } catch (IOException e) {
                post("error", "回复连接中断，未自动重发");
            }
        }
    }
}
