"""Deterministic tests for task ownership and interleaved backend messages.

Offline by design.
"""
import asyncio
import base64
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import nexus
from agy_backend import AgyBackend
from mock_phone import Phone


photos=["data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff"+bytes([i])+b"\xff\xd9").decode() for i in range(4)]


async def invalid_photos():
    phone=Phone()
    agent=nexus.Agent(None,phone)
    writes=[]
    agent.write=lambda **kw: writes.append(kw)
    for image in ([], photos*2, photos+[None], [photos[0], "bad"], [None], [photos],
                  ["data:image/jpeg;base64,QQ=="], [photos[0]+"Q"*360000]*2):
        await agent.phone(dict(op='send',image=image,text='image'))
        assert not writes and phone.log[-1]["reason"]=="invalidTask"
    assert nexus.image_inputs(photos[0])==photos[:1]
    assert nexus.image_inputs(photos)==photos
    print("PASS ordered image batches, single-image compatibility, quantity, total size and per-image checks")


async def codex(work):
    phone=Phone()
    agent=nexus.Agent(None,phone,shared=True)
    agent.threads={k:dict(id=k,cwd=str(work),project="project-"+k,archived=False) for k in ("alpha","beta")}
    agent.default_model="fixture"
    writes=[]
    agent.write=lambda **kw: writes.append(kw)
    def params(tid,slot,run=201):
        return dict(parallel=True,submission=run,threadId=tid,_phone=slot)
    a,b=params("alpha","one"),params("beta","two")
    # A phone and another phone can choose the same local submission number.
    for frame in (a,b):
        await agent.phone(dict(op="send",text=frame["threadId"],image=photos if frame is a else None,**frame))
    assert nexus.BUSY.exists()
    assert len(writes)==2 and writes[0]["id"]!=writes[1]["id"]
    for rid,tid in [(2,"beta"),(1,"alpha")]:
        await agent.codex(dict(id=rid,result=dict(thread=dict(id=tid))))
        inputs=writes[-1]["params"]["input"]
        assert [part["url"] for part in inputs if part["type"]=="image"]==(photos if tid=="alpha" else [])
        await agent.codex(dict(id=writes[-1]["id"],result=dict(turn=dict(id="turn-"+tid))))
    steer=dict(op="steer",request=800,text="复查结论")
    count=len(writes)
    for bad in (params("alpha","two"),params("beta","one"),params("alpha","one",202)):
        await agent.phone(dict(**steer,**bad))
        assert not phone.log.pop()["accepted"]
    assert len(writes)==count
    await agent.phone(dict(**steer,**a))
    await agent.phone(dict(**steer,**a))
    call=writes[-1]
    assert len(writes)==count+1 and call["method"]=="turn/steer"
    assert call["params"]==dict(threadId="alpha",expectedTurnId="turn-alpha",
                                input=[dict(type="text",text="复查结论",text_elements=[])])
    await agent.codex(dict(id=call["id"],result=dict(turnId="turn-alpha")))
    assert phone.log[-1]["accepted"] and phone.log[-1]["request"]==800
    await agent.phone(dict(**steer,**a))
    assert len(writes)==count+1 and phone.log[-1]["accepted"]
    await agent.phone(dict(op="steer",request=801,text="第二条",**a))
    await agent.codex(dict(id=writes[-1]["id"],error=dict(message="unsupported")))
    assert not phone.log[-1]["accepted"] and len(agent.pool.active)==2
    print("PASS steer ownership, expected turn, deduplication and rejection without interrupt")
    for tid in ("alpha","beta"):
        info=dict(threadId=tid,turnId="turn-"+tid)
        await agent.codex(dict(method="item/agentMessage/delta",params=dict(**info,delta=tid)))
        await agent.codex(dict(method="item/tool/requestUserInput",id=21,
                               params=dict(**info,questions=[dict(id="q",question=tid)])))
        await agent.codex(dict(method="item/commandExecution/requestApproval",id=22,
                               params=dict(**info,command=tid)))
        await agent.codex(dict(method="turn/plan/updated",params=dict(**info,plan=[dict(step=tid,status="inProgress")])))
    assert all(m['_phone']==('one' if m['threadId']=='alpha' else 'two') and m['submission']==201 for m in phone.log)
    n=len(writes)
    for bad in [params("alpha","two"),params("alpha","one",301),params("alpha","new")]:
        await agent.phone(dict(op="answer",id=21,answers=["wrong"],**bad))
        await agent.phone(dict(op="decision",id=22,allow=True,**bad))
        await agent.phone(dict(op="stop",**bad))
    assert len(writes)==n
    await agent.phone(dict(op="answer",id=21,answers=["ok"],**a))
    assert writes[-1]['result']['answers']['q']['answers']==["ok"]
    await agent.phone(dict(op="decision",id=22,allow=False,**b))
    assert writes[-1]['result']['decision']=='decline'
    assert not agent.pool.active["one",201].questions and agent.pool.active["two",201].questions
    assert agent.pool.active["one",201].approvals and not agent.pool.active["two",201].approvals
    await agent.phone(dict(op="stop",**b))
    assert writes[-1]['method']=='turn/interrupt' and writes[-1]['params']['threadId']=='beta'
    for tid,status in [("beta","interrupted"),("alpha","completed")]:
        await agent.codex(dict(method="turn/completed",params=dict(threadId=tid,turn=dict(id="turn-"+tid,status=status))))
        assert nexus.BUSY.exists()==(tid=="beta")
    await agent.phone(dict(op="send",text="duplicate",**a))
    assert not agent.pool.active
    # A stale stop cannot affect the next turn of the exact same thread.
    again=params("alpha","one",202)
    await agent.phone(dict(op="send",text="next turn",**again))
    await agent.phone(dict(op="stop",**a))
    assert not agent.pool.active["one",202].stop_requested
    await agent.codex(dict(id=writes[-1]["id"],error=dict(message="bad request")))
    assert not agent.pool.active and not nexus.BUSY.exists()
    await agent.pool.close()
    print("PASS cross-phone id collision, out-of-order RPCs, questions, approvals, stale stop, update lock")


