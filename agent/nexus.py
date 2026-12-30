"""One trusted relay, multiple phones and the host's Codex projects. Run from the project folder."""
import asyncio
import re
import io
from functools import lru_cache
from contextvars import ContextVar

source=ContextVar("phone",default="usb")
import json
import hashlib
import base64
import subprocess
import os
from pathlib import Path
import secrets
import shutil
import socket
import sys
import websockets
from settings import child_env, origin, private_origin
from urllib.parse import urlsplit
try:
    from agy_backend import AgyBackend, agy_available, image_inputs, prepare_history_images
except ImportError:
    AgyBackend = None
    def prepare_history_images(rows):
        for row in rows:
            if row.pop('_images',None):
                row['text']+='[图片无法预览]'
    def image_inputs(value):
        if value is not None:
            raise ValueError("请更新主机代理后再发送图片")
        return []
    async def agy_available():
        return False
from export_ssh_projects import desktop_state, browse_folders, prepare_project, rollback_folder

BUSY=Path.home()/".local/state/org.nexus/agent.busy"
QUOTA_PUBLISHER=Path(__file__).resolve().with_name("quota_snapshot.py")

def can_refresh_gpt():
    return sys.platform.startswith("linux") and "--local-relay" in sys.argv and os.getenv("NEXUS_ENABLE_QUOTA")=="1" and QUOTA_PUBLISHER.is_file()

def query_gpt_once():
    # Fixed local helper only. No client-controlled arguments, admin keys,
    # account names or raw Sub2API errors are passed to the paired device.
    try:
        run=subprocess.run([sys.executable,"-Es",str(QUOTA_PUBLISHER),"--manual"],
            cwd=QUOTA_PUBLISHER.parent,env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"},
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            timeout=45,check=True)
        reply=json.loads(run.stdout)
        if isinstance(reply,dict) and reply.get("result") in ("ok","empty","partial","failed","cooldown","busy"):
            return {k:reply[k] for k in ("result","wait","updated","failed","quota") if k in reply}
    except (OSError,ValueError,subprocess.SubprocessError):
        pass
    return {"result":"failed"}

def skill_catalog(result,cwd):
    """Paths stay on the host. IDs expire when a skill moves or changes scope."""
    skills={}
    for group in result.get('data',[]):
        if Path(group.get('cwd',''))!=Path(cwd):
            continue
        for s in group.get('skills',[]):
            name,path=s.get('name'),s.get('path')
            if not s.get('enabled') or not path or not name:
                continue
            key=hashlib.sha256(json.dumps([cwd,name,path]).encode()).hexdigest()[:24]
            interface=s.get('interface') or {}
            label=interface.get('displayName') or name
            description=interface.get('shortDescription') or s.get('shortDescription') or s.get('description') or ''
            skills[key]=(dict(id=key,name=name[:160],label=label[:160],scope=s.get('scope'),
                              description=description[:360]),dict(type='skill',name=name,path=path))
    return skills

def user_input(item,root):
    text,skills,images=[],[],[]
    for x in item.get('content',[]):
        if x['type']=='text':text.append(x.get('text',''))
        elif x['type']=='image':
            images.append(x.get('url'))
        elif x['type']=='localImage':
            data=project_preview(root,x.get('path'))
            images.append('data:image/jpeg;base64,'+data if data else None)
        elif x['type']=='skill':skills.append(dict(name=x['name']))
    return '\n'.join(text),skills,images

@lru_cache(maxsize=48)
def preview(path,stamp):
    return render_preview(path)

def render_preview(path):
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path,formats=("JPEG","PNG","WEBP","GIF")) as image:
            if image.width*image.height>24000000:return None
            for side in (960,720,512,320,224):
                image.thumbnail((side,side))
                buf=io.BytesIO()
                image.convert("RGB").save(buf,"JPEG",quality=86)
                if buf.tell()<=72000:return base64.b64encode(buf.getvalue()).decode()
    except (OSError,ValueError,Image.DecompressionBombError):
        return None

def project_preview(root,name):
    if not root or not isinstance(name,str) or not name or name.startswith(('//',chr(92))):
        return None
    if os.name=='nt' and ':' in name[2:]:
        return None
    try:
        root=Path(root).resolve(strict=True)
        path=(root/name).resolve(strict=True)
        if path.is_relative_to(root) and path.is_file() and path.stat().st_size<=16000000:
            return preview(path,path.stat().st_mtime_ns)
    except (OSError,ValueError,RuntimeError):
        pass
    return None

def plan_steps(entries):
    steps=[]
    for s in (entries or [])[:32]:
        if not isinstance(s,dict) or not isinstance(s.get('step'),str):continue
        status=s.get('status')
        steps.append(dict(step=s['step'][:300],status='inProgress' if status=='in_progress' else status))
    return steps


def async_questions(item):
    # Desktop sends these as agent messages, not requestUserInput RPCs.
    raw=item.get('questions')
    if not raw or not item.get('id') or not isinstance(raw,list):return []
    result=[]
    for i,q in enumerate(raw):
        if not isinstance(q,dict) or not isinstance(q.get('title'),str):return []
        key=json.dumps(['request_user_input_async',item['id'],i],separators=(',',':'))
        options=[dict(label=s) for s in q.get('options') or [] if isinstance(s,str)]
        result.append(dict(id=key,question=q['title'],options=options))
    return result


REPLY_TAG='send_user_message_question_reply'


def reply_text(questions,answers):
    records=[dict(questionItemId=q['id'],question=q['question'],answer=a)
             for q,a in zip(questions,answers)]
    return '<'+REPLY_TAG+'>\n'+json.dumps(records,ensure_ascii=False,separators=(',',':'))+'\n</'+REPLY_TAG+'>'


def read_reply(text):
    text=text.strip()
    if text.startswith('<'+REPLY_TAG+'>') and text.endswith('</'+REPLY_TAG+'>'):
        try:
            rows=json.loads(text[len(REPLY_TAG)+2:-len(REPLY_TAG)-3])
            if isinstance(rows,list) and rows and all(isinstance(r,dict) and all(
                    isinstance(r.get(k),str) for k in ('questionItemId','question','answer')) for r in rows):
                return rows
        except ValueError:pass
    return []


def answered_ids(items):
    return {r['questionItemId'] for item in items if item['type']=='userMessage'
            for part in item.get('content',[]) if part.get('type')=='text'
            for r in read_reply(part.get('text',''))}


def valid_answers(questions,answers):
    return (isinstance(answers,list) and len(answers)==len(questions) and
            all(isinstance(x,str) and x.strip() and len(x)<=4000 for x in answers))


def saved_media(path,tid):
    # Only consult the server's own session record. Never open a path supplied
    # by a phone or a tool for an out-of-project image.
    if not path or not re.fullmatch('[0-9a-fA-F-]{36}',tid):return {},{}
    try:
        home=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))
        root=(home/'sessions').resolve(strict=True)
        file=Path(path).resolve(strict=True)
        if not (file.is_relative_to(root) and file.name.endswith('-'+tid+'.jsonl') and file.is_file()):
            return {},{}
        st=file.stat()
        return scan_session(file,tid,st.st_size,st.st_mtime_ns)
    except (OSError,ValueError,RuntimeError):
        return {},{}


@lru_cache(maxsize=6)
def scan_session(file,tid,size,stamp):
    # ImageView in the public API has only a path. The originating tool
    # output may still contain the bytes even after a temporary file is gone.
    images,plans={},{}
    turn=None
    pending=[]
    with file.open('rb') as f:
        if size>32*1024**2:
            f.seek(size-32*1024**2)
            f.readline()
        for line in f:
            if not any(k in line for k in (b'"ImageView"',b'"task_started"',b'"update_plan"',
                    b'"plan_update"',b'"input_image"',b'"turn_context"')):continue
            try:
                record=json.loads(line)
                e=record['payload']
                kind=e.get('type')
                if kind=='task_started' or record['type']=='turn_context':
                    turn=e.get('turn_id')
                    pending=[]
                elif kind=='item_completed' and e.get('thread_id')==tid and e['item']['type']=='ImageView':
                    turn=e['turn_id']
                    pending.append((turn,e['item']['id']))
                elif kind=='plan_update' or kind=='function_call' and e.get('name')=='update_plan':
                    args=e if kind=='plan_update' else json.loads(e['arguments'])
                    if turn:plans[turn]=plan_steps(args.get('plan'))
                elif kind in ('custom_tool_call_output','function_call_output') and pending:
                    urls=[v.get('image_url') for v in e['output'] if isinstance(v,dict) and v.get('type')=='input_image']
                    if len(urls)==len(pending):
                        for key,url in zip(pending,urls):
                            if isinstance(url,str) and url.startswith('data:image/'):
                                images[key]=url
                    pending=[]
            except (ValueError,KeyError,TypeError,AttributeError):continue
    # Bound cache and transport memory, prefer the latest previews.
    result={}
    for key,url in reversed(list(images.items())[-20:]):
        data=inline_preview(url)
        if data:result[key]=data
        if sum(map(len,result.values()))>=960000:break
    return result,plans


def inline_preview(url):
    if not isinstance(url,str) or len(url)>12000000 or not re.match(
            r'^data:image/(?:jpeg|png|webp|gif);base64,',url):return None
    try:
        return render_preview(io.BytesIO(base64.b64decode(url.split(',',1)[1],validate=True)))
    except ValueError:return None


def message_images(text,root):
    """Use the original Markdown positions in WebView UTF-16 units.

    Older mobile clients use the ordinary imageView presentation at each
    offset. Newer clients match the Markdown token and leave blocks intact.
    """
    from urllib.parse import unquote
    pictures=[]
    for m in re.finditer(r'!\[([^\]\n]*)\]\((?:<([^>\n]+)>|([^()\n]+))\)',text):
        name=unquote(m[2] or m[3])
        if (not re.search(r'\.(png|jpe?g|gif|webp)$',name,re.I) or
                re.match(r'^(?:[a-zA-Z]+:/{2}|//)',name)):continue
        data=project_preview(root,name)
        if not data:continue
        at=len(text[:m.end()].encode('utf-16-le'))//2
        pictures.append(dict(id='inline-'+str(at),kind='imageView',at=at,
                             inline=True,src=name,preview=data,running=False))
        if len(pictures)==4:break
    return pictures


