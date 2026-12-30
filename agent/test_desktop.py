"""Offline desktop observation, native and async replies, saved image boundaries."""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from PIL import Image
import nexus


class Phone:
    def __init__(self):
        self.log = []

    async def send(self, frame):
        self.log.append(json.loads(frame))


async def exercise(home):
    phone = Phone()
    a = nexus.Agent(None, phone, shared=True)
    writes = []
    a.write = lambda **msg: writes.append(msg)
    tid = "a" * 36
    turn = dict(id="turn", status="inProgress", items=[])
    result = dict(data=[turn])
    a.threads[tid] = dict(cwd=str(home / "project"))
    query = (tid, None, None)
    nexus.source.set("one")
    await a.history(query, result, True)
    assert writes[-1]["params"] == dict(threadId=tid, excludeTurns=True)
    await a.codex(dict(id=writes[-1]["id"], result=dict(thread=dict(status=dict(type="active")))))
    params = dict(threadId=tid, turnId="turn")
    await a.codex(dict(method="turn/plan/updated", params=dict(**params, plan=[
        dict(step="first", status="completed"), dict(step="second", status="in_progress")])))
    assert phone.log[-1]["steps"][1]["status"] == "inProgress"
    await a.codex(dict(method="item/tool/requestUserInput", id=0,
                       params=dict(**params, questions=[dict(id="title", question="Title?")])))
    answer = dict(op="desktopAnswer", id=0, answers=["My title"], **params)
    n = len(writes)
    for fields in [dict(_phone="two"),dict(_phone="one",turnId="old"),dict(_phone="one",answers=[])]:
        await a.phone({**answer,**fields})
        assert len(writes)==n
    await a.phone(dict(answer,_phone="one"))
    assert writes[-1]==dict(id=0,result=dict(answers=dict(title=dict(answers=["My title"]))))
    assert not phone.log[-1]["questions"]
    question = dict(type="agentMessage", id="async1", delivery="async", text="",
                    questions=[dict(title="Where?", options=["left","right"]),dict(title="Name?")])
    turn["items"].append(question)
    await a.history(query, result, True)
    q = phone.log[-2]["questions"][0]
    assert q["questions"][0]["options"][0]["label"]=="left"
    submit = dict(answer,_phone="one",id=q["id"],answers=["left","Sea"])
    await a.phone(submit)
    steer=writes[-1]
    assert steer["method"]=="turn/steer" and steer["params"]["expectedTurnId"]=="turn"
    text=steer["params"]["input"][0]["text"]
    reply=nexus.read_reply(text)
    assert [r["answer"] for r in reply]==["left","Sea"]
    assert json.loads(reply[1]["questionItemId"])==["request_user_input_async","async1",1]
    await a.phone(submit)
    assert writes[-1] is steer
    await a.codex(dict(id=steer["id"],result=dict(turnId="turn")))
    await a.history(query,result,True)
    assert not phone.log[-2]["questions"]
    turn["items"].append(dict(type="userMessage",content=[dict(type="text",text=text)]))
    turn["status"]="completed"
    await a.history(query,result,True)
    assert not a.watches and writes[-1]["method"]=="thread/unsubscribe"
    assert "send_user_message" not in phone.log[-1]["chunk"] and "followUp" not in phone.log[-1]["chunk"]
    print("PASS desktop refresh, step status, owner and turn checks, reply formats and resolution")

    project=home/"project"
    project.mkdir()
    img=Image.new("RGB",(360,300),"green")
    img.save(project/"cover.png")
    img.save(home/"outside.png")
    assert not nexus.message_images("![test](../outside.png)",project)
    assert nexus.message_images("![test](cover.png)",project)
    text="### 相册 🌊\n\n![缺失](missing.png)\n\n![封面](cover.png)\n\n### 验证"
    turn["items"]=[dict(type="agentMessage",id="test",text=text)]
    await a.history(query,result)
    row=json.loads(phone.log[-1]["chunk"])[0]
    assert row["text"]==text and len(row["events"])==1
    pic=row["events"][0]
    assert pic["inline"] and pic["src"]=="cover.png" and pic["preview"]
    assert pic["at"]==len(text.split("\n\n### 验证")[0].encode("utf-16-le"))//2
    assert not nexus.message_images("![remote](https://example.org/cover.png)",project)
    print("PASS answer image location, missing first image, URL rejection and UTF-16 offsets")
    session=home/"sessions"/("rollout-"+tid+".jsonl")
    session.parent.mkdir()
    buf=io.BytesIO()
    img.save(buf,"PNG")
    data="data:image/png;base64,"+base64.b64encode(buf.getvalue()).decode()
    records=[dict(type="task_started",turn_id="turn"),
             dict(type="function_call",name="update_plan",arguments=json.dumps(
                 dict(plan=[dict(step="saved",status="completed")]))),
             dict(type="item_completed",thread_id=tid,turn_id="turn",item=dict(type="ImageView",id="pic")),
             dict(type="custom_tool_call_output",output=[dict(type="input_image",image_url=data)])]
    session.write_text("".join(json.dumps(dict(type="event_msg",payload=r))+"\n" for r in records))
    a.session_paths[tid]=str(session)
    media,plans=nexus.saved_media(session,tid)
    assert media["turn","pic"] and plans["turn"][0]["step"]=="saved"
    assert nexus.saved_media(session,"f"*36)==({},{})
    turn["items"]=[dict(type="imageView",id="pic",path="../gone.png"),
                   dict(type="imageView",id="other",path="../outside.png")]
    await a.history(query,result)
    rows=json.loads(phone.log[-1]["chunk"])
    assert rows[0]["event"]["preview"] and not rows[1]["event"].get("preview")
    print("PASS session-bound embedded preview, absent file, outside-project denial and saved plan")

    a.text="test"
    a.thread=tid
    a.turn="turn"
    a.owner="one"
    a.workdir=str(project)
    a.last=dict(events=[],answer="")
    await a.codex(dict(method="item/completed",params=dict(**params,item=question)))
    assert "async:async1" in a.questions
    await a.phone(dict(submit,op="answer"))
    await a.codex(dict(id=writes[-1]["id"],result=dict(turnId="turn")))
    assert not a.questions
    await a.codex(dict(method="item/completed",params=dict(**params,item=turn["items"][0])))
    await asyncio.gather(*a.pool.readers)
    assert a.last["events"][-1]["preview"]
    await a.codex(dict(method="item/completed",params=dict(**params,item=dict(
        type="agentMessage",id="reply",text=text,phase="final_answer"))))
    assert phone.log[-1]["previewSources"]==["cover.png"]
    assert phone.log[-1]["previews"]==[pic["preview"]]
    assert a.last["events"][-1]["preview"]==pic["preview"]
    print("PASS live async question, reply and image reconnect snapshot")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root,patch.dict(os.environ,CODEX_HOME=root):
        asyncio.run(exercise(Path(root)))
