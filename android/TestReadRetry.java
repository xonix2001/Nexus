package org.nexus.mobile;
import java.io.IOException;
import java.util.concurrent.atomic.AtomicInteger;
import javax.net.ssl.SSLHandshakeException;
import java.security.cert.CertificateException;
import okhttp3.*;

public class TestReadRetry {
    static void test(String method,int expected,int status,IOException err) throws Exception {
        AtomicInteger calls=new AtomicInteger();
        OkHttpClient client=new OkHttpClient.Builder().addInterceptor(new ReadRetry()).addInterceptor(chain->{
            int n=calls.incrementAndGet();
            if(err!=null && n==1)throw err;
            return new Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(n==1?status:200).message("test").body(ResponseBody.create(null,"")).build();
        }).build();
        Request.Builder request=new Request.Builder().url("https://example.invalid");
        if(method.equals("POST"))request.post(RequestBody.create(null,""));
        try(Response r=client.newCall(request.build()).execute()){
            if(expected==2 && r.code()!=200)throw new AssertionError();
        }catch(IOException e){if(e!=err||expected!=1)throw e;}
        if(calls.get()!=expected)throw new AssertionError();
    }
    public static void main(String[] args) throws Exception {
        AtomicInteger attempts=new AtomicInteger();
        OkHttpClient chat=ReadRetry.chat(new OkHttpClient.Builder().retryOnConnectionFailure(false)
            .dns(host->{
                if(attempts.incrementAndGet()==1)throw new java.net.UnknownHostException();
                return java.util.Collections.singletonList(java.net.InetAddress.getLoopbackAddress());
            }).build());
        try(java.net.ServerSocket server=new java.net.ServerSocket(0,1,java.net.InetAddress.getLoopbackAddress())){
            server.setSoTimeout(3000);
            Thread drop=new Thread(()->{
                try(java.net.Socket s=server.accept()){s.getInputStream().read();}
                catch(IOException ex){throw new AssertionError(ex);}
            });
            drop.start();
            Request req=new Request.Builder().url("http://chat.invalid:"+server.getLocalPort())
                .post(RequestBody.create(null,"one")).build();
            try{chat.newCall(req).execute();throw new AssertionError();}
            catch(IOException expected){}
            drop.join();
            if(attempts.get()!=2)throw new AssertionError("expected one DNS retry and no replay after write");
        }
        test("GET",2,530,null);
        test("GET",2,0,new SSLHandshakeException("abrupt disconnect"));
        test("GET",1,0,(IOException)new SSLHandshakeException("invalid certificate").initCause(new CertificateException()));
        test("GET",1,401,null);
        test("POST",1,503,null);
        System.out.println("PASS network retry, certificate, authorization and POST isolation");
    }
}