def keep_preview(events):
    remaining=320000
    for event in reversed(events):
        size=len(event.get('preview') or '')
        if size>remaining:event.pop('preview',None)
        else:remaining-=size


def safe_detail(value):
    value=str(value or "")
    if re.search(r"(?i)sk-[\w-]{10}|bearer\s|password|credential|secret|token|api[_-]?key|authorization|dpapi|private key",value):
        return "含敏感字段，已隐藏"
    return value[:800]+("…" if len(value)>800 else "")

def turn_duration(turn):
    duration=turn.get("durationMs")
    if isinstance(duration,(int,float)) and duration>=0:
        return int(duration)
    start,end=turn.get("startedAt"),turn.get("completedAt")
    if isinstance(start,(int,float)) and isinstance(end,(int,float)) and end>=start:
        return int((end-start)*1000)
    return None

def activity(item,root,running=False):
    kind=item["type"]
    if not item.get("id"):return None
    event=dict(id=item["id"],kind=kind,running=running)
    if kind=="commandExecution":
        command=item.get("command","")
        event["detail"]=safe_detail(command)
        if item.get("exitCode") is not None:event["exit"]=item["exitCode"]
        event["failed"]=item.get("status") in ("failed","declined","cancelled")
    elif kind=="webSearch":
        action=item.get("action") or {}
        value=action.get("url") or action.get("query") or item.get("query")
        event["detail"]=safe_detail(str(value).split("?")[0] if action.get("url") else value)
        if action.get("url"):event["kind"]="openPage"
    elif kind=="imageGeneration":
        event.update(kind="imageView",detail="生成的图片")
        if not running:
            raw=item.get('result')
            event["preview"]=(inline_preview(raw if raw.startswith('data:') else 'data:image/png;base64,'+raw)
                              if isinstance(raw,str) and raw else project_preview(root,item.get('savedPath')))
    elif kind=="imageView":
        path=Path(item.get("path") or "")
        event["detail"]=path.name
        if not running and root:
            event["preview"]=project_preview(root,str(path))
    elif kind=="fileChange":
        event["detail"]="\n".join(Path(c["path"]).name for c in item.get("changes",[]) if c.get("path"))[:800]
        event["failed"]=item.get("status")=="failed"
    elif kind=="reasoning":
        event["detail"]="\n".join(s for s in item.get("summary",[]) if isinstance(s,str))[:2000]
        if not running and not event["detail"]:return None
    elif kind=="contextCompaction":
        # Older Android versions only understand the original activity kinds.
        event.update(kind="reasoning",compact=True,detail="正在压缩上下文" if running else "上下文已压缩")
    else:
        return None
    return event

async def send_file(send_fn, slot, threads, msg, backend=None):
    request=msg.get('request')
    extra={'backend':backend} if backend else {}
    try:
        root=Path(threads[msg['threadId']]['cwd']).resolve(strict=True)
        name=msg['path']
        if name.startswith(('//',chr(92))) or (os.name=='nt' and ':' in name[2:]):
            raise ValueError()
        path=(root/name).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError()
        with path.open('rb') as f:
            size=os.fstat(f.fileno()).st_size
            if size>100*1024**2:
                return await send_fn(slot,'fileChunk',request=request,error='文件超过 100 MB',**extra)
            offset=0
            while True:
                chunk=f.read(min(192*1024,size-offset))
                if not chunk and offset<size:
                    raise OSError()
                await send_fn(slot,'fileChunk',request=request,name=path.name,size=size,offset=offset,
                              data=base64.b64encode(chunk).decode('ascii'),**extra)
                offset+=len(chunk)
                if offset==size:
                    break
                await asyncio.sleep(0)
    except (OSError,KeyError,ValueError,RuntimeError,TypeError):
        await send_fn(slot,'fileChunk',request=request,error='文件不可读或不在当前会话的工作目录中',**extra)

class TaskPool:
    """One execution context per (phone, submission). The catalog is shared.

    Codex contexts multiplex the same app-server connection. ACP has mutable
    session configuration and history replay, so each prompt gets its own
    process and the catalog connection stays available for browsing.
    """
    def __init__(self, agent, acp=False):
        self.agent = agent
        self.acp = acp
        self.root = agent.agy if acp else agent
        self.active = {}
        self.recent = {}
        self.recover = {}
        self.cleanup = set()
        self.readers = set()
        self.root.capabilities.update(parallel=True,runStatus=True)
        if acp:
            self.root.snapshots = self.snapshots

    def by_thread(self, tid):
        if tid:
            return next((w for w in self.active.values() if w.thread == tid), None)

    async def emit(self, slot, kind, **fields):
        if self.acp:
            return await self.root.send(slot, kind, **fields)
        source.set(slot)
        await self.root.send(kind, **fields)

    async def snapshots(self, slot):
        # Separate packets keep multiple long answers below the relay frame
        # limit. Never replay one phone's live output or controls to another.
        wanted = self.recover.pop(slot, None)
        if wanted is None:
            return
        packets = [s for (owner, run), s in self.recent.items() if owner == slot and run in wanted]
        for (owner, run), worker in self.active.items():
            if owner != slot or worker.last is None:
                continue
            packets.append(self.live_state(worker))
        for fields in packets:
            await self.emit(slot, 'runSnapshot', **fields)

    def live_state(self, worker):
        approvals = [dict(id=k, title=v['title'] if self.acp else v) for k, v in worker.approvals.items()]
        questions = [dict(id=k, questions=v) for k, v in getattr(worker, 'questions', {}).items()]
        return dict(submission=worker.run_id, threadId=worker.thread, project=worker.run_project,
                    busy=True, last=worker.last, approvals=approvals, questions=questions)

    def finish(self, worker):
        key = (worker.owner, worker.run_id)
        if self.active.get(key) is not worker:
            return
        del self.active[key]
        if worker.last:
            self.recent[key] = dict(submission=worker.run_id, threadId=worker.thread,
                                    project=worker.run_project, busy=False, last=worker.last)
            while len(self.recent) > 32:
                del self.recent[next(iter(self.recent))]
        if self.acp:
            async def release():
                if worker._turn_task:
                    await asyncio.gather(worker._turn_task, return_exceptions=True)
                await worker.close()
            task = asyncio.create_task(release())
            self.cleanup.add(task)
            task.add_done_callback(self.cleanup.discard)
        self.agent.sync_busy()

    async def receive_acp(self, msg):
        # session/load and session/list may take seconds. Keep the phone's
        # receive loop free to stop a prompt or resolve an approval meanwhile.
        if msg.get('op') not in ('list', 'history', 'skills', 'download'):
            return await self.phone(msg)
        async def read():
            try:
                await self.phone(msg)
            except (OSError, websockets.ConnectionClosed):
                return
        task = asyncio.create_task(read())
        self.readers.add(task)
        task.add_done_callback(self.readers.discard)

    async def close(self):
        readers = list(self.readers)
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        workers = list(self.active.values())
        if self.acp:
            await asyncio.gather(*(w.close() for w in workers), return_exceptions=True)
            if self.cleanup:
                await asyncio.gather(*self.cleanup, return_exceptions=True)
        else:
            for w in workers:
                w.cancel_auto_timer()
        self.active.clear()

    def new_worker(self, slot, run, project):
        root = self.root
        if self.acp:
            async def emit(owner, kind, **fields):
                if kind == 'done':
                    self.finish(worker)
                fields.setdefault('threadId', worker.thread)
                await root._send_fn(owner, kind, submission=run, **fields)
            worker = AgyBackend(emit, cwd=root.cwd, safe_detail=root._safe_detail,
                                on_busy=self.agent.sync_busy, binary=root._binary)
            worker.thread_meta = root.thread_meta
            worker.catalog = root
        else:
            worker = Agent(root.proc, root.ws, root.shared, parent=root)
        worker.owner, worker.run_id, worker.run_project = slot, run, project
        worker.cwd, worker.threads, worker.projects = root.cwd, root.threads, root.projects
        worker.models, worker.default_model = root.models, root.default_model
        worker.capabilities = root.capabilities
        self.active[slot, run] = worker
        return worker

    async def phone(self, msg):
        op, slot = msg.get('op'), msg.get('_phone', 'usb')
        tid, run = msg.get('threadId'), msg.get('submission')
        scoped = msg.get('parallel') is True
        valid = type(run) is int and 0 < run < 2**53
        starting = op in ('send', 'compact') or (op == 'goal' and msg.get('action') in ('start', 'resume'))
        if op=='steer':
            # A steer can only address the sender's existing run, never start a turn.
            request=msg.get('request')
            if not scoped or not valid or type(request) is not int or not 0<request<2**53:
                return
            worker=self.active.get((slot,run))
            if self.acp or not worker or not tid or tid!=worker.thread:
                return await self.emit(slot,'steerResult',submission=run,request=request,
                                       threadId=tid,accepted=False)
            source.set(slot)
            return await worker.steer(request,msg.get('text'))
        if op=='runStatus':
            # Local memory only. No model call, catalog enumeration or task restart.
            if not (scoped and valid and type(msg.get('request')) is int):
                return
            worker=self.active.get((slot,run))
            if worker and worker.last is not None:
                state=(self.live_state(worker) if msg.get('recover') is True else
                       dict(submission=run,busy=True,threadId=worker.thread))
            else:
                state=self.recent.get((slot,run),dict(submission=run,unknown=True))
            return await self.emit(slot,'runStatus',request=msg['request'],**state)
        if op == 'list' and not msg.get('version') and scoped:
            wanted = msg.get('recover')
            self.recover[slot] = {r for r in wanted if type(r) is int} if isinstance(wanted, list) else set()
        if starting:
            if not self.acp and isinstance(tid,str) and tid in self.root.watches:
                return await self.emit(slot,'done',submission=run,threadId=tid,operation=op,
                                       reason='threadBusy',error='电脑正在执行这条任务，请等它完成后再发送')
            if scoped and not valid:
                return
            if scoped and ((slot, run) in self.active or (slot, run) in self.recent):
                return  # Never resubmit a repeated transport frame.
            if self.by_thread(tid) or (tid and self.root.text is not None and self.root.thread == tid):
                return await self.emit(slot, 'done', submission=run, threadId=tid, operation=op,
                                       reason='threadBusy', error='这条对话正在执行，可在其他对话中继续')
            if scoped:
                if self.acp and len(self.active) >= 8:
                    return await self.emit(slot, 'done', submission=run, threadId=tid, operation=op,
                                           reason='hostBusy', error='已有 8 个 Antigravity 任务，请等其中一个结束')
                row = self.root.threads.get(tid, {}) if isinstance(tid, str) else {}
                worker = self.new_worker(slot, run, row.get('project') or msg.get('project'))
                try:
                    if self.acp:
                        return await worker.phone(msg)
                    return await worker._phone(msg)
                finally:
                    if worker.text is None:
                        self.finish(worker)
        if op in ('stop', 'decision', 'answer') or (op == 'goal' and msg.get('action') in ('pause', 'clear')):
            worker = self.active.get((slot, run)) if valid else None
            if worker:
                if tid and tid != worker.thread:
                    return
                if self.acp:
                    return await worker.phone(msg)
                return await worker._phone(msg)
            if (scoped and (run is not None or op in ('stop', 'decision', 'answer'))) or self.by_thread(tid):
                if op == 'goal':
                    return await self.emit(slot, 'toolError', op=op, request=msg.get('request'), threadId=tid,
                                           message='该目标已变化或由其他手机执行，请重新查看')
                return
        if self.acp:
            return await self.root.phone(msg)
        return await self.root._phone(msg)


