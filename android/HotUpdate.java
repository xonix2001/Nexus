package org.nexus.mobile;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.*;
import java.security.spec.X509EncodedKeySpec;
import java.util.Base64;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** Only a signed, self-contained page for this exact Android shell can reach Phone. */
final class HotUpdate {
    static final int PACKET_LIMIT=16*1024, ZIP_LIMIT=4*1024*1024, HTML_LIMIT=2*1024*1024;
    static final String PUBLIC_KEY=Deployment.UPDATE_KEY;
    static void verify(String payload,String signature) throws GeneralSecurityException {
        Signature check=Signature.getInstance("SHA256withECDSA");
        check.initVerify(KeyFactory.getInstance("EC").generatePublic(
                new X509EncodedKeySpec(Base64.getDecoder().decode(PUBLIC_KEY))));
        check.update(payload.getBytes(StandardCharsets.UTF_8));
        if(!check.verify(Base64.getDecoder().decode(signature)))throw new SignatureException();
    }

    static final class Release {
        final int build;
        final String version,nativeId,htmlHash,zipHash,apkHash;
        Release(int build,String version,String nativeId,String htmlHash,String zipHash,String apkHash){
            this.build=build;this.version=version;this.nativeId=nativeId;
            this.htmlHash=htmlHash;this.zipHash=zipHash;this.apkHash=apkHash;
        }
    }
    interface Verifier { Release authenticate(String packet) throws Exception; }
    static final class Page {
        final Release release;
        final String html;
        Page(Release release,byte[] data){
            this.release=release;
            html=new String(data,StandardCharsets.UTF_8);
        }
    }
    static byte[] read(InputStream in,int limit) throws IOException {
        ByteArrayOutputStream bytes=new ByteArrayOutputStream();
        byte[] buf=new byte[16384];
        int n;
        while((n=in.read(buf))!=-1){
            if(n>limit-bytes.size())throw new IOException("Size limit");
            bytes.write(buf,0,n);
        }
        return bytes.toByteArray();
    }
    static String digest(byte[] data) throws GeneralSecurityException {
        return String.format("%064x",new java.math.BigInteger(1,MessageDigest.getInstance("SHA-256").digest(data)));
    }
    private static void require(boolean ok) throws IOException {
        if(!ok)throw new IOException("Invalid UI update");
    }
    private static byte[] extract(Release r,byte[] zip) throws Exception {
        require(zip.length<=ZIP_LIMIT&&digest(zip).equals(r.zipHash));
        byte[] html=null;
        int remaining=ZIP_LIMIT;
        try(ZipInputStream in=new ZipInputStream(new ByteArrayInputStream(zip))){
            ZipEntry entry;
            while((entry=in.getNextEntry())!=null){
                if("ui/index.html".equals(entry.getName())){
                    require(html==null);
                    html=read(in,HTML_LIMIT);
                }else{
                    // Never unpack desktop agent files into the filesystem.
                    remaining-=read(in,remaining).length;
                }
            }
        }
        require(html!=null&&html.length>0&&digest(html).equals(r.htmlHash));
        return html;
    }

    private final File dir,index;
    private final int base;
    private final String nativeId;
    private final Verifier verifier;
    private int current,previous,trial,blocked;
    private volatile int pending;
    boolean recovered;
    HotUpdate(File dir,int base,String nativeId,Verifier verifier){
        this.dir=dir;this.base=base;this.nativeId=nativeId;this.verifier=verifier;
        index=new File(dir,"state");
    }
    private File file(int build){return new File(dir,build+".page");}
    private interface Writer {void write(DataOutputStream out) throws IOException;}
    private void atomic(File target,Writer writer) throws IOException {
        File tmp=new File(dir,"next");
        try{
            try(FileOutputStream raw=new FileOutputStream(tmp);DataOutputStream out=new DataOutputStream(raw)){
                writer.write(out);out.flush();raw.getFD().sync();
            }
            Files.move(tmp.toPath(),target.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        }finally{tmp.delete();}
    }
    private void save(int active,int backup,int staged,int starting,int failed) throws IOException {
        atomic(index,out->{
            out.writeInt(base);out.writeInt(active);out.writeInt(backup);
            out.writeInt(staged);out.writeInt(starting);out.writeInt(failed);
        });
        current=active;previous=backup;pending=staged;trial=starting;blocked=failed;
        File[] pages=dir.listFiles((d,name)->name.endsWith(".page"));
        if(pages!=null)for(File f:pages){
            if(!f.equals(file(current))&&!f.equals(file(previous))&&!f.equals(file(pending)))f.delete();
        }
    }
    boolean compatible(Release r){
        return nativeId.length()==64&&nativeId.equals(r.nativeId)&&r.htmlHash.matches("[0-9a-f]{64}");
    }
    boolean accepts(int build){return build>Math.max(Math.max(base,current),Math.max(pending,blocked));}
    boolean staged(){return pending>0;}
    boolean failed(int build){return blocked>0&&build==blocked;}

    private Page load(int build) throws Exception {
        try(DataInputStream in=new DataInputStream(new FileInputStream(file(build)))){
            int length=in.readInt();
            require(length>0&&length<=PACKET_LIMIT);
            byte[] bytes=new byte[length];in.readFully(bytes);
            Release r=verifier.authenticate(new String(bytes,StandardCharsets.UTF_8));
            require(build>base&&r.build==build&&compatible(r));
            byte[] data=read(in,HTML_LIMIT);
            require(data.length>0&&digest(data).equals(r.htmlHash));
            return new Page(r,data);
        }
    }

    // An unacknowledged start (including process death) may never loop at boot.
    Page open() throws IOException {
        if(!dir.isDirectory()&&!dir.mkdirs())throw new IOException();
        if(!index.exists())return null;
        try(DataInputStream in=new DataInputStream(new FileInputStream(index))){
            if(in.readInt()!=base){save(0,0,0,0,0);return null;}
            current=in.readInt();previous=in.readInt();pending=in.readInt();
            trial=in.readInt();blocked=in.readInt();
        }catch(EOFException broken){save(0,0,0,0,0);return null;}
        if(trial!=0)rollback();
        if(pending!=0){
            try{load(pending);}catch(Exception bad){save(current,previous,0,0,blocked);}
        }
        while(current!=0){
            Page page;
            try{page=load(current);}catch(Exception bad){rollback();continue;}
            save(current,previous,pending,current,blocked);
            return page;
        }
        return null;
    }
    void stage(String packet,byte[] zip) throws Exception {
        byte[] raw=packet.getBytes(StandardCharsets.UTF_8);
        require(raw.length<=PACKET_LIMIT);
        Release r=verifier.authenticate(packet);
        require(compatible(r)&&accepts(r.build)&&trial==0);
        byte[] html=extract(r,zip);
        atomic(file(r.build),out->{out.writeInt(raw.length);out.write(raw);out.write(html);});
        save(current,previous,r.build,0,blocked);
    }
    void activate() throws IOException {
        require(staged()&&trial==0);
        save(pending,current,0,0,blocked);
    }
    void ready() throws IOException {
        if(trial!=0)save(current,previous,pending,0,blocked);
    }
    void rollback() throws IOException {
        recovered=true;
        save(previous,0,pending,0,Math.max(blocked,current));
    }
}
