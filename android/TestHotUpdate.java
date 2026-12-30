package org.nexus.mobile;

import java.io.*;
import java.nio.file.Files;
import java.util.*;
import java.util.zip.*;

public class TestHotUpdate {
    private static final Map<String,HotUpdate.Release> signed=new HashMap<>();
    private static File dir;
    private static String shell;
    static HotUpdate start(int base){
        return new HotUpdate(dir,base,shell,packet->{
            if(!signed.containsKey(packet))throw new java.security.SignatureException();
            return signed.get(packet);
        });
    }
    static byte[] bundle(int id,String nativeId,byte[] page) throws Exception {
        ByteArrayOutputStream buf=new ByteArrayOutputStream();
        try(ZipOutputStream zip=new ZipOutputStream(buf)){
            zip.putNextEntry(new ZipEntry("nexus.py"));zip.write(7);
            zip.putNextEntry(new ZipEntry("ui/index.html"));zip.write(page);
        }
        byte[] bytes=buf.toByteArray();
        signed.put("v"+id,new HotUpdate.Release(id,"v"+id,nativeId,HotUpdate.digest(page),HotUpdate.digest(bytes),""));
        return bytes;
    }
    static void check(boolean ok){if(!ok)throw new AssertionError();}
    interface Action{void run() throws Exception;}
    static void reject(Action action) throws Exception {
        try{action.run();throw new AssertionError("Accepted invalid update");}
        catch(IOException|java.security.SignatureException expected){}
    }
    public static void main(String[] args) throws Exception {
        dir=Files.createTempDirectory("nexus-ui").toFile();
        try{
            shell=HotUpdate.digest("native".getBytes("UTF-8"));
            HotUpdate first=start(34);
            check(first.open()==null&&!first.accepts(33)&&!first.accepts(34));
            byte[] page="界面".getBytes("UTF-8");
            byte[] a=bundle(35,shell,page);
            reject(()->first.stage("tampered",a));
            reject(()->first.stage("v35",Arrays.copyOf(a,a.length-1)));
            reject(()->first.stage("v36",bundle(36,"different",page)));
            reject(()->first.stage("v37",bundle(37,shell,new byte[HotUpdate.HTML_LIMIT+1])));
            first.stage("v35",a);
            HotUpdate cold=start(34);
            check(cold.open()==null&&cold.staged());
            cold.activate();
            HotUpdate active=start(34);
            check(active.open().html.equals("界面"));
            active.ready();
            check(!active.accepts(35));
            active.stage("v36",bundle(36,shell,page));active.activate();
            HotUpdate crash=start(34);
            check(crash.open().release.build==36);
            HotUpdate rollback=start(34);
            check(rollback.open().release.build==35&&rollback.failed(36)&&!rollback.accepts(36));
            rollback.ready();
            rollback.stage("v37",bundle(37,shell,page));rollback.activate();
            HotUpdate ok=start(34);
            check(ok.open().release.build==37);ok.ready();
            try(FileOutputStream out=new FileOutputStream(new File(dir,"37.page"),true)){out.write(1);}
            HotUpdate damaged=start(34);
            check(damaged.open().release.build==35&&damaged.failed(37));
            damaged.ready();
            signed.remove("v35");
            check(start(34).open()==null);
            HotUpdate fresh=start(34);
            fresh.open();fresh.stage("v38",bundle(38,shell,page));fresh.activate();
            check(start(39).open()==null&&dir.list().length==1);
            System.out.println("PASS UI integrity, size, shell compatibility, offline staging, crash and tamper rollback, APK upgrade");
        }finally{for(File f:dir.listFiles())f.delete();dir.delete();}
    }
}
