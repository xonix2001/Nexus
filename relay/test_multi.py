"""Run after go build. Pass the local relay executable as the only argument."""
import socket, tempfile, urllib.request
import asyncio, json, os, secrets, subprocess, sys, websockets

async def run():
    url='ws://'+address+'/ws'
    def conn(token,version=''):
        return websockets.connect(url+version,extra_headers={'Authorization':'Bearer '+token})
    try:
        async with conn('wrong'):
            raise AssertionError('accepted invalid credential')
    except websockets.InvalidStatusCode as e:
        assert e.status_code==401
    async with conn(a) as pc,conn(b) as linux,conn(t,'?v=2') as phone:
        async def roster():
            data=json.loads(await phone.recv())
            return {row['id']:row['session'] for row in data['devices']}
        sessions=await roster()
        async def route(key,op):
            await phone.send(json.dumps(dict(id=key,session=sessions[key],payload=dict(op=op))))
        await route('linux','stop')
        assert json.loads(await linux.recv())=={'op':'stop'}
        await route('default','list')
        assert json.loads(await pc.recv())=={'op':'list'}
        await pc.send('{"type":"approval","id":"linux"}')
        assert json.loads(await phone.recv())['id']=='default'
        async with conn(b) as duplicate:
            await duplicate.wait_closed()
            assert duplicate.close_code==1008
        await linux.close()
        assert (await roster())['linux']==''
        async with conn(b) as new:
            assert (await roster())['linux']!=sessions['linux']
            await route('linux','stop')
            assert json.loads(await phone.recv())['type']=='unavailable'
            await route('default','send')
            assert json.loads(await pc.recv())['op']=='send'
        await phone.close()
        async with conn(t) as legacy:
            await legacy.send('legacy')
            assert await pc.recv()=='legacy'
    print('PASS auth, routing, identity, duplicate, stale session, isolation, legacy')

    def post(path,body=b''):
        req=urllib.request.Request('http://'+address+'/'+path,data=body,
            headers={'Authorization':'Bearer '+admin} if path.startswith('desktop') else {})
        with urllib.request.urlopen(req,timeout=3) as res:
            return res.read()
    code=json.loads(post("desktop?action=issue"))["code"]
    key=post("pair",code.encode()).decode()
    async with conn(key,"?v=2") as mobile:
        assert json.loads(await mobile.recv())['type']=='devices'
        assert json.loads(post("desktop?action=status"))['online']['Android · 2']
        key2=post("pair",json.loads(post("desktop?action=issue"))["code"].encode()).decode()
        async with conn(a,"?v=3") as host,conn(t,"?v=2") as usb,conn(key2,"?v=2") as other:
            clients=[mobile,usb,other]
            for n,client in enumerate(clients):
                session=next(d["session"] for d in json.loads(await client.recv())["devices"] if d["id"]=="default")
                await client.send(json.dumps(dict(id="default",session=session,payload=dict(op="history",n=n,_phone="forged"))))
            requests=[json.loads(await host.recv()) for _ in clients]
            assert len(set(x["_phone"] for x in requests))==3
            for x in reversed(requests):
                await host.send(json.dumps(x))
            for n,client in enumerate(clients):
                assert json.loads(await client.recv())["payload"]==dict(op="history",n=n)
        post("desktop?action=revoke")
        await mobile.wait_closed()
    try:
        async with conn(key):
            raise AssertionError("revoked key")
    except websockets.InvalidStatusCode as e:
        assert e.status_code==401
    mac_code=json.loads(post("desktop?action=mac"))["code"]
    mac=post("pair?device=mac",mac_code.encode()).decode()
    async with conn(mac,"?v=3") as air,conn(t,"?v=2") as phone:
        assert any(d["id"]=="mac" and d["session"] for d in json.loads(await phone.recv())["devices"])
        for action,status in [("status",200),("issue",401)]:
            req=urllib.request.Request("http://"+address+"/desktop?action="+action,data=b"",headers={"Authorization":"Bearer "+mac})
            try:
                with urllib.request.urlopen(req) as res:assert res.status==status
            except urllib.error.HTTPError as ex:assert ex.code==status
    print("PASS three phones, isolation, revoke, Mac pairing and role")
t,a,b,admin=[secrets.token_hex(32) for _ in range(4)]
directory=tempfile.TemporaryDirectory()
# Isolate this test from both the running relay and any deployment credentials.
with socket.socket() as listener:
    listener.bind(('127.0.0.1',0))
    address='127.0.0.1:'+str(listener.getsockname()[1])
env={k:os.environ[k] for k in ('PATH','SystemRoot','WINDIR','TEMP','TMP') if k in os.environ}
env.update(HOME=directory.name,NEXUS_PUBLIC_ADDR="127.0.0.1:0",NEXUS_PRIVATE_ADDR=address,NEXUS_DIRECT_PORT="0",
           NEXUS_PAIR_FILE=directory.name+"/pair",NEXUS_DESKTOP_TOKEN=admin,
           PHONE_TOKEN=t,AGENT_TOKEN=a,AGENT_TOKEN_linux=b)
proc=subprocess.Popen([sys.argv[1]],env=env)
try:
    import time
    time.sleep(.5)
    assert proc.poll() is None
    asyncio.run(asyncio.wait_for(run(),12))
finally:
    proc.terminate()
    proc.wait()
    directory.cleanup()