async def acp(work):
    phone=Phone()
    messages=[]
    async def emit(owner,kind,**data):
        messages.append(dict(owner=owner,type=kind,**data))
    backend=AgyBackend(emit,cwd=str(work))
    backend.models={"fake":["high"]}
    backend.default_model="fake"
    backend._schedule_quota=lambda *a,**kw: None
    backend.threads={k:dict(id=k,cwd=str(work),project="p",title=k,archived=False) for k in ("a","b","c")}
    agent=nexus.Agent(None,phone,agy=backend)
    pool=agent.agy_pool
    gate={k:asyncio.Event() for k in "abc"}
    started={k:asyncio.Event() for k in "abc"}
    async def start(self): pass
    async def rpc(self,method,p,timeout=None):
        k=p.get('sessionId')
        if method=="session/load" and k=="c":
            started[k].set()
            await gate[k].wait()
        if method=="session/prompt":
            encoded=[x["data"] for x in p["prompt"] if x["type"]=="image"]
            assert encoded==([v.split(",",1)[1] for v in photos] if k=="b" else [])
            started[k].set()
            await gate[k].wait()
            return dict(result=dict(stopReason="cancelled" if self.stop_requested else "end_turn"))
        return dict(result={})
    backend.ensure_started=lambda:start(backend)
    with patch.object(AgyBackend,"ensure_started",start),patch.object(AgyBackend,"_rpc",rpc):
        for run,k in enumerate("ab",1):
            await pool.receive_acp(dict(op="send",parallel=True,threadId=k,text="test-"+k,submission=run,image=photos if k=="b" else None))
            await asyncio.wait_for(started[k].wait(),2)
        assert len(pool.active)==2
        assert messages[0]["submission"]==1 and messages[1]["submission"]==2
        await pool.receive_acp(dict(op="history",threadId="c"))
        await asyncio.wait_for(started["c"].wait(),2)
        await pool.receive_acp(dict(op="stop",threadId="b",parallel=True,submission=1))
        assert not any(w.stop_requested for w in pool.active.values())
        await pool.receive_acp(dict(op="stop",threadId="a",parallel=True,submission=1))
        one,two=pool.active.values()
        assert one.stop_requested and not two.stop_requested
        gate["a"].set()
        await one._turn_task
        assert nexus.BUSY.exists() and messages[-1]["submission"]==1 and messages[-1]["error"]=="已停止"
        gate["b"].set()
        await two._turn_task
        assert not pool.active and not nexus.BUSY.exists()
        assert messages[-1]["submission"]==2 and not messages[-1]["error"]
        gate["c"].set()
        await asyncio.gather(*pool.readers)
        assert messages[-1]["type"]=="history" and messages[-1]["threadId"]=="c"
        await pool.close()
    print("PASS independent Antigravity prompts, background history replay, targeted cancel and cleanup")


async def quota():
    phone=Phone()
    agent=nexus.Agent(None,phone)
    started,finish=threading.Event(),threading.Event()
    def query():
        started.set()
        finish.wait(3)
        return dict(result="ok",updated=1)
    with patch.object(nexus,"can_refresh_gpt",return_value=True),patch.object(nexus,"query_gpt_once",side_effect=query) as live:
        for fields in ({},{"confirmed":False},{"confirmed":1},{"confirmed":True,"request":False}):
            await agent.phone(dict({"op":"refreshGptQuota","_phone":"a","request":1},**fields))
        assert not agent.gpt_query and not live.called
        await agent.phone(dict(op="refreshGptQuota",_phone="a",request=101,confirmed=True))
        assert await asyncio.to_thread(started.wait,1) and nexus.BUSY.exists()
        await agent.phone(dict(op="refreshGptQuota",_phone="b",request=102,confirmed=True))
        assert phone.log[-1]['_phone']=='b' and phone.log[-1]['result']=='busy'
        await agent.phone(dict(op="ping",_phone="b"))
        assert phone.log[-1]['type']=='pong'
        finish.set()
        await agent.gpt_query
        assert phone.log[-1]['_phone']=='a' and phone.log[-1]['request']==101
        assert live.call_count==1 and not nexus.BUSY.exists()
    print("PASS confirmed quota gate, no duplicate concurrent probe, phone and busy isolation")


async def main():
    with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,AGENT_TOKEN="fixture"),patch.object(nexus,"BUSY",Path(folder)/".busy"):
        await invalid_photos()
        await codex(Path(folder))
        await acp(Path(folder))
        await quota()


if __name__=="__main__":
    asyncio.run(main())
