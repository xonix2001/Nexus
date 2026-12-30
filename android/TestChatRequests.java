package org.nexus.mobile;

import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import okhttp3.*;

public class TestChatRequests {
    private static final class FakeTunnel implements ChatRequests.Tunnel {
        final List<ChatRequests.Receiver> accepted = new ArrayList<>();
        final List<Integer> cancelled = new ArrayList<>();
        public int startHttp(String method, String path, Map<String,String> headers, String body, ChatRequests.Receiver s) {
            accepted.add(s);
            return accepted.size();
        }
        public void cancelHttp(int id) { cancelled.add(id); }
    }

    private static void require(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    public static void main(String[] args) throws Exception {
        ChatRequests.Route custom = new ChatRequests.Route("https://example.invalid", "api", "secret", true);
        Request other = custom.request("/models").build();
        require(!custom.local && other.url().toString().equals("https://example.invalid/models"));
        require("Bearer api".equals(other.header("Authorization")) && other.header("X-Api-Key") == null);
        for (boolean local : new boolean[]{true,false}) {
            ChatRequests.Route route = new ChatRequests.Route(ChatRequests.DEFAULT_BASE, "api", "paired", local);
            String endpoint = Deployment.RELAY+"/ws";
            Request models = route.request("/models").build();
            require(models.url().toString().equals(endpoint+"?mobile=models"));
            require("Bearer paired".equals(models.header("Authorization")) && "api".equals(models.header("X-Api-Key")));
            require(route.request("/responses").build().url().toString().equals(endpoint+"?mobile=responses"));
            require(route.request("/chat/completions").build().url().toString().equals(endpoint+"?mobile=chat"));
        }
        try {
            new ChatRequests.Route(ChatRequests.DEFAULT_BASE, "api", "", false).request("/models");
            throw new AssertionError("unpaired");
        } catch (IllegalStateException expected) {}
        AtomicInteger posts = new AtomicInteger();
        OkHttpClient fakeHttp = new OkHttpClient.Builder().addInterceptor(chain -> {
            posts.incrementAndGet();
            return new Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(200).message("OK").body(ResponseBody.create(null, "data: via-http\n\ndata: [DONE]")).build();
        }).build();
        try {
            BlockingQueue<Runnable> ui = new LinkedBlockingQueue<>();
            List<String> got = new ArrayList<>();
            FakeTunnel direct = new FakeTunnel();
            ChatRequests requests = new ChatRequests(fakeHttp, ui::add,
                (id, type, text) -> {
                    if ("batch".equals(type)) {
                        for(String line : text.split("\n",-1))got.add(id+"-data-"+line);
                    } else got.add(id + "-" + type + "-" + text);
                });
            for (int i=1; i<=ChatRequests.LIMIT; i++) {
                require(requests.start(""+i, custom, "/responses", "", direct));
            }
            require(!requests.start("5", custom, "/responses", "", direct));
            require(!requests.start("1", custom, "/responses", "", direct));
            ChatRequests.Receiver a = direct.accepted.get(0), b = direct.accepted.get(1);
            a.onResponse(200, "");
            b.onResponse(200, "");
            a.onData("data: 一\r\nda");
            b.onData("data: 二\n");
            a.onData("ta: 末尾");
            a.onEnd();
            a.onError("", false);
            b.onEnd();
            requests.stop("2");
            require(direct.cancelled.equals(Collections.singletonList(2)));
            direct.accepted.get(2).onError("", false);
            direct.accepted.get(3).onResponse(429, "90");
            direct.accepted.get(3).onEnd();
            while (!ui.isEmpty()) ui.remove().run();
            require(got.size() == 5 && got.subList(0,3).equals(Arrays.asList("1-data-一","1-data-末尾","1-end-")));
            require(got.get(3).startsWith("3-error-") && got.get(4).startsWith("4-error-请求失败 HTTP 429"));
            require(posts.get() == 0);
            require(requests.start("5", custom, "/responses", "", null));
            while (got.size()<8) Objects.requireNonNull(ui.poll(3,TimeUnit.SECONDS)).run();
            require(got.subList(5,8).equals(Arrays.asList("5-data-via-http","5-data-[DONE]","5-end-")));
            require(requests.start("6", custom, "/responses", "", direct));
            ChatRequests.Receiver burst = direct.accepted.get(4);
            burst.onResponse(200,"");
            for(int i=0;i<2000;i++)burst.onData("data: 编号"+i+"🧪\n");
            burst.onEnd();
            require(ui.size()==43);
            while (!ui.isEmpty()) ui.remove().run();
            for(int i=0;i<2000;i++)require(got.get(8+i).equals("6-data-编号"+i+"🧪"));
            require(got.get(2008).equals("6-end-"));
            requests.shutdown();
            require(posts.get() == 1);
            System.out.println("PASS parallel chat, queued final UTF-8 data, scoped stop, 429, HTTP and no POST replay on direct loss");
            System.out.println("PASS 2000 ordered data lines in 42 bounded WebView batches before EOF");
        } finally {
            fakeHttp.dispatcher().executorService().shutdownNow();
        }
    }
}
