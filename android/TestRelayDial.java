package org.nexus.mobile;

import java.net.*;
import java.util.*;
import javax.net.ssl.*;
import java.security.cert.CertificateException;
import okhttp3.Dns;

public final class TestRelayDial {
    private static void check(boolean ok){if(!ok)throw new AssertionError();}
    public static void main(String[] args) throws Exception {
        String host=okhttp3.HttpUrl.get(Deployment.RELAY).host();
        InetAddress a=InetAddress.getByName("2001:db8::1"), b=InetAddress.getByName("2001:db8::2");
        InetAddress c=InetAddress.getByName("192.0.2.1");
        Dns dns=h->Arrays.asList(a,b,c);
        RelayDial first=new RelayDial(null,null,dns);
        check(first.lookup("another.invalid").size()==3&&first.address()==null);
        check(first.lookup(host).equals(Collections.singletonList(a)));
        check(first.canSwitch(new SocketTimeoutException(),0)&&first.canSwitch(null,522));
        check(!first.canSwitch(null,401)&&!first.canSwitch(null,429));
        check(!first.canSwitch(new SSLPeerUnverifiedException("invalid"),0));
        check(!first.canSwitch(new SSLHandshakeException("invalid").initCause(new CertificateException()),0));
        RelayDial fallback=new RelayDial(null,a,dns);
        check(fallback.lookup(host).get(0).equals(c)&&!fallback.canSwitch(new ConnectException(),0));
        check(new RelayDial(c,null,dns).lookup(host).get(0).equals(c));
        check(new RelayDial(c,a,h->Arrays.asList(a,b)).lookup(host).get(0).equals(b));
        RelayDial single=new RelayDial(c,null,h->Collections.singletonList(b));
        check(single.lookup(host).get(0).equals(b)&&!single.canSwitch(new SocketTimeoutException(),0));
        System.out.println("PASS dual stack fallback, DNS change, one retry, no auth/certificate retries");
    }
}