class Agent:
    def __init__(self, process, ws, shared=None, agy=None, backends=None, parent=None):
        self.proc, self.ws = process, ws
        self.shared = shared
        self.agy = agy
        self.backends = list(backends or (['codex','antigravity'] if agy else ['codex']))
        self.outbox = []
        self.attached = False
        self.parent = parent
        self.run_id = self.run_project = None
        if parent is None:
            self.routes = {}
            self.closing = {}
        else:
            self.closing = parent.closing
        self.cwd = str(Path.cwd())
        self.next_id = 0
        self.pending = {}
        self.threads = {}
        self.projects = {}
        self.pages = {}
        self.watches = {}
        self.watch_calls = {}
        self.async_calls = {}
        self.session_paths = parent.session_paths if parent else {}
        self.loading = False
        self.queue = {}
        self.list_slot = self.owner = "usb"
        self.models = {}
        self.default_model = None
        self.approvals = {}
        self.questions = {}
        self.capabilities = dict(projects=True,compact=True,plan=True,goal=True,skills=True,multiImage=True,steer=True)
        self.feature_cursors = set()
        self.tool_requests = {}
        self.steer_requests = {}
        self.steer_results = {}
        self.creating = set()
        self.operation = None
        self.goal = self.goal_params = self.auto_timer = None
        self.waiting_turn = False
        self.skill_inputs = []
        self.gpt_query = None
        self.last = None
        self.text = self.thread = self.turn = self.images = None
        self.stop_requested = False
        if parent is None:
            self.pool = TaskPool(self)
            self.agy_pool = TaskPool(self, acp=True) if agy and hasattr(agy, 'capabilities') else None
        else:
            self.pool = parent.pool

    def write(self, **msg):
        if self.parent:
            return self.parent.write(**msg)
        data=json.dumps(msg)
        if self.shared:
            self.outbox.append(data)
        else:
            self.proc.stdin.write((data + '\n').encode())

    async def flush(self):
        if self.parent:
            return await self.parent.flush()
        while self.outbox:
            await self.shared.send(self.outbox.pop(0))

    def call(self, method, **params):
        root = self.parent or self
        root.next_id += 1
        rid = root.next_id
        self.pending[rid] = method
        if self.parent:
            root.routes[rid] = self
        self.write(id=rid, method=method, params=params)
        return rid

    async def send(self, kind, **fields):
        if self.parent:
            fields.setdefault('threadId', self.thread)
            fields['submission'] = self.run_id
        await self.ws.send(json.dumps(dict(type=kind, _phone=source.get(), backend='codex', **fields),ensure_ascii=False))

    def sync_busy(self):
        if not os.environ.get("AGENT_TOKEN"):
            return
        if self.parent:
            return self.parent.sync_busy()
        if (self.text is not None or self.creating or self.pool.active or
                (self.gpt_query and not self.gpt_query.done()) or
                (self.agy is not None and self.agy.busy) or (self.agy_pool and self.agy_pool.active)):
            BUSY.touch()
        else:
            BUSY.unlink(missing_ok=True)

    async def done(self, error='', reason='', duration=None):
        self.cancel_auto_timer()
        self.waiting_turn=False
        if self.attached:
            if self.proc and not self.shared:
                self.closing[self.thread]=asyncio.Event()
            self.call('thread/unsubscribe',threadId=self.thread)
            self.attached=False
        timing=dict(turnId=self.turn,durationMs=duration)
        if self.last is not None:
            self.last.update(timing)
            self.last['error'] = error
            self.last['reason'] = reason
        operation=self.operation
        self.text = self.turn = self.images = self.operation = None
        self.goal = self.goal_params = None
        self.skill_inputs=[]
        if self.parent:
            self.pool.finish(self)
        else:
            self.sync_busy()
        self.approvals.clear()
        self.questions.clear()
        self.stop_requested = False
        await self.send('done',error=error,reason=reason,operation=operation,**timing)

    def desktop_projects(self):
        state=desktop_state()
        mapping={old:new for group in state.get('app-server-project-id-by-legacy-project-id-by-host',{}).values()
                 for old,new in group.items() if new in self.projects}
        for pid,p in state.get('local-projects',{}).items():
            if p.get('rootPaths') and pid not in mapping and pid not in self.projects:
                self.projects[pid]=dict(id=pid,name=p['name'],cwd=p['rootPaths'][0])
        order=[mapping.get(pid,pid) for pid in state.get('project-order',[])]
        self.projects=dict(sorted(self.projects.items(),key=lambda pair:order.index(pair[0]) if pair[0] in order else len(order)))
        self.assignment={tid:mapping.get(a['projectId'],a['projectId'])
                         for tid,a in state.get('thread-project-assignments',{}).items()
                         if a.get('projectKind')=='local' and a.get('projectId')}
        self.unassigned=set(state.get('projectless-thread-ids',[]))
        meta=Path.home()/'.config/org.nexus/ssh-projects.json'
        if meta.is_file():
            data=json.loads(meta.read_text(encoding='utf8'))
            self.projects.update({p['id']:p for p in data['projects']})
            self.assignment.update(data['assignments'])

    def catalog_page(self,cursor=None):
        self.call('thread/list',cursor=cursor,limit=50,archived=False,
                  sortKey='updated_at',modelProviders=[])

    def describe(self,t):
        tid,cwd=t['id'],t['cwd']
        if t.get('path'):self.session_paths[tid]=t['path']
        pid=t.get('projectId') or self.assignment.get(tid)
        if pid not in self.projects:
            pid=None
            if tid not in self.unassigned:
                matches=[p for p in self.projects.values() if Path(cwd).is_relative_to(Path(p['cwd']))]
                if matches:
                    pid=max(matches,key=lambda p:len(p['cwd']))['id']
        return dict(id=tid,title=(t.get('name') or t.get('preview') or '未命名会话')[:120],
                    cwd=cwd,project=pid,model=t.get('model'),effort=t.get('reasoningEffort'),archived=False,
                    updatedAt=t.get('updatedAt') or t.get('createdAt') or 0)

    def forget_desktop(self,tid):
        watch=self.watches.pop(tid,None)
        if not watch:return
        watch['timer'].cancel()
        if watch['attached'] and not self.pool.by_thread(tid) and not (self.text is not None and self.thread==tid):
            self.call('thread/unsubscribe',threadId=tid)

    async def expire_desktop(self,tid,watch):
        if self.watches.get(tid) is watch:
            self.forget_desktop(tid)
            await self.flush()

    async def desktop_state(self,tid,watch):
        source.set(watch['owner'])
        await self.send('desktopState',threadId=tid,turnId=watch['turn'],steps=watch['steps'],
                        questions=[dict(id=k,questions=v) for k,v in watch['questions'].items()],
                        connected=watch['ready'])

    async def observe(self,tid,turn,steps):
        # A short subscription only while a paired phone polls this desktop
        # conversation. Never take over a submission started by another phone.
        slot=source.get()
        watch=self.watches.get(tid)
        active=turn and turn.get('status')=='inProgress'
        if watch and (not active or turn['id']!=watch['turn']):
            self.forget_desktop(tid)
            watch=None
        if not active or self.pool.by_thread(tid) or (self.thread==tid and self.text is not None):
            return await self.send('desktopState',threadId=tid)
        if watch and slot!=watch['owner']:
            return await self.send('desktopState',threadId=tid,turnId=turn['id'],steps=watch['steps'],other=True)
        if not watch:
            watch=dict(owner=slot,turn=turn['id'],steps=steps,live_plan=False,questions={},ready=False,attached=False,
                       answered=set(),pending=set())
            self.watches[tid]=watch
            if self.shared:
                # Resume with no configuration overrides to replay outstanding
                # server requests and receive live plan notifications.
                rid=self.call('thread/resume',threadId=tid,excludeTurns=True)
                self.watch_calls[rid]=(tid,watch,None)
                watch['attached']=True
        else:
            watch['timer'].cancel()
            if steps and not watch['live_plan']:watch['steps']=steps
        loop=asyncio.get_running_loop()
        watch['timer']=loop.call_later(20,lambda:asyncio.create_task(self.expire_desktop(tid,watch)))
        watch['answered'].update(answered_ids(turn['items']))
        for item in turn['items']:
            qs=async_questions(item)
            if qs:watch['questions']['async:'+item['id']]=qs
        for k,qs in list(watch['questions'].items()):
            if qs[0]['id'] in watch['answered']:del watch['questions'][k]
        await self.desktop_state(tid,watch)

    async def desktop_event(self,msg,watch):
        p=msg['params']
        tid=p['threadId']
        method=msg['method']
        if (p.get('turnId') or p.get('turn',{}).get('id',watch['turn']))!=watch['turn']:return
        if method=='item/tool/requestUserInput' and p.get('questions') and 'id' in msg:
            watch['questions'][msg['id']]=p['questions']
        elif method=='serverRequest/resolved':
            watch['questions'].pop(p.get('requestId'),None)
        elif method=='turn/plan/updated':
            watch['steps']=plan_steps(p.get('plan'))
            watch['live_plan']=True
        elif method=='turn/completed':
            self.forget_desktop(tid)
            source.set(watch['owner'])
            return await self.send('desktopState',threadId=tid)
        elif method=='item/completed':
            item=p['item']
            qs=async_questions(item)
            if qs and qs[0]['id'] not in watch['answered']:
                watch['questions']['async:'+item['id']]=qs
            elif item['type']=='userMessage':
                watch['answered'].update(answered_ids([item]))
                for k,qs in list(watch['questions'].items()):
                    if qs[0]['id'] in watch['answered']:del watch['questions'][k]
            else:return
        else:return
        await self.desktop_state(tid,watch)

    async def desktop_answer(self,msg):
        tid,key=msg.get('threadId'),msg.get('id')
        watch=self.watches.get(tid) if isinstance(tid,str) else None
        answers=msg.get('answers')
        if (not watch or not watch['ready'] or watch['owner']!=source.get() or self.pool.by_thread(tid)
                or (self.thread==tid and self.text is not None)
                or msg.get('turnId')!=watch['turn'] or not isinstance(key,(str,int))
                or key not in watch['questions'] or key in watch['pending']
                or not valid_answers(watch['questions'][key],answers)):
            return await self.send('toolError',threadId=tid,message='问题已变化或连接不可用，请刷新后确认')
        qs=watch['questions'][key]
        if str(key).startswith('async:'):
            watch['pending'].add(key)
            rid=self.call('turn/steer',threadId=tid,expectedTurnId=watch['turn'],
                          input=[dict(type='text',text=reply_text(qs,answers),text_elements=[])])
            self.watch_calls[rid]=(tid,watch,key)
        else:
            self.write(id=key,result=dict(answers={q['id']:dict(answers=[x]) for q,x in zip(qs,answers)}))
            del watch['questions'][key]
            await self.desktop_state(tid,watch)

    async def watch_result(self,msg):
        tid,watch,key=self.watch_calls.pop(msg['id'])
        if self.watches.get(tid) is not watch:return
        result=msg.get('result') or {}
        source.set(watch['owner'])
        if key is None:
            watch['ready']='error' not in msg and result.get('thread',{}).get('status',{}).get('type')=='active'
        else:
            watch['pending'].discard(key)
            if result.get('turnId')==watch['turn']:
                for q in watch['questions'].pop(key,[]):watch['answered'].add(q['id'])
            else:await self.send('toolError',threadId=tid,message='回答未送达，请检查电脑上的任务状态')
        await self.desktop_state(tid,watch)

    async def history(self,query,result,watch=False):
        tid,cursor,version=query
        rows=[]
        root=self.threads.get(tid,{}).get('cwd')
        latest=next(iter(result['data']),None)
        media,plans={},{}
        if (latest and latest.get('status')=='inProgress' or
                any(i['type']=='imageView' for t in result['data'] for i in t['items'])):
            media,plans=await asyncio.to_thread(saved_media,self.session_paths.get(tid),tid)
        if watch and not cursor:
            await self.observe(tid,latest,plans.get(latest['id'],[]) if latest else [])
        for turn in reversed(result['data']):
            start=len(rows)
            for item in turn['items']:
                if item['type'] in ('agentMessage','plan'):
                    role,text=('plan' if item['type']=='plan' else 'assistant'),item.get('text','')
                elif item['type']=='userMessage':
                    text,skills,images=user_input(item,self.threads.get(tid,{}).get("cwd"))
                    replies=read_reply(text)
                    if replies:text='\n'.join(r['question']+' '+r['answer'] for r in replies)
                    if text or skills or images:
                        row=dict(role='user',text=text,skills=skills,turn=turn['id'])
                        if images:row['_images']=images
                        rows.append(row)
                    continue
                else:
                    running=turn.get("status")=="inProgress" and (item.get("status")=="inProgress" or
                        (item is turn["items"][-1] and not item.get("completedAtMs")))
                    event=activity(item,self.threads.get(tid,{}).get("cwd"),running)
                    if event and event['kind']=='imageView':
                        data=media.get((turn['id'],item['id']))
                        if data:event.update(preview=data,running=False)
                    if event:rows.append(dict(role="activity",event=event,turn=turn["id"],text=""))
                    continue
                qs=async_questions(item)
                if qs:text='\n'.join(q['question'] for q in qs)
                if text:
                    row=dict(role=role,text=text,turn=turn['id'],phase=item.get('phase'))
                    if '![' in text:
                        pictures=await asyncio.to_thread(message_images,text,root)
                        if pictures:row['events']=pictures
                    if qs and turn is latest and not cursor and turn.get('status')=='completed':
                        seen=answered_ids(turn['items'])
                        if not any(q['id'] in seen for q in qs):row['followUp']=qs
                    rows.append(row)
            # Only a successful turn with an actual conclusion may hide progress.
            if turn.get('status')=='completed' and len(rows)>start:
                last=rows[-1]
                if last['role'] in ('assistant','plan') and last.get('phase')!='commentary':
                    last.update(completed=True,durationMs=turn_duration(turn))
        # Bound previews separately from the original user attachments.
        remaining=1440000
        # Prefer pictures in the reply over intermediate tool previews.
        for row in reversed(rows):
            if 'events' in row:
                kept=[]
                for event in row['events']:
                    size=len(event['preview'])
                    if size<=remaining:
                        kept.append(event)
                        remaining-=size
                row['events']=kept
        for row in reversed(rows):
            event=row.get('event',{})
            if event.get('preview'):
                if len(event['preview'])>remaining:event.pop('preview')
                else:remaining-=len(event['preview'])
        if any('_images' in row for row in rows):
            await asyncio.to_thread(prepare_history_images, rows)
        # Split unusually large answers below the relay frame limit.
        packet=json.dumps(rows,ensure_ascii=False)
        digest=hashlib.sha256(packet.encode()).hexdigest()
        if version==digest:
            return await self.send('unchanged',threadId=tid)
        for i in range(0,len(packet),60000):
            await self.send('history',threadId=tid,version=digest,chunk=packet[i:i+60000],
                            first=i==0,more=i+60000<len(packet),cursor=result.get('nextCursor'),older=bool(cursor))

    async def download(self,msg):
        async def emit(slot,kind,**fields):
            await self.ws.send(json.dumps(dict(type=kind,_phone=slot,**fields),ensure_ascii=False))
        await send_file(emit,source.get(),self.threads,msg,backend='codex')

    def workspace(self,msg):
        tid,project=msg.get('threadId'),msg.get('project')
        if tid:
            thread=self.threads.get(tid) if isinstance(tid,str) else None
            if not thread or thread.get('archived'):
                raise ValueError('请重新选择当前工作区的任务')
            cwd=thread['cwd']
        elif project:
            if not isinstance(project,str) or project not in self.projects:
                raise ValueError('请重新选择项目')
            cwd=self.projects[project]['cwd']
        else:
            cwd=self.cwd
        if not Path(cwd).is_dir():
            raise ValueError('原项目目录已不存在，仍可查看历史')
        return cwd

    async def tool_error(self,msg,message):
        await self.send('toolError',op=msg.get('op'),request=msg.get('request'),
                        threadId=msg.get('threadId'),message=message)

    async def project_request(self,msg):
        request=msg.get('request')
        try:
            if msg['op']=='folders':
                folders=await asyncio.to_thread(browse_folders,self.cwd,msg)
                return await self.send('folders',request=request,**folders)
            if not self.capabilities['projects']:
                return await self.tool_error(msg,'请先更新主机上的 Codex')
            path,created=prepare_project(self.cwd,msg)
        except ValueError as exc:
            return await self.tool_error(msg,str(exc))
        except (RuntimeError,OSError):
            return await self.tool_error(msg,'无法访问此位置，请检查主机目录及权限')
        if path in self.creating:
            return await self.tool_error(msg,'正在创建此项目，请稍候')
        existing=next((p for p in self.projects.values() if Path(p['cwd'])==path),None)
        if existing:
            return await self.send('projectCreated',request=request,project=dict(id=existing['id'],name=existing['name']))
        self.creating.add(path)
        self.sync_busy()
        rid=self.call('project/create',name=path.name,roots=[dict(path=str(path))],idempotencyKey=secrets.token_hex(16))
        self.tool_requests[rid]=(source.get(),msg,(path,created))

    async def read_skills(self,msg):
        try:
            cwd=self.workspace(msg)
        except ValueError as exc:
            return await self.tool_error(msg,str(exc))
        rid=self.call('skills/list',cwds=[cwd],forceReload=msg.get('force') is True)
        self.tool_requests[rid]=(source.get(),msg,cwd)

    async def goal_request(self,msg):
        tid,action=msg.get('threadId'),msg.get('action')
        if not isinstance(tid,str) or tid not in self.threads:
            return await self.tool_error(msg,'请重新选择会话')
        if action=='get':
            rid=self.call('thread/goal/get',threadId=tid)
        elif self.text is not None and (self.owner!=source.get() or self.thread!=tid or self.operation!='goal'):
            return await self.tool_error(msg,'其他任务正在执行，请稍后重试')
        elif action=='pause':
            rid=self.call('thread/goal/set',threadId=tid,origin='user',status='paused')
        elif action=='clear' and self.text is None:
            rid=self.call('thread/goal/clear',threadId=tid,origin='user')
        else:
            return await self.tool_error(msg,'请先暂停目标并等待本轮结束')
        self.tool_requests[rid]=(source.get(),msg,None)

    async def tool_result(self,rid,msg):
        slot,req,context=self.tool_requests.pop(rid)
        source.set(slot)
        op,request=req['op'],req.get('request')
        result=msg.get('result') or {}
        if op=='createProject':
            path,created=context
            self.creating.discard(path)
            self.sync_busy()
            project=result.get('project')
            if not project or not project.get('id'):
                if 'error' in msg:rollback_folder(path,created)
                return await self.tool_error(req,'Codex 无法登记项目，请检查主机版本及权限')
            pid=project['id']
            row=dict(id=pid,name=project['name'],cwd=str(path),native=True)
            self.projects[pid]=row
            if self.loading:self.new_projects[pid]=row
            return await self.send('projectCreated',request=request,project=dict(id=pid,name=row['name']))
        if op=='skills':
            if 'error' in msg:
                return await self.tool_error(req,'读取 Skill 失败，请刷新或更新主机上的 Codex')
            catalog=skill_catalog(result,context)
            rows=[item[0] for item in catalog.values()]
            for i in range(0,len(rows) or 1,80):
                await self.send('skills',request=request,skills=rows[i:i+80],more=i+80<len(rows))
            return
        if 'error' in msg:
            return await self.tool_error(req,'目标操作失败，请检查主机是否支持目标模式')
        tid=req['threadId']
        goal=result.get('goal')
        active=tid==self.thread and self.operation=='goal' and self.owner==slot
        if active and req['action']!='get':
            self.goal=goal
            self.last['goal']=goal
        await self.send('goal',request=request,threadId=tid,goal=goal)
        if active and req['action']=='pause' and self.waiting_turn and not self.turn:
            await self.done()

    def cancel_auto_timer(self):
        if self.auto_timer:
            self.auto_timer.cancel()
            self.auto_timer=None

    def wait_for_turn(self):
        # Compact and goals have no turn id in the RPC response. Codex starts a
        # native turn and may start further goal turns without another phone send.
        self.cancel_auto_timer()
        self.waiting_turn=True
        self.turn=None
        self.auto_timer=asyncio.create_task(self.wait_for_start())

    async def wait_for_start(self):
        await asyncio.sleep(12)
        if self.waiting_turn:
            self.auto_timer=None
            await self.done('主机未返回执行状态，请刷新会话确认后再试')
            await self.flush()

    def begin_thread(self):
        tid=self.thread
        options=dict(cwd=self.workdir)
        if self.operation!='compact':
            options.update(sandbox='workspace-write',approvalPolicy='on-request')
            if self.request_model:options['model']=self.request_model
        if tid and self.fork:
            self.call('thread/fork',threadId=tid,excludeTurns=True,deferGoalContinuation=True,**options)
        elif tid:
            if self.shared and self.request_model:
                self.turn_options['model']=self.request_model
            self.call('thread/resume',threadId=tid,excludeTurns=True,**options)
        else:
            if self.native_project:
                options['projectId']=self.native_project
            self.call('thread/start',**options)

    async def steer(self,request,text):
        if request in self.steer_results:
            accepted=self.steer_results[request]
            if accepted is not None:
                await self.send('steerResult',request=request,accepted=accepted)
            return
        if (not self.turn or self.operation!='send' or self.stop_requested or self.questions or self.approvals
                or not isinstance(text,str) or not text.strip() or len(text)>32000
                or self.steer_requests or len(self.steer_results)>=64):
            return await self.send('steerResult',request=request,accepted=False)
        self.steer_results[request]=None
        rid=self.call('turn/steer',threadId=self.thread,expectedTurnId=self.turn,
                      input=[dict(type='text',text=text,text_elements=[])])
        self.steer_requests[rid]=(request,self.turn)

    async def start_task(self,msg):
        op=msg['op']
        if self.text is not None:
            return await self.send('done',operation=op,reason='hostBusy',error='主机正在处理其他任务，请稍后重试')
        # Validate before changing ownership or the reconnect snapshot.
        async def reject(error):
            await self.send('done',operation=op,error=error,reason='invalidTask')
        tid=msg.get('threadId') or None
        project=msg.get('project') if not tid else None
        try:
            cwd=self.workspace(msg)
        except ValueError as exc:
            return await reject(str(exc))
        text,images,skills,mode,goal_params='',[],[],None,None
        if op=='compact':
            if not tid:return await reject('请先打开有历史的会话')
        elif op=='goal':
            if not self.capabilities['goal']:
                return await reject('主机未启用目标模式')
            goal_params=dict(origin='user',status='active')
            budget=msg.get('tokenBudget')
            if budget is not None:
                if type(budget)!=int or not 1<=budget<=2147483647:
                    return await reject('Token 预算应为正整数')
                goal_params['tokenBudget']=budget
            if msg.get('action')=='start':
                text=msg.get('objective')
                if not isinstance(text,str) or not text.strip() or len(text)>4000:
                    return await reject('请输入 1 至 4000 字的目标')
                goal_params['objective']=text.strip()
            elif msg.get('action')!='resume' or not tid:
                return await reject('请先设置目标')
        else:
            text,image=msg.get('text',''),msg.get('image')
            mode=msg.get('mode')
            skills=msg.get('skillIds',[])
            if mode not in (None,'plan','default') or (mode=='plan' and not self.capabilities['plan']):
                return await reject('当前主机不支持此模式')
            if (not isinstance(skills,list) or len(skills)>6 or
                    any(not isinstance(k,str) or len(k)!=24 for k in skills) or len(set(skills))!=len(skills)):
                return await reject('请重新选择 Skill')
            try:
                images=image_inputs(image)
            except ValueError as exc:
                return await reject(str(exc))
            if not isinstance(text,str) or (not text.strip() and not image and not skills) or len(text)>32000:
                return await reject('任务内容无效或过长')
        model=msg.get('model') if op!='compact' else None
        effort=msg.get('effort') if op!='compact' else None
        if model and (not isinstance(model,str) or model not in self.models):
            return await reject('此主机不支持所选模型')
        effective=model or self.threads.get(tid,{}).get('model') or self.default_model
        if (effort and not model and effective not in self.models and
                effort in self.models.get(self.default_model,[])):
            # A host can use a configured model absent from model/list. Do not
            # apply the catalog default's effort to an unknown session model.
            effort=None
        if effort and effort not in self.models.get(effective,[]):
            return await reject('所选模型不支持该思考强度')
        self.owner=source.get()
        self.operation=op
        self.resume_attempts=0
        self.text,self.images,self.thread,self.workdir=text,images,tid,cwd
        self.fork=op=='send' and msg.get('fork') is True
        self.native_project=project if project and self.projects[project].get('native') else None
        self.mode,self.request_model,self.skill_ids,self.goal_params=mode,model,skills,goal_params
        self.turn_options={'effort':effort} if effort else {}
        self.last=dict(text=text,answer='',error='',events=[],operation=op,mode=mode)
        if type(msg.get('submission')) is int:
            self.last['submission']=msg['submission']
        self.sync_busy()
        if skills:
            self.call('skills/list',cwds=[cwd],forceReload=True)
        else:
            self.begin_thread()

    def catalog_pending(self):
        # Never send a first catalog with provisional mode/goal capabilities.
        return self.loading or any(m in ('experimentalFeature/list','collaborationMode/list')
                                   for m in self.pending.values())

    async def refresh_gpt(self, request):
        reply=await asyncio.to_thread(query_gpt_once)
        await self.send("gptQuotaRefreshed",request=request,**reply)

    async def phone(self, msg):
        await self.pool.phone(msg)

    async def _phone(self, msg):
        slot=msg.get('_phone','usb')
        source.set(slot)
        op = msg.get('op')
        if op=='desktopAnswer':
            return await self.desktop_answer(msg)
        if op=='refreshGptQuota':
            request=msg.get('request')
            if type(request) is not int or not 0 < request < 2**53 or msg.get('confirmed') is not True:
                return
            if not can_refresh_gpt():
                return await self.send('gptQuotaRefreshed',request=request,result='unavailable')
            if self.gpt_query and not self.gpt_query.done():
                return await self.send('gptQuotaRefreshed',request=request,result='busy')
            # Each task inherits the initiating phone's context. Do not block
            # incoming approvals, stop requests or other devices on a slow query.
            self.gpt_query=asyncio.create_task(self.refresh_gpt(request))
            self.sync_busy()
            self.gpt_query.add_done_callback(lambda _: self.sync_busy())
            return
        # The private server unloads immediately on unsubscribe. A goal write
        # during teardown can otherwise fail after the DB mutation has begun.
        tid=msg.get('threadId')
        if isinstance(tid,str) and tid in self.closing and op in ('send','compact','goal'):
            try:
                await asyncio.wait_for(self.closing[tid].wait(),.6)
            except asyncio.TimeoutError:
                self.closing.pop(tid,None)
        if op in ('stop','decision','answer') and slot!=self.owner:
            return
        if op in ('folders','createProject'):
            return await self.project_request(msg)
        if op=='skills':
            return await self.read_skills(msg)
        if op=='goal' and msg.get('action') not in ('start','resume'):
            return await self.goal_request(msg)
        if op in ('send','compact','goal'):
            return await self.start_task(msg)
        if op == 'ping':
            await self.send('pong')
        elif op == 'list':
            if self.catalog_pending():
                self.queue[slot]=msg
            else:
                self.list_slot=slot
                self.loading=True
                self.version=msg.get('version')
                self.new_projects={}
                self.rows={}
                if not self.version:
                    self.new_models={}
                    self.default_model=None
                    return self.call('model/list')
                self.call('project/list',limit=100)
        elif op == 'download':
            await self.download(msg)
        elif op == 'history':
            tid=msg.get('threadId')
            if not isinstance(tid,str) or tid not in self.threads:
                return await self.send('historyError',threadId=tid,message='会话不在此主机，请刷新')
            cursor=msg.get('cursor')
            rid=self.call('thread/turns/list',threadId=tid,itemsView='full',limit=5,
                          sortDirection='desc',cursor=cursor)
            self.pages[rid]=(slot,tid,cursor,msg.get('version'),msg.get('watch') is True)
        elif op=='answer':
            rid=msg.get('id')
            if not isinstance(rid,(int,str)) or rid not in self.questions or msg.get('threadId')!=self.thread:
                return
            questions=self.questions[rid]
            answers=msg.get('answers')
            if not valid_answers(questions,answers):
                return await self.tool_error(msg,'请回答所有问题')
            if str(rid).startswith('async:'):
                if rid in self.async_calls.values():return
                call=self.call('turn/steer',threadId=self.thread,expectedTurnId=self.turn,
                               input=[dict(type='text',text=reply_text(questions,answers),text_elements=[])])
                self.async_calls[call]=rid
                return
            del self.questions[rid]
            self.write(id=rid,result=dict(answers={q['id']:dict(answers=[x]) for q,x in zip(questions,answers)}))
            await self.send('resolved',id=rid,threadId=self.thread)
        elif op == 'decision' and isinstance(msg.get('id'),(int,str)) and msg['id'] in self.approvals:
            del self.approvals[msg['id']]
            self.write(id=msg['id'],result={'decision':'accept' if msg.get('allow') is True else 'decline'})
        elif op == 'stop' and self.text is not None:
            self.stop_requested = True
            if self.operation=='goal' and self.thread and (self.goal or self.waiting_turn):
                await self.goal_request(dict(op='goal',action='pause',threadId=self.thread))
            if self.turn:
                self.call('turn/interrupt',threadId=self.thread,turnId=self.turn)

    async def codex(self,msg):
        # JSON-RPC ids are global on this connection. Server requests can
        # reuse a client id, so notifications and approvals route by thread.
        if 'method' not in msg:
            if msg.get('id') in self.watch_calls:return await self.watch_result(msg)
            worker=self.routes.pop(msg.get('id'),None)
        else:
            params=msg.get('params') or {}
            tid=params.get('threadId')
            worker=self.pool.by_thread(tid)
            if not worker and tid in self.watches and not (self.thread==tid and self.text is not None):
                return await self.desktop_event(msg,self.watches[tid])
        if worker:
            source.set(worker.owner)
            return await worker.handle_codex(msg)
        method=self.pending.get(msg.get("id")) if "method" not in msg else None
        source.set(self.list_slot if method in ("model/list","project/list","thread/list") else self.owner)
        await self.handle_codex(msg)
        if self.queue and not self.catalog_pending():
            await self.phone(self.queue.pop(next(iter(self.queue))))

    async def thread_ready(self,name,result):
        thread=result['thread']
        self.thread=thread['id']
        if thread.get('path'):self.session_paths[self.thread]=thread['path']
        self.attached=True
        if thread.get('status',{}).get('type')=='active':
            return await self.done('桌面端还在执行任务，请结束后重试。','threadBusy')
        if self.skill_inputs and Path(result.get('cwd') or self.workdir)!=Path(self.workdir):
            return await self.done('会话目录已改变，请重新选择 Skill','invalidTask')
        model=self.request_model or result.get('model') or self.default_model
        if not self.request_model and model not in self.models:
            self.turn_options.pop('effort',None)
        self.threads[self.thread]={**self.threads.get(self.thread,{}),
            'cwd':self.workdir,'archived':False,'id':self.thread,'model':model}
        row=self.threads[self.thread]
        row.setdefault('project',self.run_project or self.native_project)
        row.setdefault('title',(self.text or '新任务')[:120])
        row.setdefault('updatedAt',thread.get('updatedAt') or 0)
        current=(result.get('collaborationMode') or {}).get('mode')
        mode='default' if self.operation=='goal' else self.mode
        if mode:
            if not model:
                return await self.done('主机没有返回可用模型，请重新选择','invalidTask')
            settings=dict(model=model,reasoning_effort=self.turn_options.get('effort') or result.get('reasoningEffort'),
                          developer_instructions=None)
            self.turn_options['collaborationMode']=dict(mode=mode,settings=settings)
        self.last['mode']=mode or current
        await self.send('thread',id=self.thread,forked=name=='thread/fork',mode=mode or current,
                        model=model,effort=self.turn_options.get('effort') or result.get('reasoningEffort'))
        if self.stop_requested:
            return await self.done('已停止')
        if self.operation=='compact':
            return self.call('thread/compact/start',threadId=self.thread)
        if self.operation=='goal':
            # Codex suspends automatic goal turns in Plan mode.
            if current=='plan' or self.request_model or self.turn_options.get('effort'):
                return self.call('thread/settings/update',threadId=self.thread,
                                 collaborationMode=self.turn_options['collaborationMode'])
            return self.call('thread/goal/set',threadId=self.thread,**self.goal_params)
        inputs=[dict(type='text',text=self.text,text_elements=[])] if self.text else []
        inputs.extend(self.skill_inputs)
        inputs.extend(dict(type='image',url=image) for image in self.images or [])
        self.images=None
        self.call('turn/start',threadId=self.thread,**self.turn_options,input=inputs)

    async def update_goal(self,goal):
        if goal==self.goal:return
        self.goal=goal
        self.last['goal']=goal
        await self.send('goal',threadId=self.thread,goal=goal)

    def record_answer(self, item_id, delta, plan):
        # The reconnect snapshot joins message text. Retain the boundary of
        # the latest message using the same UTF-16 offsets as the WebView.
        last=self.last
        if last.get('answerId')!=item_id:
            last.update(answerId=item_id,answerStart=len(last['answer'].encode('utf-16-le'))//2,
                        phase=None,plan=plan)
        text=last['answer']+delta
        if len(text)>64000:
            shift=len(text[:-64000].encode('utf-16-le'))//2
            for event in last['events']:event['at']-=shift
            last['events']=[e for e in last['events'] if e['at']>=0]
            last['answerStart']=max(0,last.get('answerStart',0)-shift)
        last['answer']=text[-64000:]

    async def fill_preview(self,turn,item_id,last):
        tid=self.thread
        for delay in (.25,1.25):
            await asyncio.sleep(delay)
            if self.last is not last or self.thread!=tid:return
            media,_=await asyncio.to_thread(saved_media,self.session_paths.get(tid),tid)
            data=media.get((turn,item_id))
            if not data:continue
            event=next((e for e in last['events'] if e['id']==item_id),None)
            if not event:return
            event['preview']=data
            keep_preview(last['events'])
            if self.last is last and self.thread==tid and self.turn==turn:
                try:await self.send('activity',event={k:v for k,v in event.items() if k!='at'})
                except (OSError,websockets.ConnectionClosed):pass
            return

    async def handle_codex(self, msg):
        rid = msg.get('id')
        method = msg.get('method')
        p = msg.get('params',{})
        if method=='thread/closed' and p.get('threadId') in self.closing:
            self.closing.pop(p['threadId']).set()
            return
        if method and rid is not None:
            if self.shared and (not self.turn or p.get('threadId')!=self.thread or p.get('turnId')!=self.turn):
                return
            if (method=='item/tool/requestUserInput' and self.turn and p.get('threadId')==self.thread
                    and p.get('turnId')==self.turn and p.get('questions')):
                self.questions[rid]=p['questions']
                await self.send('question',id=rid,threadId=self.thread,questions=p['questions'])
            elif method in ('item/commandExecution/requestApproval','item/fileChange/requestApproval') and p.get('threadId')==self.thread and self.text is not None:
                title = p.get('command') or p.get('reason') or '允许修改项目文件？'
                self.approvals[rid] = str(title)
                await self.send('approval',id=rid,title=str(title))
            else:
                self.write(id=rid,error={'code':-32601,'message':'Unsupported request'})
            return
        if rid is not None:
            name = self.pending.pop(rid,None)
            result=msg.get('result') or {}
            if rid in self.async_calls:
                key=self.async_calls.pop(rid)
                if self.turn and result.get('turnId')==self.turn:
                    self.questions.pop(key,None)
                    return await self.send('resolved',id=key,threadId=self.thread)
                return await self.send('toolError',threadId=self.thread,message='回答未送达，请查看任务状态')
            if name=='turn/steer':
                request,turn=self.steer_requests.pop(rid)
                accepted='error' not in msg and result.get('turnId')==turn
                self.steer_results[request]=accepted
                if accepted and self.last is not None:
                    self.last.setdefault('steered',[]).append(request)
                return await self.send('steerResult',request=request,accepted=accepted)
            if rid in self.tool_requests:
                return await self.tool_result(rid,msg)
            if name in (None,'thread/unsubscribe','turn/interrupt'):
                return
            if name=='collaborationMode/list':
                self.capabilities['plan']=any(m.get('mode')=='plan' for m in result.get('data',[]))
                return
            if name=='experimentalFeature/list':
                # Older app-servers ignore 'names' and may put goals after
                # the first page. Respect an explicit disabled flag as well.
                goal=next((m for m in result.get('data',[]) if m.get('name')=='goals'),None)
                cursor=result.get('nextCursor')
                if goal is None and cursor and cursor not in self.feature_cursors:
                    self.feature_cursors.add(cursor)
                    return self.call('experimentalFeature/list',names=['goals'],cursor=cursor)
                self.capabilities['goal']=bool(goal and goal.get('enabled'))
                return
            if name=='model/list':
                for m in result.get('data',[]):
                    if m.get('hidden'):
                        continue
                    if m.get('isDefault'):
                        self.default_model=m['model']
                    self.new_models[m['model']]=[x['reasoningEffort'] for x in m['supportedReasoningEfforts']]
                if result.get('nextCursor'):
                    return self.call('model/list',cursor=result['nextCursor'])
                self.models=self.new_models
                await self.send('models',models=list(self.models),efforts=self.models,defaultModel=self.default_model)
                return self.call('project/list',limit=100)
            if name=='project/list':
                self.capabilities['projects']='error' not in msg
                for project in result.get('data',[]):
                    if project.get('roots'):
                        self.new_projects[project['id']]=dict(id=project['id'],name=project['name'],
                            cwd=project['roots'][0]['path'],native=True)
                if result.get('nextCursor'):
                    return self.call('project/list',limit=100,cursor=result['nextCursor'])
                self.projects=self.new_projects
                self.desktop_projects()
                return self.catalog_page()
            if name=='thread/turns/list':
                slot,*query=self.pages.pop(rid)
                source.set(slot)
                if 'error' in msg:
                    return await self.send('historyError',threadId=query[0],message='历史消息读取失败，请重试')
                return await self.history(query[:3],result,query[3])
            if 'error' in msg:
                # With unload_delay_secs=0 Codex may still be closing the previous
                # subscription. Only retry a rejected resume, never a submitted turn.
                if (name=='thread/resume' and 'retry thread/resume after the thread is closed'
                        in msg['error'].get('message','') and self.resume_attempts<3):
                    self.resume_attempts+=1
                    await asyncio.sleep(.08*self.resume_attempts)
                    if self.stop_requested:return await self.done('已停止')
                    return self.begin_thread()
                if name=='thread/resume' and 'already has an active writer' in msg['error'].get('message',''):
                    return await self.done('这条对话正被其他 Codex 窗口占用。请等窗口释放对话后重试，或在同一项目新建对话。','writerConflict')
                if name=='thread/fork':
                    return await self.done('无法创建分支，消息未发送。请稍后重试。','forkFailed')
                if name=='thread/list':
                    self.loading=False
                    return await self.send('catalogError',message='项目列表读取失败，请刷新')
                if name in ('thread/goal/set','thread/settings/update'):
                    return await self.done('目标未启动，请检查会话目标、预算与主机版本')
                if name=='thread/compact/start':
                    return await self.done('压缩未启动，请确认会话空闲且主机支持压缩')
                return await self.done('Codex 请求失败，请检查主机登录及权限','invalidTask')
            if name=='thread/list':
                for t in result['data']:
                    self.rows[t['id']]=self.describe(t)
                if result.get('nextCursor'):
                    return self.catalog_page(result['nextCursor'])
                self.loading=False
                # A catalog read can overlap a new, not yet persisted turn.
                for worker in [self,*self.pool.active.values()]:
                    if worker.text is not None and worker.thread in self.threads:
                        self.rows.setdefault(worker.thread,self.threads[worker.thread])
                self.threads.clear()
                self.threads.update(self.rows)
                projects=[dict(id=p['id'],name=p['name']) for p in self.projects.values()]
                rows=[{k:v for k,v in t.items() if k!='cwd'} for t in self.threads.values()]
                rows.sort(key=lambda t:t['updatedAt'],reverse=True)
                digest=hashlib.sha256(json.dumps([projects,rows,self.capabilities]).encode()).hexdigest()
                if self.version==digest:
                    return await self.send('unchanged')
                if not self.version:
                    await self.pool.snapshots(self.list_slot)
                for index in range(0,len(rows) or 1,50):
                    await self.send('list' if index==0 else 'catalog',device=os.getenv("NEXUS_DEVICE_NAME",sys.platform),
                                    backends=self.backends,capabilities=self.capabilities,
                                    imageInput=True,gptQuotaRefresh=can_refresh_gpt(),version=digest,projects=projects if not index else [],
                                    threads=rows[index:index+50],more=index+50<len(rows),
                                    threadId=self.thread if self.owner==self.list_slot else None,
                                    busy=self.text is not None and self.owner==self.list_slot,
                                    last=self.last if not index and not self.version and self.owner==self.list_slot else None,
                                    questions=[dict(id=k,questions=v) for k,v in self.questions.items() if self.owner==self.list_slot],
                                    approvals=[dict(id=k,title=v) for k,v in self.approvals.items() if self.owner==self.list_slot])
            elif name=='skills/list':
                catalog=skill_catalog(result,self.workdir)
                if any(key not in catalog for key in self.skill_ids):
                    return await self.done('Skill 已失效或不属于此项目，请重新选择','invalidTask')
                if self.stop_requested:
                    return await self.done('已停止')
                self.skill_inputs=[catalog[key][1] for key in self.skill_ids]
                self.last['skills']=[catalog[key][0] for key in self.skill_ids]
                self.begin_thread()
            elif name in ('thread/start','thread/resume','thread/fork'):
                return await self.thread_ready(name,result)
            elif name=='thread/settings/update':
                if self.stop_requested:
                    return await self.done('已停止')
                self.call('thread/goal/set',threadId=self.thread,**self.goal_params)
            elif name=='thread/goal/set':
                await self.update_goal(result.get('goal'))
                if not self.goal or self.goal['status']!='active':
                    return await self.done('目标未进入执行状态，请查看目标详情')
                self.wait_for_turn()
                if self.stop_requested:
                    await self.goal_request(dict(op='goal',action='pause',threadId=self.thread))
            elif name=='thread/compact/start':
                self.wait_for_turn()
            elif name=='turn/start':
                self.turn=result['turn']['id']
                if self.stop_requested:
                    self.call('turn/interrupt',threadId=self.thread,turnId=self.turn)
            return
        if p.get('threadId')!=self.thread or self.text is None:
            return
        if method in ('thread/goal/updated','thread/goal/cleared'):
            if p.get('turnId') and p['turnId']!=self.turn:return
            return await self.update_goal(p.get('goal'))
        if method=='serverRequest/resolved':
            key=p.get('requestId')
            if self.questions.pop(key,None) or self.approvals.pop(key,None):
                await self.send('resolved',id=key,threadId=self.thread)
            return
        if method=='turn/started' and self.waiting_turn:
            self.cancel_auto_timer()
            self.waiting_turn=False
            self.turn=p['turn']['id']
            if self.stop_requested:
                self.call('turn/interrupt',threadId=self.thread,turnId=self.turn)
            return
        if self.shared and (not self.turn or (p.get('turnId') or p.get('turn',{}).get('id'))!=self.turn):
            return
        if p.get('turnId') and p['turnId']!=self.turn:
            return
        if method in ('item/started','item/completed'):
            item=p['item']
            event=activity(item,self.workdir,method=='item/started')
            if method=='item/completed' and item['type']=='imageView' and event and not event.get('preview'):
                # The saved tool result can be flushed after item/completed.
                # Retry outside the RPC reader, without re-running the tool.
                root=self.parent or self
                task=asyncio.create_task(self.fill_preview(self.turn,item['id'],self.last))
                root.pool.readers.add(task)
                task.add_done_callback(root.pool.readers.discard)
            # Keep only lightweight metadata in the reconnect snapshot.
            events=self.last['events']
            prior=next((e for e in events if e['id']==item['id']),None)
            if event:
                if prior is None:
                    prior={'at':len(self.last['answer'].encode('utf-16-le'))//2}
                    events.append(prior)
                    del events[:-48]
                prior.update(event)
                keep_preview(events)
                await self.send('activity',event=event)
            elif item['type']=='reasoning':
                if prior:events.remove(prior)
                await self.send('activityEnd',id=item['id'])
            elif item['type'] in ('agentMessage','plan') and method=='item/completed':
                text=item.get('text','')[:60000]
                plan=item['type']=='plan'
                qs=async_questions(item)
                if qs:
                    key='async:'+item['id']
                    self.questions[key]=qs
                    await self.send('question',id=key,threadId=self.thread,questions=qs)
                    text='\n'.join(q['question'] for q in qs)
                pictures=await asyncio.to_thread(message_images,text,self.workdir) if '![' in text else []
                if self.last.get('answerId')!=item['id']:
                    self.record_answer(item['id'],text,plan)
                self.last['phase']=item.get('phase')
                if pictures:
                    # Keep previews across a reconnection without duplicating
                    # the base64 strings in the live WebSocket frame.
                    for pic in pictures:
                        self.last['events'].append(dict(pic,at=pic['at']+self.last.get('answerStart',0),
                                                       id=item['id']+'-'+pic['id']))
                    del self.last['events'][:-48]
                    keep_preview(self.last['events'])
                await self.send('messageEnd',id=item['id'],text=text,plan=plan,phase=item.get('phase'),
                                **(dict(previews=[pic['preview'] for pic in pictures],
                                        previewSources=[pic['src'] for pic in pictures]) if pictures else {}))
        elif method in ('item/agentMessage/delta','item/plan/delta'):
            self.record_answer(p.get('itemId'),p['delta'],method=='item/plan/delta')
            await self.send('delta',text=p['delta'],id=p.get('itemId'),plan=method=='item/plan/delta')
        elif method=='turn/plan/updated':
            self.last['steps']=plan_steps(p.get('plan'))
            await self.send('steps',steps=self.last['steps'])
        elif method=='turn/completed':
            if p['turn'].get('id')!=self.turn:return
            status=p['turn']['status']
            if (self.operation=='goal' and status=='completed' and not self.stop_requested and
                    self.goal and self.goal.get('status')=='active'):
                self.wait_for_turn()
                return
            await self.done('' if status=='completed' else '已停止' if status=='interrupted' else '任务失败，请检查主机',
                            duration=turn_duration(p['turn']))

    async def read_codex(self):
        while line:=await self.receive():
            await self.codex(json.loads(line))
            await self.flush()
        raise RuntimeError('Codex exited')

    async def receive(self):
        return await self.shared.recv() if self.shared else await self.proc.stdout.readline()

    async def read_phone(self):
        async for data in self.ws:
            msg=json.loads(data)
            backend=msg.get('backend')
            if backend=='antigravity':
                if self.agy:
                    if self.agy_pool:
                        await self.agy_pool.receive_acp(msg)
                    else:
                        await self.agy.phone(msg)
                else:
                    slot=msg.get('_phone','usb')
                    op=msg.get('op')
                    err=dict(type='done' if op=='send' else 'historyError' if op=='history' else 'catalogError',
                             _phone=slot,backend='antigravity',
                             **({'error':'Antigravity 未就绪'} if op=='send' else {'message':'Antigravity 未就绪'}))
                    if op=='history':err['threadId']=msg.get('threadId')
                    await self.ws.send(json.dumps(err,ensure_ascii=False))
                continue
            if not backend and msg.get('op')=='download' and self.agy and msg.get('threadId') not in self.threads and msg.get('threadId') in self.agy.threads:
                await self.agy.phone(msg)
                continue
            await self.phone(msg)
            await self.flush()

    async def run(self):
        self.call('initialize',capabilities={'experimentalApi':True},clientInfo={'name':'nexus_mobile','version':'0.1'})
        await self.flush()
        init=json.loads(await self.receive())
        if 'error' in init or init.get('id')!=1:
            raise RuntimeError('Codex initialization failed')
        self.pending.clear()
        self.write(method='initialized',params={})
        self.call('collaborationMode/list')
        self.call('experimentalFeature/list',names=['goals'])
        await self.flush()
        tasks=[asyncio.create_task(self.read_codex()),asyncio.create_task(self.read_phone())]
        try:
            done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            self.cancel_auto_timer()
            for watch in self.watches.values():watch['timer'].cancel()
            if self.gpt_query:tasks.append(self.gpt_query)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            await self.pool.close()
            if self.agy_pool:
                await self.agy_pool.close()

# Only used by a Nexus-owned app-server on the private network. The desktop's
# config file, shared app-server and unrelated providers remain untouched.
class ImageUpload:
    image = re.compile(rb'data:image/[A-Za-z0-9.+-]{1,32};base64,[A-Za-z0-9+/=]{8192,}(?=")')
    limit = 16 << 20

    @staticmethod
    def encode(data, known):
        import gzip, struct
        result = bytearray(hashlib.sha256(data).digest())
        def part(tag, value):
            if value:
                result.extend(struct.pack('>BI', tag, len(value)))
                result.extend(value)
        pos, keys = 0, set()
        for i, m in enumerate(ImageUpload.image.finditer(data)):
            if i == 128:
                break
            part(0, data[pos:m.start()])
            image = m.group()
            key = hashlib.sha256(image).digest()
            keys.add(key)
            if key in known:
                part(2, key)
            else:
                part(1, image)
            pos = m.end()
        part(0, data[pos:])
        return gzip.compress(result, compresslevel=2), keys

    def __init__(self, target, session, prefix):
        import http.client, http.server, threading
        self.target, self.session, self.prefix = target, session, prefix
        self.known = {}
        self.mutex = threading.Lock()
        route = '/' + secrets.token_urlsafe(24)
        bridge = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 180
            def log_message(self, *args): pass  # No URLs, content or credentials in logs.

            def handle_request(self):
                if (self.headers.get('Origin') or self.headers.get('Transfer-Encoding') or
                    not self.path.startswith(route+'/') or self.path[len(route):].split('?')[0]
                    not in ('/responses','/models','/chat/completions')):
                    return self.send_error(403)
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if size < 0 or size > 100*1024**2:
                        return self.send_error(413)
                    data = self.rfile.read(size)
                    if len(data) != size:
                        return
                    bridge.forward(self, prefix+self.path[len(route):], data)
                except (OSError, ValueError, http.client.HTTPException):
                    # Do not retry a request that may already have reached the model.
                    self.close_connection = True

            do_GET = do_POST = handle_request

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.url = 'http://127.0.0.1:'+str(self.server.server_port)+route
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def forward(self, handler, path, data):
        import http.client
        skip = {'host','content-length','transfer-encoding','connection','keep-alive','expect',
                'proxy-authorization','proxy-connection','upgrade','nexus-upload','nexus-image-result'}
        headers = {k.lower():v for k,v in handler.headers.items() if k.lower() not in skip}
        auth = headers.get('authorization','')
        pack = (handler.command=='POST' and path.split('?')[0] in ('/v1/responses','/responses')
                and auth and not headers.get('content-encoding') and 8192 <= len(data) <= self.limit)
        scope = hashlib.sha256(auth.encode('latin1')).digest()
        with self.mutex:
            known = self.known.get(scope,set())
        for attempt in range(2):
            body, dest = data, path
            if pack:
                body, keys = self.encode(data, known if not attempt else set())
                dest = '/nexus'+path
                headers['nexus-upload'] = self.session
            conn = http.client.HTTPConnection(*self.target, timeout=180)
            try:
                conn.request(handler.command,dest,body,headers)
                with conn.getresponse() as reply:
                    if pack and not attempt and reply.status==409 and reply.getheader('Nexus-Image-Result')=='miss':
                        continue
                    if pack and 200<=reply.status<300 and keys:
                        with self.mutex:
                            if len(self.known)>=16:
                                self.known.clear()
                            prior=self.known.get(scope,set())
                            self.known[scope]=keys if attempt or len(prior)>512 else prior|keys
                    handler.send_response_only(reply.status)
                    for k,v in reply.getheaders():
                        if k.lower() not in skip or k.lower()=='content-length':
                            handler.send_header(k,v)
                    handler.send_header('Connection','close')
                    handler.end_headers()
                    while chunk:=reply.read1(65536):
                        handler.wfile.write(chunk)
                    return
            finally:
                conn.close()

def private_upload(ws):
    """Opt in only when this specific private relay advertised support."""
    try:
        session = ws.response_headers.get('Nexus-Upload')
        if not session or not re.fullmatch('[A-Za-z0-9_-]{20,64}',session):
            return None
        import tomllib
        path=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))/'config.toml'
        cfg=tomllib.loads(path.read_text(encoding='utf-8'))
        name=cfg['model_provider']
        provider=cfg['model_providers'][name]
        url=provider['base_url'].rstrip('/')
        base=private_origin()
        endpoint=urlsplit(base)
        if endpoint.scheme!='http':return None
        if (not re.fullmatch('[a-zA-Z0-9_-]{1,64}',name) or url not in (base,base+'/v1')
                or provider.get('wire_api')!='responses' or provider.get('supports_websockets')
                or cfg.get('profile') or os.getenv('NEXUS_DISABLE_UPLOAD_CACHE')):
            return None
        client=ImageUpload((endpoint.hostname,endpoint.port or 80),session,url[len(base):])
        return client, 'model_providers.'+name+'.base_url='+json.dumps(client.url)
    except (ImportError,AttributeError,KeyError,ValueError,TypeError,OSError):
        return None

