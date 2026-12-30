package org.nexus.mobile;

import java.io.*;
import java.net.*;
import java.security.cert.CertificateException;
import javax.net.ssl.*;
import okhttp3.*;

final class ReadRetry implements Interceptor {
    private static final class Attempt { boolean connected; }

    // Network interceptors run after DNS/TCP/TLS and before writing HTTP headers.
    static OkHttpClient chat(OkHttpClient base){
        return base.newBuilder().retryOnConnectionFailure(false).connectTimeout(6,java.util.concurrent.TimeUnit.SECONDS)
            .addInterceptor(chain->{
                Attempt state=new Attempt();
                Request request=chain.request().newBuilder().tag(Attempt.class,state).build();
                for(int i=0;;i++){
                    try{return chain.proceed(request);}
                    catch(IOException e){
                        if(state.connected || chain.call().isCanceled() || i>=2 || !transientError(e))throw e;
                        try{Thread.sleep(200L<<i);}
                        catch(InterruptedException interrupted){Thread.currentThread().interrupt();throw new InterruptedIOException();}
                        if(chain.call().isCanceled())throw new InterruptedIOException();
                    }
                }
            }).addNetworkInterceptor(chain->{
                chain.request().tag(Attempt.class).connected=true;
                Response response=chain.proceed(chain.request());
                // OkHttp otherwise resubmits a 503 with Retry-After: 0 even for POST.
                if(response.code()==503 && "0".equals(response.header("Retry-After")))
                    return response.newBuilder().removeHeader("Retry-After").build();
                return response;
            }).build();
    }

    static boolean transientError(IOException e){
        for(Throwable cause=e;cause!=null;cause=cause.getCause()){
            if(cause instanceof CertificateException || cause instanceof SSLPeerUnverifiedException)return false;
        }
        return e instanceof SocketException || e instanceof SocketTimeoutException ||
            e instanceof UnknownHostException || e instanceof EOFException || e instanceof SSLException;
    }

    static boolean temporary(int status){
        return status==502 || status==503 || status==504 || status==520 ||
            status==522 || status==524 || status==530;
    }

    static String reason(Exception e){
        if(e instanceof UnknownHostException)return "域名解析失败";
        if(e instanceof SocketTimeoutException)return "网络超时";
        if(e instanceof SSLException)return transientError((IOException)e)?"TLS 连接中断":"证书验证失败";
        if(e instanceof SocketException || e instanceof EOFException)return "网络连接中断";
        return "读取失败";
    }

    @Override public Response intercept(Chain chain) throws IOException {
        Request request=chain.request();
        if(!request.method().equals("GET"))return chain.proceed(request);
        for(int i=0;;i++){
            if(chain.call().isCanceled())throw new InterruptedIOException();
            long delay=350L<<i;
            try{
                Response response=chain.proceed(request);
                int status=response.code();
                if(i>=4 || response.header("Retry-After")!=null || !temporary(status))return response;
                if(status==530)delay=1000L<<i;
                response.close();
            }catch(IOException e){
                if(i>=4 || !transientError(e) || chain.call().isCanceled())throw e;
            }
            try{Thread.sleep(delay);}
            catch(InterruptedException e){Thread.currentThread().interrupt();throw new InterruptedIOException();}
        }
    }
}
