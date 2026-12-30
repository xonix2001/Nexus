package org.nexus.mobile;

import android.app.Activity;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.RGBLuminanceSource;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.net.Uri;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.LinkProperties;
import android.net.RouteInfo;
import android.os.SystemClock;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import android.provider.MediaStore;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.content.*;
import android.graphics.*;
import android.speech.*;
import android.speech.tts.*;
import android.security.keystore.*;
import android.util.Base64;
import android.webkit.*;
import okhttp3.*;
import org.json.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.FutureTask;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;
import java.security.KeyStore;

public class MainActivity extends Activity {
    private WebView web;
    private SharedPreferences prefs;
    private SpeechRecognizer recognizer;
    private TextToSpeech tts;
    private boolean ready;
    private int pickLimit=1;
    private ChatRequests chatRequests;
    private ChatLibrary library;
    private volatile FutureTask<String> initialChats;
    private volatile Call catalog;
    private final java.util.concurrent.atomic.AtomicLong quotaRead=new java.util.concurrent.atomic.AtomicLong();
    private volatile WebSocket socket;
    private DirectTunnel direct;
    private volatile int catalogDirectHttp = -1;
    private volatile boolean fileViaDirect;
    private volatile long fileStartMs;
    private final Object connectLock = new Object();
    private volatile boolean wsOpen, wsLocal, pageLoaded, explicitConnect;
    private volatile long skipAutoRetry;
    private static final String HOTSPOT=Deployment.GATEWAY;
    private volatile long skipHotspot,skipLocalSocket;
    private boolean hotspot(){
        if(HOTSPOT.isEmpty())return false;
        ConnectivityManager cm=getSystemService(ConnectivityManager.class);
        Network net=cm.getActiveNetwork();
        if(net==null||cm.getDefaultProxy()!=null)return false;
        NetworkCapabilities caps=cm.getNetworkCapabilities(net);
        if(caps==null||!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)||
                !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN))return false;
        LinkProperties links=cm.getLinkProperties(net);
        if(links!=null)for(RouteInfo route:links.getRoutes()){
            if(route.isDefaultRoute()&&route.getGateway()!=null&&HOTSPOT.equals(route.getGateway().getHostAddress()))return true;
        }
        return false;
    }
    // Change only the route. Keep SNI, HTTPS hostname verification and the system trust store.
    private final OkHttpClient client = new OkHttpClient.Builder().followRedirects(false)
        .eventListener(new okhttp3.EventListener(){
            @Override public void connectFailed(Call call,InetSocketAddress address,Proxy proxy,Protocol protocol,IOException e){
                if(call.request().url().port()==443&&call.request().url().queryParameter("mobile")!=null
                        &&HOTSPOT.equals(address.getHostString()))skipHotspot=SystemClock.elapsedRealtime()+60000;
            }
        })
        .retryOnConnectionFailure(false).readTimeout(150,TimeUnit.SECONDS).build();

    private final OkHttpClient chats=ReadRetry.chat(client);
    private final OkHttpClient reads=client.newBuilder().retryOnConnectionFailure(true).addInterceptor(new ReadRetry())
        .connectTimeout(7,TimeUnit.SECONDS).readTimeout(15,TimeUnit.SECONDS)
        .callTimeout(32,TimeUnit.SECONDS).build();
    private volatile boolean stableRelay;
    private String instance;
    private Network lastNetwork;
    private InetAddress lastRelayAddress;
    private Runnable dialDeadline;
    private long dialStarted;
    private void clearDeadline(){
        if(dialDeadline!=null)web.removeCallbacks(dialDeadline);
        dialDeadline=null;
    }
    private final Runnable changeRoute=()->{
        if(isDestroyed())return;
        Network next=getSystemService(ConnectivityManager.class).getActiveNetwork();
        if(next==null||next.equals(lastNetwork))return;
        boolean changed=lastNetwork!=null;
        lastNetwork=next;
        skipHotspot=skipLocalSocket=skipAutoRetry=0;
        client.connectionPool().evictAll();
        synchronized(connectLock){
            if(changed){
                lastRelayAddress=null;
                // A TCP socket on the old default network can look open for
                // tens of seconds. Resume the same phone slot on the new path.
                if(socket!=null){
                    boolean resume=wsOpen||explicitConnect;
                    new Bridge().disconnect();
                    if(resume)emit("offline","网络已切换，正在恢复连接…");
                }
                direct.resetNetwork();
            }
            if(pageLoaded&&socket==null)connectInternalLocked(true);
        }
    };
    private final ConnectivityManager.NetworkCallback networkChanges=new ConnectivityManager.NetworkCallback(){
        @Override public void onAvailable(Network network){
            web.removeCallbacks(changeRoute);
            web.postDelayed(changeRoute,400);
        }
    };
    private boolean relayOnly(){return prefs.getBoolean("relayOnly",false);}
    private void tryDirect(boolean manual){
        synchronized(connectLock){
            if(socket==null||!wsOpen||wsLocal||!stableRelay||relayOnly()||direct==null||
                    direct.isReady()||direct.probing()||(!manual&&direct.retryIn()>0)||hotspot())return;
            direct.startOffer(socket,manual);
            emitConn();
        }
    }

    @Override public void onCreate(Bundle b) {
        super.onCreate(b);
        ConnectivityManager cm=getSystemService(ConnectivityManager.class);
        lastNetwork=cm.getActiveNetwork();
        direct=new DirectTunnel(cm,new DirectTunnel.Listener(){
            public void onDirectReady(long rttMs,String peer){emitConn();}
            public void onDirectRtt(long rttMs){emitConn();}
            public void onDirectMessage(String message){
                WebSocket origin=socket;
                web.post(()->{if(!isDestroyed()&&origin!=null&&origin==socket)web.evaluateJavascript("receive(\"remote\","+JSONObject.quote(message)+")",null);});
            }
            public void onDirectFileStart(String req,int fid,String name,long size,int chunks){directFileStart(req,name,size);}
            public void onDirectFileChunk(String req,int fid,int idx,int total,byte[] data){directFileChunk(req,data);}
            public void onDirectFileError(String req,String err){if(req.equals(transfer))finishFile(err);}
            public void onDirectClosed(String reason){
                emitConn();
                if(!"fallback".equals(reason))return;
                if(wsOpen)emit("resync","");
                if(fileViaDirect&&transfer!=null)finishFile("直连中断，请重试");
            }
        });
        prefs=getSharedPreferences("nexus-"+Uri.encode(Deployment.RELAY),MODE_PRIVATE);
        instance=prefs.getString("linkInstance","");
        if(instance.isEmpty()){
            instance=UUID.randomUUID().toString();
            prefs.edit().putString("linkInstance",instance).apply();
        }
        library=new ChatLibrary(this,prefs);
        // Start the one-time import while WebView loads its renderer. The
        // loading cover contains no chat data and never delays a ready page.
        android.widget.FrameLayout frame=new android.widget.FrameLayout(this);
        android.widget.LinearLayout cover=new android.widget.LinearLayout(this);
        cover.setGravity(android.view.Gravity.CENTER);
        cover.setOrientation(android.widget.LinearLayout.VERTICAL);
        cover.setClickable(true);
        int side=Math.round(80*getResources().getDisplayMetrics().density);
        android.widget.ImageView mark=new android.widget.ImageView(this);
        mark.setImageDrawable(getApplicationInfo().loadIcon(getPackageManager()));
        mark.setContentDescription("Nexus");
        cover.addView(mark,side,side);
        android.widget.TextView status=new android.widget.TextView(this);
        status.setTextSize(15);
        status.setPadding(0,side/7,0,0);
        status.setAccessibilityLiveRegion(android.view.View.ACCESSIBILITY_LIVE_REGION_POLITE);
        cover.addView(status);
        boolean night=new Bridge().nightMode();
        try{
            String theme=new JSONObject(prefs.getString("appearance","{}")).optString("theme");
            if("light".equals(theme)||"dark".equals(theme))night="dark".equals(theme);
        }catch(JSONException ignored){}
        final boolean dark=night;
        cover.setBackgroundColor(dark?0xff15171a:0xfffcfcfd);
        status.setTextColor(dark?0xffaab2c1:0xff606875);
        frame.addView(cover);
        setContentView(frame);
        FutureTask<String> first=new FutureTask<>(()->{
            if(prefs.contains("history"))status.post(()->status.setText("正在整理本机聊天记录…"));
            return library.index();
        });
        initialChats=first;
        new Thread(first,"Nexus-ChatIndex").start();
        web=new WebView(this);
        chatRequests=new ChatRequests(chats, r->web.post(r), (id,event,value)->{
            if(!isDestroyed())web.evaluateJavascript("receiveChat("+JSONObject.quote(id)+","+
                JSONObject.quote(event)+","+JSONObject.quote(value)+")",null);
        });
        frame.addView(web,0);
        new Bridge().styleSystemBars(dark);
        frame.setOnApplyWindowInsetsListener((v,insets)->{
            v.setPadding(insets.getSystemWindowInsetLeft(),insets.getSystemWindowInsetTop(),
                         insets.getSystemWindowInsetRight(),insets.getSystemWindowInsetBottom());
            return insets.consumeSystemWindowInsets();
        });
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.getSettings().setBlockNetworkLoads(true);
        web.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView w,WebResourceRequest r){return true;}
            @Override public void onPageFinished(WebView w,String url){
                if(restarting||pageLoaded)return;
                w.evaluateJavascript("window.nexusReady===true",result->{
                    if(isDestroyed()||restarting||pageLoaded)return;
                    if(externalPage&&!"true".equals(result)){recoverPage();return;}
                    pageLoaded=true;
                    w.postVisualStateCallback(1,new WebView.VisualStateCallback(){
                        @Override public void onComplete(long id){
                            if(isDestroyed()||restarting)return;
                            w.removeCallbacks(loadTimeout);
                            try{if(externalPage)hot.ready();}
                            catch(IOException error){recoverPage();return;}
                            frame.removeView(cover);
                            firstFrameReady=true;
                            if(hot!=null&&hot.recovered)emit("notice","更新未能启动，已恢复可用版本");
                            emit("release",releaseStatus);
                            emitConn();
                            connectInternal(true);
                            pollNow();
                        }
                    });
                });
            }
        });
        web.addJavascriptInterface(new Bridge(),"Phone");
        cm.registerDefaultNetworkCallback(networkChanges);
        try{
            android.content.pm.PackageInfo info=getPackageManager().getPackageInfo(getPackageName(),0);
            installedBuild=(int)info.getLongVersionCode();
            displayVersion=info.versionName;
        }catch(Exception e){throw new IllegalStateException(e);}
        new Thread(()->{
            HotUpdate store=null;
            HotUpdate.Page page=null;
            try(InputStream stamp=getAssets().open("native-id")){
                store=new HotUpdate(new File(getNoBackupFilesDir(),"ui"),installedBuild,
                        new String(HotUpdate.read(stamp,64),"UTF-8"),MainActivity::authenticate);
                page=store.open();
            }catch(Exception error){store=null;}
            String html;
            if(page!=null){
                html=page.html;
                displayVersion=page.release.version;
            }else try(InputStream in=getAssets().open("index.html")){
                html=new String(HotUpdate.read(in,HotUpdate.HTML_LIMIT),"UTF-8");
            }catch(IOException e){throw new IllegalStateException(e);}
            final HotUpdate opened=store;
            final boolean downloaded=page!=null;
            runOnUiThread(()->{
                if(isDestroyed())return;
                hot=opened;
                externalPage=downloaded;
                if(hot!=null&&hot.staged())releaseStatus=UI_READY;
                if(externalPage&&resumed)web.postDelayed(loadTimeout,20000);
                web.loadDataWithBaseURL("https://nexus.invalid/",html,"text/html","UTF-8",null);
            });
        },"Nexus-LoadPage").start();
    }
    private void emit(String event,String value){
        web.post(()->{if(!isDestroyed())web.evaluateJavascript("receive("+JSONObject.quote(event)+","+JSONObject.quote(value)+")",null);});
    }
    private String buildConnInfo(){
        try{
            boolean bound=false;
            try{bound=!secret("phone").isEmpty();}catch(Exception ignored){}
            boolean hs=hotspot();
            boolean dReady=direct!=null&&direct.isReady();
            boolean dChat=direct!=null&&direct.supportsChat();
            String apiUrl=new JSONObject(prefs.getString("config","{}")).optString("url",ChatRequests.DEFAULT_BASE);
            if(apiUrl.isEmpty())apiUrl=ChatRequests.DEFAULT_BASE;
            boolean defaultApi=ChatRequests.DEFAULT_BASE.equals(apiUrl);
            String channel=!bound?"unbound":dReady?"direct":wsOpen?(wsLocal?"hotspot":"relay"):(socket!=null?"connecting":"offline");
            String apiRoute=!defaultApi?"custom":!bound?"unbound":dChat?"direct":hs&&SystemClock.elapsedRealtime()>=skipHotspot?"hotspot":"paired";
            long rtt=direct!=null?direct.rttMs():0;
            String kind=direct!=null?direct.peerKind():"";
            String peer=direct!=null?direct.peerHost():"";
            return new JSONObject()
                .put("probing",direct.probing()).put("cooldown",direct.retryIn()>0)
                .put("relayOnly",relayOnly()).put("stableRelay",stableRelay)
                .put("channel",channel).put("bound",bound).put("hotspot",hs)
                .put("wsOpen",wsOpen).put("rttMs",rtt).put("ipKind",kind).put("peer",peer)
                .put("apiRoute",apiRoute).put("apiUrl",apiUrl).toString();
        }catch(Exception e){return "{\"channel\":\"offline\",\"apiRoute\":\"public\"}";}
    }
    private void emitConn(){if(pageLoaded)emit("conn",buildConnInfo());}
    private void connectInternal(boolean auto){
        synchronized(connectLock){ connectInternalLocked(auto); }
    }
    private void connectInternalLocked(boolean auto){
        if(!Deployment.enabled()){if(!auto)emit("authError","此构建未配置中继，请使用自定义聊天服务");return;}
        if(auto){
            // Warm the authenticated socket even on a local network. It
            // carries the same read-only quota snapshot as the public relay.
            if(socket!=null||SystemClock.elapsedRealtime()<skipAutoRetry)return;
            try{if(secret("phone").isEmpty())return;}catch(Exception e){return;}
            explicitConnect=false;
        }else{
            explicitConnect=true;
            // Joining a pending automatic connection must not restart TLS or a probe.
            if(socket!=null){emitConn();return;}
        }
        try{
            String token=secret("phone");
            if(token.isEmpty()){if(!auto)emit("authError","请在连接设置中绑定远程设备或填写手机令牌");emitConn();return;}
            boolean local=SystemClock.elapsedRealtime()>=skipLocalSocket&&hotspot();
            openRelay(token,local,null);
        }catch(Exception e){if(!auto)emit("authError","请检查连接设置");}
    }
    // Called under connectLock. Only the handshake may be retried. Messages
    // and model requests never enter this path.
    private void openRelay(String token,boolean local,InetAddress failed){
        dialStarted=SystemClock.elapsedRealtime();
        wsLocal=local;
        wsOpen=false;
        String url=Deployment.RELAY.replace("https://","wss://")+"/ws"
            +"?v=3&inst="+instance;
        Request req=new Request.Builder().url(url).header("Authorization","Bearer "+token).build();
        OkHttpClient.Builder transport=client.newBuilder();
        if(local)transport.proxy(Proxy.NO_PROXY).dns(host->Collections.singletonList(InetAddress.getByName(HOTSPOT)));
        RelayDial dial=new RelayDial(lastRelayAddress,failed,Dns.SYSTEM);
        if(!local)transport.dns(dial);
        socket=transport.connectTimeout(local?2:failed==null?4:6,TimeUnit.SECONDS)
            .readTimeout(local?4:failed==null?6:12,TimeUnit.SECONDS)
            .pingInterval(local?10:18,TimeUnit.SECONDS).build().newWebSocket(req,new WebSocketListener(){
            private void deliver(WebSocket ws,String event,String message){
                web.post(()->{
                    if(ws!=socket||isDestroyed())return;
                    boolean notify=event.equals("remote")||explicitConnect||wsOpen||event.equals("authError");
                    if(event.equals("authError"))prefs.edit().remove("quotaPreview").apply();
                    if(!event.equals("remote")){
                        synchronized(connectLock){
                            if(ws!=socket)return;
                            clearDeadline();
                            socket=null;wsOpen=false;stableRelay=false;
                            if(direct!=null)direct.close();
                        }
                        finishFile("下载中断，请重试");
                        emitConn();
                    }
                    if(notify)web.evaluateJavascript("receive("+JSONObject.quote(event)+","+JSONObject.quote(message)+")",null);
                });
            }
            public void onOpen(WebSocket ws,Response response){
                synchronized(connectLock){
                    if(ws!=socket)return;
                    clearDeadline();
                    // A successful HTTP upgrade is not a usable remote
                    // session until the relay sends its device roster.
                    dialDeadline=()->{
                        synchronized(connectLock){
                            if(ws!=socket||dialDeadline==null||isDestroyed())return;
                            new Bridge().disconnect();
                            emit("offline","设备列表超时，正在重试…");
                        }
                    };
                    web.postDelayed(dialDeadline,15000);
                    stableRelay="stable-v1".equals(response.header("Nexus-Direct"));
                    wsOpen=true;
                    emitConn();
                }
            }
            public void onMessage(WebSocket ws,String message){
                synchronized(connectLock){
                    if(ws!=socket)return;
                    if(dialDeadline!=null&&message.contains("\"devices\"")){
                        try{
                            JSONObject frame=new JSONObject(message);
                            if("devices".equals(frame.optString("type"))&&frame.optJSONArray("devices")!=null){
                                clearDeadline();
                                if(!local)lastRelayAddress=dial.address();
                                if(!local)tryDirect(false);
                            }
                        }catch(JSONException ignored){}
                    }
                }
                if(message.length()<8192&&message.contains("\"direct")){
                    try{
                        JSONObject control=new JSONObject(message);
                        String type=control.optString("type");
                        if("directAnswer".equals(type)){direct.handleAnswer(ws,message);return;}
                        if("directPong".equals(type)){direct.pong(ws,control.optString("sid"),control.optInt("seq"));return;}
                        if("directLost".equals(type)){direct.lost(ws,control.optString("sid"));return;}
                    }catch(JSONException ignored){}
                }
                if(message.contains("\"fileChunk\"")&&isFileFrame(message))fileFrame(message);
                else deliver(ws,"remote",message);}
            public void onClosing(WebSocket ws,int code,String msg){ws.close(1000,null);deliver(ws,"offline","连接断开，正在重连…");}
            public void onFailure(WebSocket ws,Throwable t,Response response){
                synchronized(connectLock){
                    if(ws!=socket)return;
                    int code=response==null?0:response.code();
                    if(code==401||code==403){
                        deliver(ws,"authError","远程授权失败，请检查绑定");return;
                    }
                    if(!wsOpen&&!isDestroyed()){
                        if(local && (code==404||ReadRetry.temporary(code)||
                                code==0&&t instanceof IOException&&ReadRetry.transientError((IOException)t))){
                            skipLocalSocket=SystemClock.elapsedRealtime()+60000;
                            openRelay(token,false,null);return;
                        }
                        if(!local&&dial.canSwitch(t,code)){
                            lastRelayAddress=null;
                            openRelay(token,false,dial.address());return;
                        }
                    }
                    if(!explicitConnect)skipAutoRetry=SystemClock.elapsedRealtime()+1500;
                    deliver(ws,"offline","网络中断，正在重连…");
                }
            }
        });
        clearDeadline();
        WebSocket pending=socket;
        dialDeadline=()->{
            synchronized(connectLock){
                if(pending!=socket||wsOpen||isDestroyed())return;
                // DNS can outlive the socket timeout. Retire this generation
                // even if a platform resolver never calls back.
                pending.cancel();
                if(local||dial.canSwitch(new java.net.SocketTimeoutException(),0)){
                    if(local)skipLocalSocket=SystemClock.elapsedRealtime()+60000;
                    openRelay(token,false,local?null:dial.address());
                }else{
                    socket=null;clearDeadline();emitConn();
                    if(explicitConnect)emit("offline","连接超时，正在重试…");
                }
            }
        };
        web.postDelayed(dialDeadline,local?5000:failed==null?10000:18000);
        emitConn();
    }
    private SecretKey key() throws Exception {
        KeyStore store=KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if(store.containsAlias("nexus"))return (SecretKey)store.getKey("nexus",null);
        KeyGenerator gen=KeyGenerator.getInstance("AES","AndroidKeyStore");
        gen.init(new KeyGenParameterSpec.Builder("nexus",KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes("GCM").setEncryptionPaddings("NoPadding").build());
        return gen.generateKey();
    }
    private String secret(String field) throws Exception {
        String raw=prefs.getString(field,"");
        if(raw.isEmpty())return "";
        byte[] data=Base64.decode(raw,Base64.NO_WRAP);
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,data,0,12));
        return new String(cipher.doFinal(data,12,data.length-12),"UTF-8");
    }
    private void saveSecret(SharedPreferences.Editor editor,String name,String value) throws Exception {
        if(value.isEmpty())return;
        if("phone".equals(name)){
            quotaRead.incrementAndGet();
            editor.remove("quotaPreview");
        }
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE,key());
        ByteArrayOutputStream bytes=new ByteArrayOutputStream();
        bytes.write(cipher.getIV());
        bytes.write(cipher.doFinal(value.getBytes("UTF-8")));
        editor.putString(name,Base64.encodeToString(bytes.toByteArray(),Base64.NO_WRAP));
    }
    private volatile String transfer;
    private String source,session;
    private Uri pendingFile;
    private OutputStream output;
    private long received,total;
    private final Runnable expiry=()->finishFile("下载超时，请重试");

    private synchronized void finishFile(String error){
        if(transfer==null)return;
        web.removeCallbacks(expiry);
        transfer=null;
        try{
            if(output!=null)output.close();
            if(error==null){
                ContentValues values=new ContentValues();
                values.put(MediaStore.Downloads.IS_PENDING,0);
                if(getContentResolver().update(pendingFile,values,null,null)!=1)throw new IOException();
                pendingFile=null;
            }
        }catch(Exception e){error="保存文件失败";}
        if(pendingFile!=null){
            try{getContentResolver().delete(pendingFile,null,null);}catch(Exception ignored){}
        }
        pendingFile=null;output=null;
        String okMsg="文件已保存到下载目录";
        if(error==null&&fileViaDirect){
            long ms=Math.max(1,SystemClock.elapsedRealtime()-fileStartMs);
            okMsg=total>=102400?String.format(Locale.US,"文件已保存到下载目录（直连 %.1f MB/s）",(total/1048576.0)/(ms/1000.0)):"文件已保存到下载目录（直连）";
        }
        fileViaDirect=false;
        emit("notice",error==null?okMsg:error);
    }
    private synchronized void directFileStart(String req,String name,long size){
        if(transfer==null||!transfer.equals(req))return;
        try{
            if(size<0||size>100L*1024*1024||name.isEmpty()||name.contains("/")||name.contains("\\"))throw new IOException();
            fileViaDirect=true;fileStartMs=SystemClock.elapsedRealtime();total=size;
            ContentValues values=new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME,name);
            String mime=java.net.URLConnection.guessContentTypeFromName(name);
            values.put(MediaStore.Downloads.MIME_TYPE,mime==null?"application/octet-stream":mime);
            values.put(MediaStore.Downloads.IS_PENDING,1);
            pendingFile=getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI,values);
            output=getContentResolver().openOutputStream(pendingFile);
            web.removeCallbacks(expiry);
            if(total==0)finishFile(null);
            else web.postDelayed(expiry,45000);
        }catch(Exception e){finishFile("下载失败，请重试");}
    }
    private synchronized void directFileChunk(String req,byte[] data){
        if(transfer==null||!transfer.equals(req)||output==null)return;
        try{
            received+=data.length;
            if(received>total)throw new IOException();
            output.write(data);
            web.removeCallbacks(expiry);
            if(received==total)finishFile(null);
            else web.postDelayed(expiry,45000);
        }catch(Exception e){finishFile("下载失败，请重试");}
    }

    private synchronized void startFile(String id,String sid,String thread,String path){
        if(transfer!=null){emit("notice","已有文件正在下载");return;}
        transfer=UUID.randomUUID().toString();source=id;session=sid;received=0;
        try{
            JSONObject payload=new JSONObject().put("op","download").put("request",transfer)
                .put("threadId",thread).put("path",path);
            String frame=new JSONObject().put("id",id).put("session",sid).put("payload",payload).toString();
            if(socket==null||!(direct!=null&&direct.sendCtrl(frame)||socket.send(frame)))throw new IOException();
            web.postDelayed(expiry,45000);
            emit("notice","正在下载…");
        }catch(Exception e){finishFile("无法开始下载");}
    }

    private boolean isFileFrame(String message){
        try{return "fileChunk".equals(new JSONObject(message).getJSONObject("payload").optString("type"));}
        catch(JSONException e){return false;}
    }

    private synchronized void fileFrame(String message){
        if(transfer==null)return;
        try{
            JSONObject frame=new JSONObject(message);
            JSONObject p=frame.optJSONObject("payload");
            if(!source.equals(frame.optString("id"))||!session.equals(frame.optString("session"))||
               p==null||!transfer.equals(p.optString("request")))return;
            if(p.has("error")){finishFile(p.getString("error"));return;}
            if(p.getLong("offset")!=received)throw new IOException();
            if(output==null){
                total=p.getLong("size");
                String name=p.getString("name");
                if(total<0||total>100L*1024*1024||name.isEmpty()||name.contains("/")||name.contains("\\"))throw new IOException();
                ContentValues values=new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME,name);
                String mime=java.net.URLConnection.guessContentTypeFromName(name);
                values.put(MediaStore.Downloads.MIME_TYPE,mime==null?"application/octet-stream":mime);
                values.put(MediaStore.Downloads.IS_PENDING,1);
                pendingFile=getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI,values);
                output=getContentResolver().openOutputStream(pendingFile);
            }
            byte[] bytes=Base64.decode(p.getString("data"),Base64.NO_WRAP);
            received+=bytes.length;
            if(received>total||total!=p.getLong("size"))throw new IOException();
            output.write(bytes);
            web.removeCallbacks(expiry);
            if(received==total)finishFile(null);
            else web.postDelayed(expiry,45000);
        }catch(Exception e){finishFile("下载失败，请重试");}
    }

    private HotUpdate hot;
    private int installedBuild;
    private volatile String displayVersion="";
    private boolean externalPage,resumed,restarting,evaluating,manualCheck,firstFrameReady,offeredRelease;
    private final Runnable loadTimeout=()->{if(resumed&&!firstFrameReady)recoverPage();};
    private void recoverPage(){
        if(restarting||isDestroyed()||!externalPage)return;
        restarting=true;
        // A failed write also leaves the trial unacknowledged for the next boot.
        try{hot.rollback();}catch(IOException ignored){}
        android.widget.Toast.makeText(this,"更新未能启动，正在恢复上一版",android.widget.Toast.LENGTH_SHORT).show();
        recreate();
    }
    private static HotUpdate.Release authenticate(String raw) throws Exception {
        JSONObject packet=new JSONObject(raw);
        String payload=packet.getString("payload");
        HotUpdate.verify(payload,packet.getString("signature"));
        JSONObject r=new JSONObject(payload);
        return new HotUpdate.Release(r.getInt("build"),r.getString("version"),r.optString("nativeId"),
                r.optString("uiSha256"),r.getString("zip"),r.getString("apk"));
    }
    private volatile long nextCheck;
    private boolean checking;
    private volatile boolean staged;
    private static final String UI_READY="立即更新 · 无需安装";
    private volatile String releaseStatus=Deployment.UPDATE_KEY.isEmpty()?"源码构建 · 手动更新":"检查更新";
    private void setReleaseStatus(String text){
        releaseStatus=text;
        if(pageLoaded)emit("release",text);
    }
    private static final String UPDATES=Deployment.RELAY+"/updates/";
    private static final Uri APK=Uri.parse("content://org.nexus.mobile.capture/nexus.apk");
    private static File apk(Context context){return new File(context.getCacheDir(),"nexus.apk");}
    private final Runnable pollUpdates=new Runnable(){
        public void run(){
            if(!resumed||!firstFrameReady||restarting||isDestroyed())return;
            if(hot!=null&&hot.staged()&&!staged)offerRelease(false);
            checkRelease();
            web.postDelayed(this,hot!=null&&hot.staged()?10000:60000);
        }
    };
    private void pollNow(){
        web.removeCallbacks(pollUpdates);
        if(!Deployment.UPDATE_KEY.isEmpty()&&resumed&&firstFrameReady)web.post(pollUpdates);
    }
    @Override protected void onResume(){
        super.onResume();
        resumed=true;
        if(externalPage&&!firstFrameReady)web.postDelayed(loadTimeout,20000);
        pollNow();
        if(firstFrameReady){connectInternal(true);emitConn();}
    }
    @Override public void onConfigurationChanged(android.content.res.Configuration config){
        super.onConfigurationChanged(config);
        if(pageLoaded)web.evaluateJavascript("applyAppearance()",null);
    }
    @Override protected void onPause(){
        resumed=false;manualCheck=false;
        web.removeCallbacks(loadTimeout);
        web.removeCallbacks(pollUpdates);
        super.onPause();
    }
    private byte[] fetchUpdate(String name,int limit) throws IOException {
        try(Response r=reads.newCall(new Request.Builder().url(UPDATES+name).build()).execute()){
            if(!r.isSuccessful())throw new IOException("HTTP "+r.code());
            return HotUpdate.read(r.body().byteStream(),limit);
        }
    }
    private void checkRelease(){
        if(Deployment.UPDATE_KEY.isEmpty())return;
        if(checking||staged||evaluating||restarting||!firstFrameReady||System.currentTimeMillis()<nextCheck)return;
        checking=true;
        if(hot==null||!hot.staged())setReleaseStatus("正在检查更新…");
        nextCheck=System.currentTimeMillis()+1800000;
        new Thread(()->{
            try{
                String packet=new String(fetchUpdate("latest.json",HotUpdate.PACKET_LIMIT),"UTF-8");
                HotUpdate.Release release=authenticate(packet);
                int build=release.build;
                if(hot==null?build<=installedBuild:!hot.accepts(build)){
                    setReleaseStatus(hot!=null&&hot.staged()?UI_READY:
                            hot!=null&&hot.failed(build)?"已回退，等待新版":"已是最新版本");return;
                }
                if(hot!=null&&hot.compatible(release)){
                    setReleaseStatus("正在下载界面更新…");
                    byte[] zip=fetchUpdate("nexus-"+build+".zip",HotUpdate.ZIP_LIMIT);
                    if(isDestroyed())return;
                    hot.stage(packet,zip);
                    setReleaseStatus(UI_READY);
                    return;
                }
                setReleaseStatus("正在下载安装包…");
                File tmp=new File(getCacheDir(),"pending.apk");
                java.security.MessageDigest hash=java.security.MessageDigest.getInstance("SHA-256");
                try(Response r=reads.newCall(new Request.Builder().url(UPDATES+"nexus-"+build+".apk").build()).execute();
                    FileOutputStream out=new FileOutputStream(tmp)){
                    if(!r.isSuccessful())throw new IOException("HTTP "+r.code());
                    byte[] buffer=new byte[65536];
                    InputStream in=r.body().byteStream();
                    int n,total=0;
                    while((n=in.read(buffer))!=-1){
                        if((total+=n)>100*1024*1024)throw new IOException();
                        hash.update(buffer,0,n);out.write(buffer,0,n);
                    }
                }
                String digest=String.format("%064x",new java.math.BigInteger(1,hash.digest()));
                if(!digest.equals(release.apkHash))throw new IOException();
                android.content.pm.PackageInfo info=getPackageManager().getPackageArchiveInfo(tmp.getPath(),0);
                if(info==null||!getPackageName().equals(info.packageName)||info.getLongVersionCode()!=build||!tmp.renameTo(apk(this)))throw new IOException();
                staged=true;setReleaseStatus("新版本已下载，点此安装");
            }catch(Exception ex){
                nextCheck=System.currentTimeMillis()+60000;
                String reason=ex.getMessage()!=null&&ex.getMessage().matches("HTTP [0-9]{3}")?ex.getMessage():
                    ex instanceof java.security.GeneralSecurityException?"签名验证失败":
                    ex instanceof JSONException?"版本信息格式错误":ReadRetry.reason(ex);
                setReleaseStatus(hot!=null&&hot.staged()?UI_READY:
                        reason.equals("HTTP 530")?"入口暂不可用 (530)，稍后重试":reason+"，点此重试");
            }finally{
                runOnUiThread(()->{
                    checking=false;
                    boolean manual=manualCheck;
                    manualCheck=false;
                    if(isDestroyed())return;
                    if(staged||hot!=null&&hot.staged()){
                        offerRelease(manual);
                        web.removeCallbacks(pollUpdates);
                        if(resumed&&!staged)web.postDelayed(pollUpdates,10000);
                    }
                });
            }
        },"Nexus-Update").start();
    }
    private void offerRelease(boolean manual){
        if(checking||evaluating||restarting||!firstFrameReady||!resumed||isDestroyed()||!hasWindowFocus())return;
        if(staged&&!manual&&offeredRelease)return;
        if(!staged&&(hot==null||!hot.staged()))return;
        evaluating=true;
        web.evaluateJavascript(manual?"canApplyUpdate(true)":"canAutoInstall()",safe->{
            evaluating=false;
            if(!resumed||isDestroyed()||!hasWindowFocus())return;
            if(!"true".equals(safe)||transfer!=null||chatRequests.running()){
                if(manual)emit("notice","更新已保留，请先处理任务、草稿或未保存的设置");
                else checkRelease(); // An older deferred UI must not hide a newer release.
                return;
            }
            if(staged){offeredRelease=true;installRelease();return;}
            try{
                hot.activate();
                restarting=true;
                recreate();
            }catch(IOException error){emit("notice","更新未生效，请检查可用空间后重试");}
        });
    }
    private void installRelease(){
        try{
            if(!getPackageManager().canRequestPackageInstalls()){
                startActivityForResult(new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:"+getPackageName())),5);
                return;
            }
            startActivity(new Intent(Intent.ACTION_VIEW).setDataAndType(APK,"application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
        }catch(Exception e){emit("notice","请在系统设置允许 Nexus 安装更新");}
    }
    private class Bridge {
        @JavascriptInterface public String uiSettings(){return prefs.getString("appearance","{}");}
        @JavascriptInterface public void setUiSettings(String json){
            if(json!=null&&json.length()<=32768&&!prefs.edit().putString("appearance",json).commit())
                emit("notice","外观设置未保存，请检查可用空间");
        }
        @JavascriptInterface public boolean nightMode(){
            return (getResources().getConfiguration().uiMode&android.content.res.Configuration.UI_MODE_NIGHT_MASK)
                    ==android.content.res.Configuration.UI_MODE_NIGHT_YES;
        }
        @JavascriptInterface public void styleSystemBars(boolean dark){
            runOnUiThread(()->{
                if(isDestroyed())return;
                int color=dark?0xff15171a:0xfffcfcfd;
                web.setBackgroundColor(color);
                getWindow().getDecorView().setBackgroundColor(color);
                getWindow().setStatusBarColor(color);
                getWindow().setNavigationBarColor(color);
                getWindow().getDecorView().setSystemUiVisibility(dark?0:
                    android.view.View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|android.view.View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
            });
        }
        @JavascriptInterface public boolean copyText(String text){
            try{
                getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("Nexus",text));
                return true;
            }catch(Exception e){return false;}
        }
        @JavascriptInterface public String relayBase(){return Deployment.RELAY;}
        @JavascriptInterface public String connInfo(){return buildConnInfo();}
        @JavascriptInterface public void checkDirect(){tryDirect(false);}
        @JavascriptInterface public void relayOnly(boolean enabled){
            synchronized(connectLock){
                if(enabled&&(direct.inUse()||transfer!=null)){
                    emit("notice","请等当前传输完成后再切换");return;
                }
                prefs.edit().putBoolean("relayOnly",enabled).apply();
                if(enabled)direct.fallback();
                else tryDirect(true);
                emitConn();
            }
        }
        @JavascriptInterface public void refreshConn(){
            if(wsOpen){tryDirect(true);emitConn();return;}
            skipAutoRetry=0;connectInternal(false);emitConn();
        }
        @JavascriptInterface public String releaseStatus(){return releaseStatus;}
        @JavascriptInterface public void updateApp(){
            if(Deployment.UPDATE_KEY.isEmpty()){emit("notice","本构建未启用在线更新");return;}
            runOnUiThread(()->{
                if(checking){manualCheck=true;return;}
                if(staged||hot!=null&&hot.staged()){offerRelease(true);return;}
                manualCheck=true;
                nextCheck=0;
                checkRelease();
            });
        }
        @JavascriptInterface public String version(){return displayVersion;}
        @JavascriptInterface public void download(String id,String sid,String thread,String path){
            startFile(id,sid,thread,path);
        }
        @JavascriptInterface public void openWeb(String url){
            Uri uri=Uri.parse(url);
            if(!"https".equals(uri.getScheme())&&!"http".equals(uri.getScheme()))return;
            runOnUiThread(()->{
                try{startActivity(new Intent(Intent.ACTION_VIEW,uri).addCategory(Intent.CATEGORY_BROWSABLE));}
                catch(ActivityNotFoundException e){emit("notice","未找到浏览器");}
            });
        }
        @JavascriptInterface public boolean hasApi(){return prefs.contains("api");}
        @JavascriptInterface public String quotaPreview(){
            if(!prefs.contains("phone"))return "";
            String raw=prefs.getString("quotaPreview","");
            if(raw.isEmpty())return "";
            try{
                long age=System.currentTimeMillis()-new JSONObject(raw).getLong("at");
                if(age>=0&&age<180000)return raw;
            }catch(JSONException ignored){}
            prefs.edit().remove("quotaPreview").apply();
            return "";
        }
        @JavascriptInterface public void setQuotaPreview(long at,double five,double week){
            // Store only the two aggregate percentages and snapshot time.
            // Rebinding or losing authorization invalidates this preview.
            long age=System.currentTimeMillis()-at;
            if(!prefs.contains("phone")||at<=0||age<0||age>=180000||
                    !(five>=0&&five<=100&&week>=0&&week<=100)){
                if(prefs.contains("quotaPreview"))prefs.edit().remove("quotaPreview").commit();
                return;
            }
            try{
                String raw=new JSONObject().put("at",at).put("five",five).put("week",week).toString();
                if(!raw.equals(prefs.getString("quotaPreview","")))prefs.edit().putString("quotaPreview",raw).commit();
            }catch(JSONException ignored){}
        }
        @JavascriptInterface public void quota(){
            long generation=quotaRead.incrementAndGet();
            new Thread(()->{
                try{
                    String token=secret("phone");
                    if(token.isEmpty()){if(generation==quotaRead.get())emit("quota","unbound");return;}
                    Request req=new Request.Builder().url(Deployment.RELAY+"/quota")
                        .header("Authorization","Bearer "+token).build();
                    try(Response response=client.newBuilder().callTimeout(10,TimeUnit.SECONDS).build().newCall(req).execute()){
                        if(generation!=quotaRead.get()||!token.equals(secret("phone")))return;
                        if(response.code()==401){prefs.edit().remove("quotaPreview").apply();emit("quota","unbound");return;}
                        if(!response.isSuccessful())throw new IOException();
                        String snapshot=new JSONObject(response.body().string()).toString();
                        if(generation==quotaRead.get())emit("quota",snapshot);
                    }
                }catch(Exception e){if(generation==quotaRead.get())emit("quota","");}
            }).start();
        }
        private ChatRequests.Route chatRoute(String base,String token) throws Exception {
            if(!ChatRequests.DEFAULT_BASE.equals(base))return new ChatRequests.Route(base,token,"",false);
            String phone=secret("phone");
            if(phone.isEmpty())return null;
            return new ChatRequests.Route(base,token,phone,SystemClock.elapsedRealtime()>=skipHotspot&&hotspot());
        }
        private void modelsViaHttp(ChatRequests.Route route){
            Request req=route.request("/models").build();
            catalog=route.call(reads,req);
            catalog.enqueue(new Callback(){
                public void onFailure(Call c,IOException err){
                    if(c==catalog)emit(ReadRetry.transientError(err)?"modelRetry":"modelError","获取模型失败 · "+ReadRetry.reason(err));
                }
                public void onResponse(Call c,Response r) throws IOException {
                    try(Response response=r){
                        if(!r.isSuccessful()){
                            if(r.code()==401&&!route.phone.isEmpty()&&"required".equals(r.header("Nexus-Pairing"))){
                                if(c==catalog)emit("modelError",ChatRequests.PAIR_HINT);
                                return;
                            }
                            boolean retry=ReadRetry.temporary(r.code())&&r.header("Retry-After")==null;
                            if(c==catalog)emit(retry?"modelRetry":"modelError",r.code()==530?
                                "入口暂不可用 (530)":"获取模型失败 HTTP "+r.code());
                            return;
                        }
                        String body=response.body().string();
                        if(c==catalog)emit("models",body);
                    }catch(IOException e){onFailure(c,e);}
                }
            });
        }
        @JavascriptInterface public void models(){
            if(catalog!=null){catalog.cancel();catalog=null;}
            if(catalogDirectHttp>0&&direct!=null){direct.cancelHttp(catalogDirectHttp);catalogDirectHttp=-1;}
            try{
                String token=secret("api");
                if(token.isEmpty()){emit("modelError","请先在连接设置保存 API Key");return;}
                String base=new JSONObject(config()).getString("url");
                ChatRequests.Route route=chatRoute(base,token);
                if(route==null){emit("modelError",ChatRequests.PAIR_HINT);return;}
                if(ChatRequests.DEFAULT_BASE.equals(base)&&direct!=null&&direct.supportsChat()){
                    Map<String,String> hdr=Collections.singletonMap("Authorization","Bearer "+token);
                    final StringBuilder acc=new StringBuilder();
                    final int[] holder={-1};
                    holder[0]=direct.startHttp("GET","/v1/models",hdr,"",new ChatRequests.Receiver(){
                        private int code;
                        private String retryAfter="";
                        public void onResponse(int status,String ra){code=status;retryAfter=ra;}
                        public void onData(String chunk){acc.append(chunk);}
                        public void onEnd(){
                            if(catalogDirectHttp!=holder[0])return;
                            catalogDirectHttp=-1;
                            if(code<200||code>=300){
                                boolean retry=ReadRetry.temporary(code)&&retryAfter.isEmpty();
                                emit(retry?"modelRetry":"modelError","获取模型失败 HTTP "+code);
                                return;
                            }
                            emit("models",acc.toString());
                        }
                        public void onError(String msg,boolean conn){
                            if(catalogDirectHttp!=holder[0])return;
                            catalogDirectHttp=-1;
                            modelsViaHttp(route);
                        }
                    });
                    if(holder[0]>0){catalogDirectHttp=holder[0];return;}
                }
                modelsViaHttp(route);
            }catch(Exception e){emit("modelError","请检查 API 地址与密钥");}
        }
        @JavascriptInterface public String config(){return prefs.getString("config","{}");}
        @JavascriptInterface public String chatIndex(){
            FutureTask<String> first=initialChats;
            try{return first!=null?first.get():library.index();}catch(Exception e){return null;}
            finally{initialChats=null;}
        }
        @JavascriptInterface public String readChat(String id,boolean photo){
            try{return library.open(id,photo);}catch(Exception e){return null;}
        }
        @JavascriptInterface public boolean checkpointChat(String id,String run,String text){
            try{return library.checkpoint(id,run,text);}catch(Exception e){return false;}
        }
        @JavascriptInterface public String readPartial(String id){
            try{return library.partial(id);}catch(Exception e){return null;}
        }
        @JavascriptInterface public boolean saveChat(String meta,String body,String photo){
            try{library.save(meta,"-".equals(body)?null:body,"-".equals(photo)?null:photo);return true;}catch(Exception e){return false;}
        }
        @JavascriptInterface public String searchChats(String query){
            try{return library.find(query);}catch(Exception e){return null;}
        }
        @JavascriptInterface public boolean deleteChat(String id){
            try{return library.delete(id);}catch(Exception e){return false;}
        }
        @JavascriptInterface public boolean save(String config,String api,String phone){
            try{
                JSONObject next=new JSONObject(config);
                HttpUrl url=HttpUrl.parse(next.getString("url"));
                if(!Deployment.enabled()&&!phone.isEmpty())return false;
                if(url==null||!url.isHttps()||url.query()!=null||url.fragment()!=null||!url.username().isEmpty()||!url.password().isEmpty())return false;
                SharedPreferences.Editor ed=prefs.edit().putString("config",config);
                boolean credentialsChanged=!api.isEmpty()||!next.getString("url").equals(new JSONObject(config()).optString("url"));
                if(credentialsChanged){
                    ed.remove("api");
                    if(catalog!=null)catalog.cancel();
                    catalog=null;
                }
                saveSecret(ed,"api",api);
                saveSecret(ed,"phone",phone);
                if(credentialsChanged||!phone.isEmpty()){
                    if(!ed.commit())return false;
                }else ed.apply();
                if(!phone.isEmpty()){disconnect();skipAutoRetry=0;connectInternal(true);}
                emitConn();
                return true;
            }catch(Exception e){return false;}
        }
        @JavascriptInterface public String startChat(String id,String body){
            try{
                String token=secret("api");
                if(token.isEmpty())return "请先在设置里填写 API Key";
                JSONObject config=new JSONObject(config());
                String base=config.getString("url");
                String sub=config.optBoolean("legacy")?"/chat/completions":"/responses";
                ChatRequests.Route route=chatRoute(base,token);
                if(route==null)return ChatRequests.PAIR_HINT;
                boolean useDirect=ChatRequests.DEFAULT_BASE.equals(base)&&direct!=null&&direct.supportsChat();
                return chatRequests.start(id,route,sub,body,useDirect?direct:null)?"":"请稍后再试，已有 4 条对话在回复";
            }catch(Exception e){return "请检查 API 设置";}
        }
        @JavascriptInterface public void stopChat(String id){if(id!=null)chatRequests.stop(id);}
        @JavascriptInterface public void releaseChat(String id){stopChat(id);}
        @JavascriptInterface public void pickImages(boolean fromCamera,int count){runOnUiThread(()->{
            if(fromCamera){capture(3);return;}
            pickLimit=Math.min(4,Math.max(1,count));
            if(android.os.Build.VERSION.SDK_INT>=33){
                Intent picker=new Intent(MediaStore.ACTION_PICK_IMAGES).setType("image/*");
                if(pickLimit>1)picker.putExtra(MediaStore.EXTRA_PICK_IMAGES_MAX,pickLimit);
                try{startActivityForResult(picker,1);return;}
                catch(ActivityNotFoundException|SecurityException ignored){}
            }
            Intent i=new Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE)
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,pickLimit>1);
            try{startActivityForResult(i,1);}
            catch(ActivityNotFoundException|SecurityException e){emit("photoCancelled","没有可用的照片选择器");}
        });}
        @JavascriptInterface public void scanPair(){capture(4);}
        @JavascriptInterface public void pair(String code){
            if(!Deployment.enabled()){emit("pairError","构建时未配置中继地址");return;}
            if(!code.matches("[0-9]{12}")){emit("pairError","配对码格式错误");return;}
            new Thread(()->{
                Request req=new Request.Builder().url(Deployment.RELAY+"/pair")
                    .post(RequestBody.create(MediaType.parse("text/plain"),code)).build();
                try(Response res=client.newBuilder().callTimeout(15,TimeUnit.SECONDS).build().newCall(req).execute()){
                    if(res.code()==403){emit("pairError","配对码无效或已过期");return;}
                    if(!res.isSuccessful())throw new IOException();
                    String token=res.body().string();
                    if(!token.matches("[A-Z2-7]{52}"))throw new IOException();
                    SharedPreferences.Editor ed=prefs.edit();
                    saveSecret(ed,"phone",token);
                    if(!ed.commit())throw new IOException();
                    disconnect();
                    skipAutoRetry=0;
                    connectInternal(true);
                    emit("paired","");
                }catch(Exception ex){emit("pairError","绑定失败，请检查网络并重新生成配对码");}
            }).start();
        }
        private void capture(int request){runOnUiThread(()->{
            // Some system camera apps still advertise the intent on devices
            // without a camera and crash on launch. Enumeration needs no
            // capture permission. The system camera owns the actual capture.
            try{
                android.hardware.camera2.CameraManager cameras=getSystemService(android.hardware.camera2.CameraManager.class);
                if(cameras==null||cameras.getCameraIdList().length==0){
                    emit(request==3?"photoCancelled":"notice",request==3?"没有可用的摄像头，请从相册选图":"没有可用的摄像头，请手动输入配对码");
                    return;
                }
            }catch(android.hardware.camera2.CameraAccessException|SecurityException ignored){}
            Intent i=new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT,Capture.URI);
            i.setClipData(ClipData.newRawUri("photo",Capture.URI));
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            Capture.file(MainActivity.this).delete();
            try{startActivityForResult(i,request);}
            catch(ActivityNotFoundException|SecurityException e){emit(request==3?"photoCancelled":"notice","无法打开系统相机");}
        });}
        @JavascriptInterface public void listen(){runOnUiThread(()->{
            if(checkSelfPermission("android.permission.RECORD_AUDIO")!=0)requestPermissions(new String[]{"android.permission.RECORD_AUDIO"},2);
            else listenNow();
        });}
        @JavascriptInterface public void silence(){runOnUiThread(()->stopAudio());}
        @JavascriptInterface public void speak(String text){runOnUiThread(()->{
            if(tts==null)tts=new TextToSpeech(MainActivity.this,status->runOnUiThread(()->{
                if(tts==null)return;
                ready=status==TextToSpeech.SUCCESS && tts.setLanguage(Locale.SIMPLIFIED_CHINESE)>=0;
                tts.setOnUtteranceProgressListener(new UtteranceProgressListener(){
                    public void onStart(String id){}
                    public void onError(String id){emit("speechError","语音播放失败");}
                    public void onDone(String id){if(id.equals("last"))emit("spoken","");}
                });
                read(text);
            }));
            else read(text);
        });}
        @JavascriptInterface public void disconnect(){
            synchronized(connectLock){
                clearDeadline();
                WebSocket ws=socket;socket=null;wsOpen=false;stableRelay=false;
                if(direct!=null)direct.close();
                if(ws!=null)ws.cancel();
                finishFile("下载中断");
            }
            emitConn();
        }
        @JavascriptInterface public void connect(){connectInternal(false);}
        @JavascriptInterface public void retryRelay(){
            synchronized(connectLock){
                // A tap may replace a stalled handshake, never an active session.
                if(socket!=null&&dialDeadline!=null&&SystemClock.elapsedRealtime()-dialStarted>=4000)
                    disconnect();
                connectInternalLocked(false);
            }
        }
        @JavascriptInterface public void remote(String message){
            if(direct!=null&&direct.sendCtrl(message))return;
            WebSocket ws=socket;
            if(ws==null||!ws.send(message))emit("offline","连接已断开，请重新连接");
        }
    }
    public static class Capture extends ContentProvider {
        static final Uri URI=Uri.parse("content://org.nexus.mobile.capture/photo.jpg");
        static File file(Context c){return new File(c.getCacheDir(),"photo.jpg");}
        public boolean onCreate(){return true;}
        public String getType(Uri u){return APK.equals(u)?"application/vnd.android.package-archive":"image/jpeg";}
        public ParcelFileDescriptor openFile(Uri u,String mode) throws FileNotFoundException {
            if(APK.equals(u)&&"r".equals(mode))return ParcelFileDescriptor.open(apk(getContext()),ParcelFileDescriptor.MODE_READ_ONLY);
            if(!URI.equals(u))throw new FileNotFoundException();
            return ParcelFileDescriptor.open(file(getContext()),ParcelFileDescriptor.parseMode(mode));
        }
        public Cursor query(Uri u,String[] p,String s,String[] a,String o){
            MatrixCursor rows=new MatrixCursor(new String[]{"_display_name","_size"});
            File f=APK.equals(u)?apk(getContext()):file(getContext());
            rows.addRow(new Object[]{f.getName(),f.length()});
            return rows;
        }
        public int update(Uri u,ContentValues v,String s,String[] a){return 0;}
        public int delete(Uri u,String s,String[] a){return 0;}
        public Uri insert(Uri u,ContentValues v){return null;}
    }
    @Override protected void onActivityResult(int request,int result,Intent data){
        super.onActivityResult(request,result,data);
        if(request==5){if(staged&&getPackageManager().canRequestPackageInstalls())installRelease();return;}
        if(request==3||request==4){
            revokeUriPermission(Capture.URI,Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            if(result!=RESULT_OK){
                Capture.file(this).delete();
                if(request==3)emit("photoCancelled","");
                return;
            }
        }else if(request!=1)return;
        else if(result!=RESULT_OK||data==null){emit("photoCancelled","");return;}
        ArrayList<Uri> images=new ArrayList<>();
        if(request==1){
            ClipData clip=data.getClipData();
            if(clip!=null&&clip.getItemCount()>pickLimit){
                emit("photoCancelled","本次还可以添加 "+pickLimit+" 张图片，请重新选择");return;
            }
            if(clip!=null){
                for(int i=0;i<clip.getItemCount();i++)images.add(clip.getItemAt(i).getUri());
            }else if(data.getData()!=null)images.add(data.getData());
            if(images.isEmpty()){emit("photoCancelled","");return;}
        }
        new Thread(()->{
            try{
                JSONArray batch=new JSONArray();
                if(request==1){
                    for(Uri uri:images){
                        if(uri==null||!ContentResolver.SCHEME_CONTENT.equals(uri.getScheme()))throw new IOException();
                        batch.put(decodePhoto(ImageDecoder.createSource(getContentResolver(),uri),false));
                    }
                }else{
                    String value=decodePhoto(ImageDecoder.createSource(Capture.file(this)),request==4);
                    if(request==4){emit("pairCode",value);return;}
                    batch.put(value);
                }
                emit("photoBatch",batch.toString());
            }catch(Exception e){emit(request==4?"notice":"photoCancelled",request==4?"未识别到 Nexus 二维码，请重拍或输入配对码":"照片读取失败，原有选择已保留");}
            finally{if(request==3||request==4)Capture.file(this).delete();}
        }).start();
    }
    private String decodePhoto(ImageDecoder.Source source,boolean scan) throws Exception {
        Bitmap bitmap=ImageDecoder.decodeBitmap(source,(d,info,s)->{
            int w=info.getSize().getWidth(),h=info.getSize().getHeight();
            float scale=Math.min(1f,1600f/Math.max(w,h));
            d.setTargetSize(Math.max(1,Math.round(w*scale)),Math.max(1,Math.round(h*scale)));
            d.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
        });
        try{
            int w=bitmap.getWidth(),h=bitmap.getHeight();
            if(scan){
                int[] pixels=new int[w*h];
                bitmap.getPixels(pixels,0,w,0,0,w,h);
                BinaryBitmap qr=new BinaryBitmap(new HybridBinarizer(new RGBLuminanceSource(w,h,pixels)));
                String text=new QRCodeReader().decode(qr).getText();
                if(!text.matches("nexus-pair:[0-9]{12}"))throw new IOException();
                return text.substring(11);
            }
            if(bitmap.hasAlpha()){
                Bitmap opaque=Bitmap.createBitmap(w,h,Bitmap.Config.ARGB_8888);
                Canvas canvas=new Canvas(opaque);
                canvas.drawColor(Color.WHITE);canvas.drawBitmap(bitmap,0,0,null);
                bitmap.recycle();bitmap=opaque;
            }
            ByteArrayOutputStream bytes=new ByteArrayOutputStream();
            if(!bitmap.compress(Bitmap.CompressFormat.JPEG,86,bytes))throw new IOException();
            return "data:image/jpeg;base64,"+Base64.encodeToString(bytes.toByteArray(),Base64.NO_WRAP);
        }finally{bitmap.recycle();}
    }
    @Override public void onRequestPermissionsResult(int id,String[] permissions,int[] grants){
        super.onRequestPermissionsResult(id,permissions,grants);
        if(id==2&&grants.length>0&&grants[0]==0)listenNow();else emit("speechError","需要麦克风权限");
    }
    private void listenNow(){
        if(!SpeechRecognizer.isRecognitionAvailable(this)){emit("speechError","系统语音识别不可用");return;}
        stopAudio();
        recognizer=SpeechRecognizer.createSpeechRecognizer(this);
        recognizer.setRecognitionListener(new RecognitionListener(){
            public void onReadyForSpeech(Bundle b){emit("listening","");}
            public void onBeginningOfSpeech(){}
            public void onRmsChanged(float v){}
            public void onBufferReceived(byte[] buf){}
            public void onEndOfSpeech(){}
            public void onPartialResults(Bundle b){}
            public void onEvent(int event,Bundle b){}
            public void onError(int code){emit("speechError","识别未完成 ("+code+")，请重试");}
            public void onResults(Bundle b){
                ArrayList<String> words=b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
                if(words==null||words.isEmpty())emit("speechError","没听清，请重试");
                else emit("transcript",words.get(0));
            }
        });
        Intent i=new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        i.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        i.putExtra(RecognizerIntent.EXTRA_LANGUAGE,"zh-CN");
        recognizer.startListening(i);
    }
    private void read(String text){
        if(!ready){emit("speechError","请检查系统中文朗读服务");return;}
        for(int i=0;i<text.length();i+=1800){
            int end=Math.min(i+1800,text.length());
            if(tts.speak(text.substring(i,end),TextToSpeech.QUEUE_ADD,null,end==text.length()?"last":"part")==TextToSpeech.ERROR){
                emit("speechError","朗读失败");return;
            }
        }
    }
    private void stopAudio(){
        if(recognizer!=null){recognizer.destroy();recognizer=null;}
        if(tts!=null){tts.stop();tts.shutdown();tts=null;ready=false;}
    }
    @Override protected void onStop(){stopAudio();emit("paused","");super.onStop();}
    @Override public void onBackPressed(){web.evaluateJavascript("back()",r->{if(!"true".equals(r))moveTaskToBack(true);});}
    @Override protected void onDestroy(){
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(networkChanges);
        web.removeCallbacks(changeRoute);
        if(catalog!=null)catalog.cancel();
        if(catalogDirectHttp>0&&direct!=null)direct.cancelHttp(catalogDirectHttp);
        chatRequests.shutdown();new Bridge().disconnect();if(direct!=null)direct.shutdown();stopAudio();web.destroy();
        // An activity closed during a large migration must not block Android's
        // main thread waiting for SQLite, or reopen the database after close.
        FutureTask<String> first=initialChats;
        ChatLibrary store=library;
        new Thread(()->{
            if(first!=null)try{first.get();}catch(Exception ignored){}
            store.close();
        },"Nexus-ChatClose").start();
        super.onDestroy();
    }
}