async def windows_shared():
    """Use Codex's own socket transport on Windows (Python lacks AF_UNIX)."""
    binary=shutil.which('codex.cmd')
    if not binary:raise OSError('Codex CLI unavailable')
    proc=await asyncio.create_subprocess_exec(binary,'app-server','proxy',
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
        env=child_env())
    client,bridge=socket.socketpair()
    bridge.setblocking(False)
    loop=asyncio.get_running_loop()
    async def read():
        try:
            while chunk:=await proc.stdout.read(65536):
                await loop.sock_sendall(bridge,chunk)
        finally:
            bridge.close()
    async def write():
        try:
            while chunk:=await loop.sock_recv(bridge,65536):
                proc.stdin.write(chunk)
                await proc.stdin.drain()
        finally:
            proc.stdin.close()
    tasks=[asyncio.create_task(read()),asyncio.create_task(write())]
    async def close():
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        client.close()
        bridge.close()
        proc.stdin.close()
        try:await asyncio.wait_for(proc.wait(),2)
        except asyncio.TimeoutError:
            if proc.returncode is None:proc.terminate()
            await proc.wait()
    try:
        ws=await websockets.connect('ws://localhost/',sock=client,max_size=96*1024*1024,open_timeout=4)
        return ws,close
    except BaseException:
        await close()
        raise


