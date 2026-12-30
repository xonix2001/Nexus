package org.nexus.mobile;

public final class TestLinkPolicy {
    static void check(boolean ok){ if(!ok)throw new AssertionError(); }

    static void batch(LinkPolicy p,long t,int start,int latency) {
        for (int i=0;i<3;i++) {
            int id=p.ping(t+i*300);
            check(id==start+i);
            check(p.ping(t+i*300+15)==0);
            p.pong(t+i*300+latency,id);
            p.pong(t+i*300+latency+5,id);
        }
    }
    static LinkPolicy selected() {
        LinkPolicy p=new LinkPolicy();
        p.begin(true);
        batch(p,0,1,174);
        for(int i=0;i<4;i++)check(p.sample(700+i*300,72,"a")==(i==3));
        return p;
    }
    static void compare(){
        for (int relay:new int[]{50,80,90,180,400}) {
            LinkPolicy p=new LinkPolicy();p.begin(true);
            batch(p,0,1,relay);
            for(int i=0;i<4;i++)check(p.sample(1100+i*300,72,"a")==(i==3&&relay>=90));
        }
        LinkPolicy p=new LinkPolicy();p.begin(true);
        batch(p,0,1,260);
        for(int i=0;i<12;i++){
            int latency=i%2==0?60:196;
            check(!p.sample(1000+i*300+latency,latency,"a"));
        }
        for(int i=0;i<8;i++)check(!p.sample(5000+i*600,66,"a"));
        p.begin(true);
        for(int i=0;i<3;i++)check(p.ping(300*i)==i+1);
        p.pong(800,1);p.pong(820,2);p.pong(880,2);p.pong(890,4);
        for(int i=0;i<4;i++)check(!p.sample(1000+i*300,72,"a"));
        p.pong(2010,3);
        check(p.sample(2200,72,"a"));
    }
    static void delayedRelay(){
        for(int replies=0;replies<=3;replies++){
            LinkPolicy p=new LinkPolicy();
            p.begin(true);
            for(int i=0;i<3;i++)check(p.ping(i*300)==i+1);
            for(int i=0;i<replies;i++)p.pong(3100+i*300,i+1);
            for(int i=0;i<4;i++)check(p.sample(3900+i*300,86,"mobile")==(i==3 && replies>0));
        }
        LinkPolicy fast=new LinkPolicy();fast.begin(true);
        for(int i=0;i<3;i++)check(fast.ping(i*300)==i+1);
        fast.pong(345,2);fast.pong(625,3);
        for(int i=0;i<4;i++)check(!fast.sample(4000+i*300,86,"mobile"));
    }
    static void active() {
        LinkPolicy p=selected();
        check(p.keep(3400)&&p.keep(4050));
        batch(p,4050,4,110);
        check(p.keep(4700));
        check(!p.fallback(5000,72,false));
        check(!p.fallback(5230,72,true)&&p.fallback(5230,72,false));
        p.keepAck(5231,100);
        check(!p.fallback(5232,72,false));

        p=selected();
        check(!p.fallback(38000,72,false)); // resumed after Android suspension
        check(p.keep(38000)&&p.keep(38650)&&p.keep(39300));
        check(p.fallback(39800,72,true));
        p=selected();
        check(p.keep(3400)&&p.keep(4050)&&p.keep(4700));
        check(!p.fallback(5600,72,false)); // no fresh reply from standby
        check(!p.fallback(8100,1000,false)&&p.fallback(9600,1000,false));

        p=selected();
        p.keepAck(3600,300);p.keepAck(5400,310);
        batch(p,5500,4,95);
        check(!p.fallback(6400,140,false));
        p.keepAck(7200,300);
        check(!p.fallback(7201,150,true)&&p.fallback(7201,150,false));
        p.keepAck(9000,75);
        check(!p.fallback(9001,100,false));
    }
    public static void main(String[] args){
        compare();active();delayedRelay();
        LinkPolicy p=new LinkPolicy();
        check(p.canProbe(0)&&p.ping(0)==0);
        check(!p.sample(0,74,"a")&&!p.sample(15,68,"a")&&!p.sample(300,76,"a"));
        check(!p.sample(600,900,"a")&&!p.sample(900,71,"a")&&!p.sample(1200,70,"b"));
        check(!p.sample(2800,76,"b")&&!p.sample(3100,74,"b")&&!p.sample(3400,77,"b")&&p.sample(3700,71,"b"));
        p.begin(false);
        check(!p.sample(0,70,"a")&&!p.sample(20,80,"b"));
        check(!p.sample(300,74,"a")&&!p.sample(320,78,"b")&&!p.sample(600,73,"a")&&p.sample(900,71,"a"));
        long now=12000;
        for(int cooldown:new int[]{60000,120000,240000,300000,300000}){
            p.failed(now);
            check(!p.canProbe(now+cooldown-1)&&p.retryIn(now)==cooldown);
            now+=cooldown;
            check(p.canProbe(now));
        }
        for(int i=0;i<4;i++)check(p.sample(now+i*300,70,"a")==(i==3));
        p.failed(now+130000);check(p.retryIn(now+130000)==60000);
        p.reset();check(p.canProbe(0));
        check(LinkPolicy.ackEnd(640,32,43)==44 && LinkPolicy.ackEnd(640,31,43)==640);
        System.out.println("PASS simultaneous link comparison, jitter/loss rejection, stalled and degraded paths, transfer protection, cooldown");
    }
}