async def serve(ws):
    async def emit_to(slot, kind, **fields):
        await ws.send(json.dumps(dict(type=kind, _phone=slot, **fields), ensure_ascii=False))
    agy=None
    agent_ref=[None]
    if os.getenv('NEXUS_ENABLE_AGY')=='1' and await agy_available():
        def sync_busy():
            if agent_ref[0]:
                agent_ref[0].sync_busy()
        agy=AgyBackend(emit_to,cwd=str(Path.cwd()),safe_detail=safe_detail,
                       download_fn=lambda slot,threads,msg,backend=None: send_file(emit_to,slot,threads,msg,backend=backend),
                       on_busy=sync_busy)
    # Join the desktop's app-server when it exposes a local control socket.
    path=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))/'app-server-control/app-server-control.sock'
    if os.getenv('NEXUS_SHARE_CODEX')=='1' and (path.is_socket() or (os.name=='nt' and path.exists())):
        cleanup=None
        try:
            if os.name=='nt':
                shared,cleanup=await windows_shared()
            else:
                shared=await websockets.unix_connect(str(path),uri='ws://localhost/',max_size=96*1024*1024,open_timeout=3)
        except (OSError,asyncio.TimeoutError,websockets.exceptions.InvalidHandshake):
            pass
        else:
            print('Using shared Codex app-server',flush=True)
            try:
                agent=Agent(None,ws,shared,agy=agy)
                agent_ref[0]=agent
                return await agent.run()
            finally:
                if agy:await agy.close()
                if os.environ.get("AGENT_TOKEN"):BUSY.unlink(missing_ok=True)
                await shared.close()
                if cleanup:await cleanup()
    cmd=shutil.which('codex.cmd' if os.name=='nt' else 'codex')
    if not cmd:
        if agy:await agy.close()
        raise RuntimeError('Codex CLI missing from PATH')
    env=child_env()
    upload=private_upload(ws)
    try:
        proc=await asyncio.create_subprocess_exec(cmd,'app-server','-c','thread_unload_delay_secs=0',
                *(['-c',upload[1]] if upload else []),stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=96*1024*1024,env=env)
    except BaseException:
        if upload:await asyncio.to_thread(upload[0].close)
        raise
    async def diagnostics():
        # Frequent catalog reads repeat one warning pair for every stale desktop entry.
        async for line in proc.stderr:
            if b'stale rollout path' not in line and b'stale_db_path_retained' not in line:
                os.write(2,line)
    log=asyncio.create_task(diagnostics())
    try:
        agent=Agent(proc,ws,agy=agy)
        agent_ref[0]=agent
        await agent.run()
    finally:
        if agy:await agy.close()
        if os.environ.get("AGENT_TOKEN"):BUSY.unlink(missing_ok=True)
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(),5)
        except asyncio.TimeoutError:
            proc.terminate()
            await proc.wait()
        log.cancel()
        if upload:await asyncio.to_thread(upload[0].close)

class RelayConnect(websockets.connect):
    # websockets 12 otherwise reuses the authorization header on redirect.
    def handle_redirect(self, uri):
        raise websockets.exceptions.InvalidHandshake("Relay redirects are disabled")

async def main():
    BUSY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    import websockets.exceptions
    BUSY.unlink(missing_ok=True)
    token=os.environ['AGENT_TOKEN']
    if len(token)<43:raise ValueError("Use a strong, unique agent token")
    instance=secrets.token_urlsafe(24)
    roots=[]
    if '--local-relay' in sys.argv or os.getenv('NEXUS_PRIVATE_RELAY'):
        roots.append((private_origin(), 3))
    if os.getenv('NEXUS_RELAY_URL'):
        roots.append((origin(os.environ['NEXUS_RELAY_URL']), 8))
    if not roots:
        raise ValueError("Set NEXUS_RELAY_URL or use --local-relay")
    endpoints=[(f'ws{root[4:]}/ws?v=3&inst={instance}',timeout) for root,timeout in roots]
    delay=1
    while True:
        connected=False
        for endpoint,timeout in endpoints:
            try:
                headers={'Authorization':'Bearer '+token}
                if endpoint.startswith('ws://') and os.getenv('NEXUS_ENABLE_UPLOAD')=='1':
                    headers['Nexus-Upload']='images-v1'
                async with RelayConnect(endpoint,open_timeout=timeout,
                        extra_headers=headers,max_size=1<<20) as ws:
                    connected=True
                    delay=1
                    print('Connected to relay',flush=True)
                    await serve(ws)
                    break
            except websockets.exceptions.ConnectionClosed as exc:
                if exc.code==1008:
                    raise RuntimeError('This device credential is already connected') from exc
                if connected:
                    break
            except (OSError,asyncio.TimeoutError,websockets.exceptions.InvalidHandshake):
                if connected:
                    break
        await asyncio.sleep(delay)
        delay=min(delay*2,15)

if __name__=='__main__':
    asyncio.run(main())
