"""Antigravity CLI (`agy acp`) backend adapter for Nexus multi-backend hosts."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import io
from functools import lru_cache
import json
import os
from settings import child_env
from pathlib import Path
import re
import shutil
import socket
import tempfile
import time

from export_ssh_projects import browse_folders, prepare_project, project_folder, rollback_folder

BACKEND = "antigravity"
_AVAIL_CACHE = {"at": 0.0, "ok": False, "bin": None}
_BUILTIN_COMMANDS = {"goal", "compact", "plan", "usage", "schedule", "browser", "teamwork", "boost"}


def image_inputs(value):
    """Normalise legacy single images and ordered batches from the mobile client."""
    if value is None:
        return []
    images = value if isinstance(value, list) else [value]
    prefix = "data:image/jpeg;base64,"
    if not 1 <= len(images) <= 4:
        raise ValueError("每次最多发送 4 张图片")
    if not all(isinstance(img, str) and img.startswith(prefix) for img in images):
        raise ValueError("仅支持压缩后的 JPEG 图片")
    if sum(map(len, images)) > 720000:
        raise ValueError("图片总大小超出限制，请分批发送")
    for image in images:
        try:
            raw = base64.b64decode(image[len(prefix):], validate=True)
        except ValueError:
            raw = b""
        if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("图片数据无效，请重新选择")
    return images


# History is polled frequently. Keep previews bounded, and never resolve
# remote URLs or markup as image sources.
_HISTORY_BUDGET = 720000
_JPEG = "data:image/jpeg;base64,"


def _history_image(url, limit):
    if not isinstance(url, str) or len(url) > 12_000_000:
        return None
    if not re.match(r"^data:image/(?:jpeg|png|webp|gif);base64,", url):
        return None
    try:
        raw = base64.b64decode(url.split(",", 1)[1], validate=True)
        try:
            from PIL import Image, ImageOps
        except ImportError:
            # Older installations may only have the standard library.
            if url.startswith(_JPEG) and len(url) <= limit and raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
                return url
            return None
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
            if image.width * image.height > 24_000_000:
                return None
            if (image.format == "JPEG" and url.startswith(_JPEG) and len(url) <= limit
                    and max(image.size) <= 2048 and raw.endswith(b"\xff\xd9")):
                image.load()
                return url
            image.thumbnail((1600, 1600))
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            for side in (1600, 1100, 760, 512, 320, 192):
                rgb.thumbnail((side, side))
                buf = io.BytesIO()
                rgb.save(buf, "JPEG", quality=82)
                if len(buf.getbuffer()) * 4 // 3 + len(_JPEG) + 4 <= limit:
                    return _JPEG + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        # A corrupt attachment must not prevent opening the rest of a chat.
        return None
    return None


_cached_history_image = lru_cache(maxsize=20)(_history_image)


def prepare_history_images(rows):
    """Bound the whole reply, including ACP sessions with no pagination."""
    # Up to five Codex turns with four images each. For unpaginated ACP
    # sessions prefer recent messages. Allocate smaller images first but
    # put the results back in the user's original order.
    pending, jobs = [], []
    for row in reversed(rows):
        sources = row.pop("_images", None)
        if not sources:
            continue
        slots = [None] * min(4, len(sources))
        pending.append((row, slots, len(sources)))
        for i, url in enumerate(sources[:4]):
            if len(jobs) < 20 and isinstance(url, str):
                jobs.append((url, slots, i))
    remaining = _HISTORY_BUDGET
    jobs.sort(key=lambda job: len(job[0]))
    for index, (url, slots, i) in enumerate(jobs):
        limit = remaining // (len(jobs) - index)
        convert = _cached_history_image if len(url) <= _HISTORY_BUDGET else _history_image
        slots[i] = convert(url, limit)
        if slots[i]:
            remaining -= len(slots[i])
    for row, slots, total in pending:
        images = [url for url in slots if url]
        if images:
            row["image"] = images[0] if len(images) == 1 else images
        if len(images) != total:
            note = "[部分图片无法预览]" if images else "[图片无法预览]"
            row["text"] += ("\n" if row["text"] else "") + note


def agy_bin():
    found = shutil.which("agy")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "agy"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


async def agy_available(ttl=60.0):
    now = time.monotonic()
    if now - _AVAIL_CACHE["at"] < ttl:
        return _AVAIL_CACHE["ok"]
    binary = agy_bin()
    if not binary:
        _AVAIL_CACHE.update(at=now, ok=False, bin=None)
        return False
    env = child_env()
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "login", "--status",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        rc = await asyncio.wait_for(proc.wait(), 5)
        ok = rc == 0
    except (OSError, asyncio.TimeoutError):
        ok = False
    _AVAIL_CACHE.update(at=now, ok=ok, bin=binary if ok else None)
    return ok


def _parse_iso(value):
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _parse_usage_json(raw):
    data = json.loads(raw)
    cmd = data.get("command") or {}
    groups_raw = (cmd.get("data") or {}).get("groups") or []
    groups = []
    five = None
    week = None
    for g in groups_raw:
        g_five = None
        g_week = None
        for b in g.get("buckets") or []:
            frac = b.get("remaining_fraction")
            if not isinstance(frac, (int, float)):
                continue
            item = {
                "left": round(max(0.0, min(1.0, float(frac))) * 100, 1),
                "at": b.get("reset_time") or None,
            }
            win = str(b.get("window") or "").lower()
            if win == "5h":
                g_five = item
                if five is None:
                    five = item
            elif win == "weekly":
                g_week = item
                if week is None:
                    week = item
        if g_five or g_week:
            groups.append({
                "name": g.get("name") or "Gemini",
                "description": g.get("description") or "",
                "five": g_five or {"left": None, "at": None},
                "week": g_week or {"left": None, "at": None},
            })
    if not five and not week:
        return None
    return {
        "version": 1,
        "updated": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "five": five or {"left": None, "at": None},
        "week": week or {"left": None, "at": None},
        "groups": groups,
    }


def _project_id(cwd):
    return "agy-" + hashlib.sha1(cwd.encode("utf-8")).hexdigest()[:12]


def _default_safe_detail(value):
    value = str(value or "")
    if re.search(r"(?i)sk-[\w-]{10}|bearer\s|password|credential|secret|token|api[_-]?key|authorization|dpapi|private key", value):
        return "含敏感字段，已隐藏"
    return value[:800] + ("…" if len(value) > 800 else "")


def _content_text(content):
    if isinstance(content, dict):
        if content.get("type") == "text":
            return str(content.get("text") or "")
        if content.get("type") == "image":
            return "[图片]"
    elif isinstance(content, str):
        return content
    return ""


def _tool_event(upd, running, safe_detail):
    tid = upd.get("toolCallId") or upd.get("id")
    if not tid:
        return None
    kind_raw = upd.get("kind") or ""
    name = upd.get("name") or ""
    args = upd.get("args") or upd.get("rawInput") or {}
    if not isinstance(args, dict):
        args = {}
    title = upd.get("title") or name or "tool"
    status = str(upd.get("status") or "").lower()
    failed = status in ("failed", "error", "cancelled", "declined")
    done_status = status in ("completed", "failed", "error", "cancelled", "declined")
    is_running = bool(running and not done_status)

    if kind_raw == "execute" or name == "run_command":
        kind = "commandExecution"
        detail = safe_detail(args.get("CommandLine") or title)
    elif kind_raw in ("edit", "delete", "move") or name in ("edit_file", "write_file"):
        kind = "fileChange"
        path = args.get("Path") or args.get("path") or ""
        detail = safe_detail(Path(path).name if path else title)
    elif name == "search_web" or kind_raw == "search":
        kind = "webSearch"
        detail = safe_detail(args.get("query") or title)
    elif kind_raw == "fetch":
        kind = "openPage"
        url = args.get("url") or title
        detail = safe_detail(str(url).split("?")[0])
    else:
        kind = "commandExecution"
        path = args.get("Path") or args.get("path") or ""
        if isinstance(path, str) and path:
            detail = safe_detail(f"{name}: {Path(path).name}" if name else Path(path).name)
        else:
            detail = safe_detail(title if name == "" else f"{name}: {title}" if title != name else name)

    event = dict(id=str(tid), kind=kind, running=is_running, detail=detail)
    if failed:
        event["failed"] = True
    return event


def _parse_models(result):
    models = {}
    labels = {}
    default_model = None
    configs = result.get("configOptions") or []
    model_cfg = next((c for c in configs if c.get("id") == "model"), None)
    level_cfg = next((c for c in configs if c.get("id") == "thought_level"), None)
    if model_cfg and model_cfg.get("options"):
        efforts = [o["value"] for o in (level_cfg or {}).get("options", []) if o.get("value")]
        for opt in model_cfg["options"]:
            val = opt.get("value")
            if val:
                models[val] = list(efforts)
                labels[val] = opt.get("name") or val
        default_model = model_cfg.get("currentValue") or next(iter(models), None)
    else:
        m = result.get("models") or {}
        for opt in m.get("availableModels") or []:
            val = opt.get("modelId")
            if val:
                models[val] = []
                labels[val] = opt.get("name") or val
        default_model = m.get("currentModelId") or next(iter(models), None)
    return models, labels, default_model


def _append_history_update(rows, upd, safe_detail, state):
    kind = upd.get("sessionUpdate") or upd.get("type")
    if kind == "user_message_chunk":
        content = upd.get("content")
        picture = isinstance(content, dict) and content.get("type") == "image"
        text = "" if picture else _content_text(content)
        if not text and not picture:
            return
        if not rows or state["last"] != "user":
            state["turn"] += 1
            rows.append(dict(role="user", text="", turn=f"t{state['turn']}"))
            state["last"] = "user"
        if picture:
            mime, data = content.get("mimeType"), content.get("data")
            url = f"data:{mime};base64,{data}" if isinstance(data, str) and isinstance(mime, str) else None
            rows[-1].setdefault("_images", []).append(url)
        else:
            rows[-1]["text"] += text
    elif kind == "agent_message_chunk":
        content=upd.get("content")
        if isinstance(content,dict) and content.get("type")=="image":
            url="data:"+str(content.get("mimeType"))+";base64,"+str(content.get("data"))
            image=_cached_history_image(url,96000) if len(url)<=_HISTORY_BUDGET else _history_image(url,96000)
            if image:
                event=dict(id="picture-"+str(len(rows)),kind="imageView",running=False,
                           detail="图片",preview=image.split(",",1)[1])
                rows.append(dict(role="activity",event=event,turn=f"t{state['turn']}",text=""))
                state["last"]="activity"
                return
        text = _content_text(content)
        if not text:
            return
        if not state["turn"]:
            state["turn"] = 1
        if rows and state["last"] == "assistant":
            rows[-1]["text"] += text
        else:
            rows.append(dict(role="assistant", text=text, turn=f"t{state['turn']}"))
            state["last"] = "assistant"
    elif kind == "agent_thought_chunk":
        text = _content_text(upd.get("content"))
        if not text:
            return
        if not state["turn"]:
            state["turn"] = 1
        if rows and state["last"] == "thought":
            cur = rows[-1]["event"]["detail"]
            if len(cur) < 2000:
                rows[-1]["event"]["detail"] = (cur + text)[:2000]
        else:
            state["thought_seq"] += 1
            rows.append(dict(
                role="activity",
                event=dict(id=f"thought-{state['thought_seq']}", kind="reasoning", running=False, detail=text[:2000]),
                turn=f"t{state['turn']}",
                text="",
            ))
            state["last"] = "thought"
    elif kind in ("tool_call", "tool_call_update"):
        event = _tool_event(upd, running=False, safe_detail=safe_detail)
        if not event:
            return
        if not state["turn"]:
            state["turn"] = 1
        idx = state["tools"].get(event["id"])
        if idx is not None:
            rows[idx]["event"].update(event)
        else:
            state["tools"][event["id"]] = len(rows)
            rows.append(dict(role="activity", event=event, turn=f"t{state['turn']}", text=""))
        state["last"] = "tool"


class AgyBackend:
    def __init__(self, send_fn, cwd=None, safe_detail=None, download_fn=None, on_busy=None, binary=None, backends=None):
        self._send_fn = send_fn
        self.cwd = str(cwd or Path.cwd())
        self._safe_detail = safe_detail or _default_safe_detail
        self._download_fn = download_fn
        self._on_busy = on_busy
        self._binary = binary
        self.backends = list(backends or ["codex", BACKEND])

        self.proc = None
        self._reader = None
        self._stderr_task = None
        self._waiters = {}
        self._next_id = 0
        self._start_lock = asyncio.Lock()
        self._rpc_lock = asyncio.Lock()
        self._quota_lock = asyncio.Lock()
        self._turn_task = None
        self._quota_task = None
        self._quota_cache = None
        self._quota_at = 0.0

        self.models = {}
        self.model_labels = {}
        self.default_model = None
        self.projects = {}
        self.threads = {}
        self.thread_meta = {}
        self.loaded_session = None
        self.approvals = {}
        self.owner = "usb"
        self.text = None
        self.last = None
        self.thread = None
        self.workdir = self.cwd
        self.stop_requested = False
        self._msg_seq = 0
        self._msg_id = None
        self._thought_id = None
        self._thought_text = ""
        self._replay = None
        self._replay_state = None
        self._suppress_updates = False
        self._session_config = {}
        self._commands = {}
        self._command_update = asyncio.Event()
        self.capabilities = dict(projects=True, multiImage=True)
        self.project_file = Path.home() / ".local/state/org.nexus/antigravity-projects.json"
        self.operation = None
        self.snapshots = None
        self.catalog = None

    @property
    def busy(self):
        return self.text is not None

    async def send(self, slot, kind, **fields):
        await self._send_fn(slot, kind, backend=BACKEND, **fields)

    def _set_busy_flag(self):
        if self._on_busy:
            self._on_busy()

    async def ensure_started(self):
        async with self._start_lock:
            if self.proc is not None and self.proc.returncode is None:
                return
            binary = self._binary or agy_bin()
            if not binary:
                raise RuntimeError("agy CLI missing from PATH")
            env = child_env()
            self.proc = await asyncio.create_subprocess_exec(
                binary, "acp",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
                limit=96 * 1024 * 1024,
                env=env,
            )
            self._waiters = {}
            self._next_id = 0
            self.loaded_session = None
            self._session_config = {}
            self._commands.clear()
            self._reader = asyncio.create_task(self._read_loop())
            self._stderr_task = asyncio.create_task(self._drain_stderr())
            init = await self._rpc("initialize", {
                "protocolVersion": 1,
                "clientCapabilities": {},
            }, timeout=20)
            if "error" in init:
                raise RuntimeError(init["error"].get("message", "ACP initialize failed"))

    async def _drain_stderr(self):
        try:
            while self.proc and self.proc.stderr:
                line = await self.proc.stderr.readline()
                if not line:
                    break
        except asyncio.CancelledError:
            pass

    async def _read_loop(self):
        try:
            while self.proc and self.proc.stdout:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                raw = line.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if "id" in msg and "method" not in msg:
                    fut = self._waiters.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                else:
                    try:
                        await self._handle_notification(msg)
                    except Exception:
                        pass
        except asyncio.CancelledError:
            pass
        finally:
            err = RuntimeError("Antigravity ACP exited")
            for fut in self._waiters.values():
                if not fut.done():
                    fut.set_exception(err)
            self._waiters.clear()
            if self.text is not None:
                await self._finish("Antigravity 进程已退出，请重试")

    def _write(self, msg):
        if not self.proc or not self.proc.stdin or self.proc.stdin.is_closing():
            raise RuntimeError("Antigravity ACP stdin closed")
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))

    async def _rpc(self, method, params, timeout=60):
        self._next_id += 1
        rid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        self._waiters[rid] = fut
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        await self.proc.stdin.drain()
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._waiters.pop(rid, None)

    async def _notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})
        await self.proc.stdin.drain()

    async def _close_session(self, sid):
        if not sid:
            return
        try:
            await self._rpc("session/close", {"sessionId": sid}, timeout=10)
        except Exception:
            pass
        if self.loaded_session == sid:
            self.loaded_session = None
        self._commands.pop(sid, None)

    async def _session_commands(self, sid):
        # ACP may deliver available_commands_update before or after session/new.
        async def ready():
            while sid not in self._commands:
                self._command_update.clear()
                await self._command_update.wait()
        try:
            await asyncio.wait_for(ready(), 4)
        except asyncio.TimeoutError:
            return {}
        return self._commands[sid]

    async def _ensure_models(self):
        if self.models:
            return
        self._suppress_updates = True
        try:
            res = await self._rpc("session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=30)
            if "error" in res:
                raise RuntimeError(res["error"].get("message", "session/new failed"))
            result = res.get("result") or {}
            models, labels, default_model = _parse_models(result)
            if models:
                self.models = models
                self.model_labels = labels
                self.default_model = default_model
            sid = result.get("sessionId")
            if sid:
                commands = await self._session_commands(sid)
                modes = (result.get("modes") or {}).get("availableModes") or []
                self.capabilities.update(
                    plan=any(m.get("id") == "plan" for m in modes),
                    goal="goal" in commands, compact="compact" in commands, skills=bool(commands),
                )
                await self._close_session(sid)
        finally:
            self._suppress_updates = False

    def _apply_config_update(self, configs):
        models, labels, default_model = _parse_models({"configOptions": configs})
        if models:
            self.models = models
            self.model_labels = labels
            self.default_model = default_model
        level_cfg = next((c for c in configs if c.get("id") == "thought_level"), None)
        model_cfg = next((c for c in configs if c.get("id") == "model"), None)
        if model_cfg:
            self._session_config["model"] = model_cfg.get("currentValue")
        if level_cfg:
            self._session_config["thought_level"] = level_cfg.get("currentValue")

    async def _handle_notification(self, msg):
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}
        if method == "session/request_permission" and rid is not None:
            if self.text is None or params.get("sessionId") != self.thread:
                self._write({"jsonrpc": "2.0", "id": rid, "result": {"outcome": {"outcome": "cancelled"}}})
                await self.proc.stdin.drain()
                return
            options = params.get("options") or []
            tc = params.get("toolCall") or {}
            title = tc.get("title") or tc.get("name") or "允许 Antigravity 执行操作？"
            self.approvals[rid] = {"title": str(title), "options": options}
            await self.send(self.owner, "approval", id=rid, title=str(title))
            return
        if method and rid is not None:
            self._write({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Unsupported request"}})
            await self.proc.stdin.drain()
            return
        if method != "session/update":
            return
        upd = params.get("update") or {}
        if upd.get("sessionUpdate") == "available_commands_update":
            sid = params.get("sessionId")
            self._commands[sid] = {
                c["name"]: str(c.get("description") or "")[:360]
                for c in upd.get("availableCommands", [])
                if isinstance(c, dict) and re.fullmatch(r"[\w.:-]{1,128}", c.get("name") or "")
            }
            self._command_update.set()
            return
        if upd.get("sessionUpdate") == "config_option_update" and upd.get("configOptions"):
            self._apply_config_update(upd["configOptions"])
        if self._replay is not None:
            _append_history_update(self._replay, upd, self._safe_detail, self._replay_state)
            return
        if self._suppress_updates or self.text is None or params.get("sessionId") != self.thread:
            return
        await self._emit_live_update(upd)

    def _record_event(self, event):
        events = self.last["events"]
        prior = next((e for e in events if e["id"] == event["id"]), None)
        if prior is None:
            prior = {"at": len(self.last["answer"].encode("utf-16-le")) // 2}
            events.append(prior)
            del events[:-48]
        prior.update({k: v for k, v in event.items() if k != "preview"})

    async def _end_thought(self):
        if not self._thought_id:
            return
        tid, text = self._thought_id, self._thought_text
        self._thought_id = None
        self._thought_text = ""
        if text:
            event = dict(id=tid, kind="reasoning", running=False, detail=text[:2000])
            self._record_event(event)
            await self.send(self.owner, "activity", event=event)
        else:
            await self.send(self.owner, "activityEnd", id=tid)

    async def _emit_live_update(self, upd):
        kind = upd.get("sessionUpdate") or upd.get("type")
        if kind == "plan":
            steps=[]
            for entry in (upd.get("entries") or [])[:32]:
                if not isinstance(entry,dict) or not isinstance(entry.get("content"),str):continue
                status=entry.get("status","pending")
                steps.append(dict(step=entry["content"][:300],status="inProgress" if status=="in_progress" else status))
            self.last["steps"]=steps
            await self.send(self.owner,"steps",steps=steps)
        elif kind == "agent_message_chunk" and isinstance(upd.get("content"),dict) and upd["content"].get("type")=="image":
            data=upd["content"]
            url="data:"+str(data.get("mimeType"))+";base64,"+str(data.get("data"))
            image=await asyncio.to_thread(_history_image,url,96000)
            if image:
                self._msg_seq+=1
                event=dict(id="picture-"+str(self._msg_seq),kind="imageView",running=False,
                           detail="图片",preview=image.split(",",1)[1])
                self._record_event(event)
                await self.send(self.owner,"activity",event=event)
        elif kind == "agent_thought_chunk":
            chunk = _content_text(upd.get("content"))
            if not chunk:
                return
            if not self._thought_id:
                self._msg_seq += 1
                self._thought_id = f"agy-thought-{self._msg_seq}"
                self._thought_text = ""
            if len(self._thought_text) < 2000:
                self._thought_text = (self._thought_text + chunk)[:2000]
            event = dict(id=self._thought_id, kind="reasoning", running=True, detail=self._thought_text)
            self._record_event(event)
            await self.send(self.owner, "activity", event=event)
        elif kind == "agent_message_chunk":
            chunk = _content_text(upd.get("content"))
            if not chunk:
                return
            await self._end_thought()
            if not self._msg_id:
                self._msg_seq += 1
                self._msg_id = f"agy-msg-{self._msg_seq}"
                self.last.update(answerId=self._msg_id, answerStart=len(self.last["answer"].encode("utf-16-le")) // 2)
            text = self.last["answer"] + chunk
            if len(text) > 64000:
                shift = len(text[:-64000].encode("utf-16-le")) // 2
                self.last["answerStart"] = max(0, self.last["answerStart"] - shift)
                for e in self.last["events"]:
                    e["at"] -= shift
                self.last["events"] = [e for e in self.last["events"] if e["at"] >= 0]
            self.last["answer"] = text[-64000:]
            await self.send(self.owner, "delta", text=chunk, id=self._msg_id)
        elif kind in ("tool_call", "tool_call_update"):
            await self._end_thought()
            self._msg_id = None
            event = _tool_event(upd, running=True, safe_detail=self._safe_detail)
            if event:
                self._record_event(event)
                await self.send(self.owner, "activity", event=event)

    async def _finish(self, error="", reason=""):
        if self.text is None:
            return
        if self.last is not None:
            self.last["error"] = error
            self.last["reason"] = reason
        owner = self.owner
        self.text = None
        self._msg_id = None
        self._thought_id = None
        self._thought_text = ""
        self.approvals.clear()
        self.stop_requested = False
        self._set_busy_flag()
        operation, self.operation = self.operation, None
        await self.send(owner, "done", error=error, reason=reason, operation=operation)
        if not error:
            (self.catalog or self)._schedule_quota(owner, force=True)

    def _schedule_quota(self, slot, force=False):
        if self._quota_task and not self._quota_task.done():
            return
        self._quota_task = asyncio.create_task(self._push_quota(slot, force=force))

    async def fetch_quota(self, force=False):
        async with self._quota_lock:
            now = time.monotonic()
            if not force and self._quota_cache is not None and now - self._quota_at < 60.0:
                return self._quota_cache
            binary = self._binary or agy_bin()
            if not binary:
                return None
            env = child_env()
            try:
                proc = await asyncio.create_subprocess_exec(
                    binary, "usage", "--json",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=env,
                )
                out, _ = await asyncio.wait_for(proc.communicate(), 20)
                if proc.returncode == 0 and out:
                    parsed = _parse_usage_json(out.decode("utf-8", errors="replace"))
                    if parsed:
                        self._quota_cache = parsed
                        self._quota_at = time.monotonic()
                        return parsed
            except (OSError, asyncio.TimeoutError, ValueError, json.JSONDecodeError):
                pass
            if self._quota_cache is not None and time.monotonic() - self._quota_at < 300.0:
                return self._quota_cache
            return None

    async def _push_quota(self, slot, force=False):
        snap = await self.fetch_quota(force=force)
        try:
            await self.send(slot, "quota", quota=snap)
        except Exception:
            pass

    def _pinned_projects(self):
        # ACP groups conversations by cwd and does not list an empty project.
        try:
            data = json.loads(self.project_file.read_text(encoding="utf8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _pin_project(self, pid, location):
        pins = self._pinned_projects()
        pins[pid] = location
        self.project_file.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=self.project_file.parent, delete=False) as tmp:
            tmp.write(json.dumps(pins).encode())
        try:
            os.replace(tmp.name, self.project_file)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    async def _project_request(self, slot, msg):
        request = msg.get("request")
        try:
            if msg["op"] == "folders":
                folders = await asyncio.to_thread(browse_folders, self.cwd, msg)
                return await self.send(slot, "folders", request=request, **folders)
            path, created = prepare_project(self.cwd, msg)
            pid = _project_id(str(path))
            parts = list(msg.get("parts", []))
            if created:
                parts.append(path.name)
            try:
                self._pin_project(pid, dict(root=msg.get("root", "workspace"), parts=parts))
            except OSError:
                rollback_folder(path, created)
                raise
            self.projects[pid] = dict(id=pid, name=path.name, cwd=str(path))
            return await self.send(slot, "projectCreated", request=request, project=dict(id=pid, name=path.name))
        except (ValueError, RuntimeError, OSError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "无法访问此位置，请检查主机目录及权限"
            await self.send(slot, "toolError", op=msg["op"], request=request, message=message)

    def _workspace(self, msg):
        tid, project = msg.get("threadId"), msg.get("project")
        if tid:
            if not isinstance(tid, str) or tid not in self.threads:
                raise ValueError("请重新选择当前工作区的任务")
            cwd = self.threads[tid]["cwd"]
        elif project:
            if not isinstance(project, str) or project not in self.projects:
                raise ValueError("请重新选择项目")
            cwd = self.projects[project]["cwd"]
        else:
            cwd = self.cwd
        if not Path(cwd).is_dir():
            raise ValueError("原项目目录已不存在，仍可查看历史")
        return cwd

    @staticmethod
    def _skills(commands, cwd):
        return [
            dict(id=hashlib.sha256(json.dumps([cwd, name]).encode()).hexdigest()[:24],
                 name=name, label=name, description=description)
            for name, description in commands.items() if name not in _BUILTIN_COMMANDS
        ]

    async def _list_skills(self, slot, msg):
        request = msg.get("request")
        try:
            if self.busy:
                raise ValueError("请等当前任务结束后查看 Skill")
            cwd = self._workspace(msg)
            async with self._rpc_lock:
                await self.ensure_started()
                sid = msg.get("threadId")
                if sid and sid == self.loaded_session and not msg.get("force"):
                    commands = await self._session_commands(sid)
                else:
                    res = await self._rpc("session/new", {"cwd": cwd, "mcpServers": []}, timeout=30)
                    sid = res["result"]["sessionId"]
                    try:
                        commands = await self._session_commands(sid)
                    finally:
                        await self._close_session(sid)
            if not commands:
                raise ValueError("当前项目未返回可用命令，请刷新")
            skills = self._skills(commands, cwd)
            for i in range(0, len(skills) or 1, 80):
                await self.send(slot, "skills", request=request, skills=skills[i:i+80], more=i+80<len(skills))
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else "读取 Antigravity Skill 失败，请刷新"
            await self.send(slot, "toolError", op="skills", request=request, message=message)

    async def _list_catalog(self, slot, version=None):
        # Do not queue a phone's poll behind a long-running prompt. The same
        # reader has to remain available for stop, reconnect and permission replies.
        if self.busy and self.models:
            if version:
                return await self.send(slot, "unchanged")
            await self.send(slot, "models", models=list(self.models), efforts=self.models,
                            defaultModel=self.default_model, modelLabels=self.model_labels)
            return await self._send_catalog(slot, version)
        try:
            async with self._rpc_lock:
                await self.ensure_started()
                if not version or not self.models:
                    await self._ensure_models()
                    await self.send(
                        slot, "models",
                        models=list(self.models),
                        efforts=self.models,
                        defaultModel=self.default_model,
                        modelLabels=self.model_labels,
                    )
                res = await self._rpc("session/list", {}, timeout=20)
                if "error" in res:
                    raise RuntimeError(res["error"].get("message", "session/list failed"))
        except Exception:
            return await self.send(slot, "catalogError", message="Antigravity 会话列表读取失败，请检查登录状态")

        sessions = (res.get("result") or {}).get("sessions") or []
        projects_map = {}
        for pid, location in self._pinned_projects().items():
            try:
                path = project_folder(self.cwd, location)
            except (OSError, RuntimeError, ValueError, AttributeError):
                continue
            if _project_id(str(path)) == pid:
                projects_map[pid] = dict(id=pid, name=path.name, cwd=str(path), updated=0)
        threads = {}
        for s in sessions:
            sid = s.get("sessionId")
            cwd = s.get("cwd") or self.cwd
            if not sid:
                continue
            updated = _parse_iso(s.get("updatedAt"))
            pid = _project_id(cwd)
            proj = projects_map.get(pid)
            if not proj:
                projects_map[pid] = dict(id=pid, name=Path(cwd).name or cwd, cwd=cwd, updated=updated)
            elif updated > proj["updated"]:
                proj["updated"] = updated
            meta = self.thread_meta.get(sid) or {}
            threads[sid] = dict(
                id=sid,
                title=(s.get("title") or "未命名会话")[:120],
                cwd=cwd,
                project=pid,
                model=meta.get("model"),
                effort=meta.get("effort"),
                archived=False,
                updatedAt=updated,
            )
        ordered_projects = sorted(projects_map.values(), key=lambda p: p["updated"], reverse=True)
        self.projects = {p["id"]: dict(id=p["id"], name=p["name"], cwd=p["cwd"]) for p in ordered_projects}
        self.threads.clear()
        self.threads.update(threads)
        await self._send_catalog(slot, version)

    async def _send_catalog(self, slot, version):
        projects = [dict(id=p["id"], name=p["name"]) for p in self.projects.values()]
        rows = [{k: v for k, v in t.items() if k != "cwd"} for t in self.threads.values()]
        rows.sort(key=lambda t: t.get("updatedAt", 0), reverse=True)
        digest = hashlib.sha256(json.dumps([projects, rows, self.capabilities]).encode("utf-8")).hexdigest()
        if version == digest:
            return await self.send(slot, "unchanged")
        if not version or time.monotonic() - self._quota_at >= 60.0:
            self._schedule_quota(slot, force=False)
        if not version and self.snapshots:
            await self.snapshots(slot)
        for index in range(0, len(rows) or 1, 50):
            await self.send(
                slot, "list" if index == 0 else "catalog",
                device=os.getenv("NEXUS_DEVICE_NAME","Desktop"),
                backends=self.backends,
                capabilities=self.capabilities,
                cwd=self.cwd,
                imageInput=True,
                version=digest,
                projects=projects if not index else [],
                threads=rows[index:index + 50],
                more=index + 50 < len(rows),
                threadId=self.thread if self.owner == slot else None,
                busy=self.text is not None and self.owner == slot,
                last=self.last if not index and not version and self.owner == slot else None,
                approvals=[dict(id=k, title=v["title"]) for k, v in self.approvals.items() if self.owner == slot],
            )

    async def _read_history(self, slot, tid, cursor=None, version=None):
        if not isinstance(tid,str) or tid not in self.threads:
            return await self.send(slot, "historyError", threadId=tid, message="会话不在此主机，请刷新")
        if cursor:
            return await self.send(slot, "unchanged", threadId=tid)
        if self.text is not None:
            if tid == self.thread:
                return await self.send(slot, "unchanged", threadId=tid)
            return await self.send(slot, "historyError", threadId=tid, message="Antigravity 正在执行其他任务，请结束后查看")
        cwd = self.threads[tid]["cwd"]
        rows = []
        state = {"turn": 0, "last": None, "tools": {}, "thought_seq": 0}
        try:
            async with self._rpc_lock:
                await self.ensure_started()
                if self.loaded_session:
                    await self._close_session(self.loaded_session)
                self._replay = rows
                self._replay_state = state
                try:
                    res = await self._rpc("session/load", {
                        "sessionId": tid,
                        "cwd": cwd,
                        "mcpServers": [],
                    }, timeout=30)
                finally:
                    self._replay = None
                    self._replay_state = None
                if "error" in res:
                    return await self.send(slot, "historyError", threadId=tid, message="历史消息读取失败，请重试")
                self.loaded_session = tid
        except Exception:
            return await self.send(slot, "historyError", threadId=tid, message="历史消息读取失败，请重试")

        # ACP replay supplies turn boundaries, but no reliable elapsed times.
        for i, row in enumerate(rows):
            if row["role"] == "assistant" and (i+1 == len(rows) or rows[i+1]["turn"] != row["turn"]):
                row["completed"] = True
        if any('_images' in row for row in rows):
            await asyncio.to_thread(prepare_history_images, rows)
        packet = json.dumps(rows, ensure_ascii=False)
        digest = hashlib.sha256(packet.encode("utf-8")).hexdigest()
        if version == digest:
            return await self.send(slot, "unchanged", threadId=tid)
        for i in range(0, len(packet) or 1, 60000):
            await self.send(
                slot, "history",
                threadId=tid,
                version=digest,
                chunk=packet[i:i + 60000],
                first=i == 0,
                more=i + 60000 < len(packet),
                cursor=None,
                older=False,
            )

    async def _run_turn(self, slot, tid, text, images, model, effort, fork, cwd, mode=None, skill_ids=None):
        try:
            async with self._rpc_lock:
                await self.ensure_started()
                await self._ensure_models()
                if tid and fork:
                    self._suppress_updates = True
                    try:
                        res = await self._rpc("session/fork", {
                            "sessionId": tid,
                            "cwd": cwd,
                            "mcpServers": [],
                        }, timeout=30)
                    finally:
                        self._suppress_updates = False
                    if "error" in res:
                        return await self._finish("无法创建分支，消息未发送。请稍后重试。", "forkFailed")
                    sid = (res.get("result") or {}).get("sessionId")
                    self.loaded_session = sid
                elif tid:
                    if self.loaded_session != tid:
                        if self.loaded_session:
                            await self._close_session(self.loaded_session)
                        self._suppress_updates = True
                        try:
                            res = await self._rpc("session/load", {
                                "sessionId": tid,
                                "cwd": cwd,
                                "mcpServers": [],
                            }, timeout=30)
                        finally:
                            self._suppress_updates = False
                        if "error" in res:
                            return await self._finish("Antigravity 会话加载失败，请刷新重试")
                        self.loaded_session = tid
                    sid = tid
                else:
                    if self.loaded_session:
                        await self._close_session(self.loaded_session)
                    self._suppress_updates = True
                    try:
                        res = await self._rpc("session/new", {
                            "cwd": cwd,
                            "mcpServers": [],
                        }, timeout=30)
                    finally:
                        self._suppress_updates = False
                    if "error" in res:
                        return await self._finish("Antigravity 新建会话失败，请检查登录及权限")
                    sid = (res.get("result") or {}).get("sessionId")
                    self.loaded_session = sid
                    if (res.get("result") or {}).get("configOptions"):
                        self._apply_config_update(res["result"]["configOptions"])

                if not sid:
                    return await self._finish("Antigravity 未返回会话 ID")
                self.thread = sid
                chosen_model = model or (self.thread_meta.get(tid) or {}).get("model") or self.default_model
                chosen_effort = effort or (self.thread_meta.get(tid) or {}).get("effort")
                self.thread_meta[sid] = {"model": chosen_model, "effort": chosen_effort}
                self.threads[sid] = {
                    **self.threads.get(tid or sid, {}),
                    "id": sid,
                    "cwd": cwd,
                    "archived": False,
                    "model": chosen_model,
                    "effort": chosen_effort,
                }
                self.threads[sid].setdefault("title", text[:120] or "新任务")
                self.threads[sid].setdefault("project", _project_id(cwd))
                await self.send(slot, "thread", id=sid, forked=bool(tid and fork), mode=mode)
                if self.stop_requested:
                    return await self._finish("已停止")

                if chosen_model and chosen_model in self.models:
                    self._suppress_updates = True
                    try:
                        await self._rpc("session/set_config_option", {
                            "sessionId": sid,
                            "configId": "model",
                            "value": chosen_model,
                        }, timeout=15)
                    finally:
                        self._suppress_updates = False
                if chosen_effort and chosen_effort in self.models.get(chosen_model, []):
                    self._suppress_updates = True
                    try:
                        await self._rpc("session/set_config_option", {
                            "sessionId": sid,
                            "configId": "thought_level",
                            "value": chosen_effort,
                        }, timeout=15)
                    finally:
                        self._suppress_updates = False

                if mode:
                    res = await self._rpc("session/set_mode", {"sessionId": sid, "modeId": mode}, timeout=15)
                    if "error" in res:
                        return await self._finish("模式切换失败，任务未发送", "invalidTask")
                if skill_ids or self.operation in ("compact", "goal"):
                    commands = await self._session_commands(sid)
                    if skill_ids:
                        skill = next((s for s in self._skills(commands, cwd) if s["id"] == skill_ids[0]), None)
                        if not skill:
                            return await self._finish("Skill 已失效或不属于此项目，请重新选择", "invalidTask")
                        self.last["skills"] = [skill]
                        command = skill["name"]
                    else:
                        command = self.operation
                    if command not in commands:
                        return await self._finish("当前会话不支持此工具，任务未发送", "invalidTask")
                    text = "/" + command + (" " + text if text else "")
                if self.stop_requested:
                    return await self._finish("已停止")
                prompt = []
                if text:
                    prompt.append({"type": "text", "text": text})
                for image in images:
                    b64 = image.split(",", 1)[1]
                    prompt.append({"type": "image", "mimeType": "image/jpeg", "data": b64})
                res = await self._rpc("session/prompt", {
                    "sessionId": sid,
                    "prompt": prompt,
                }, timeout=None)
                await self._end_thought()
                if "error" in res:
                    return await self._finish("Antigravity 请求失败，请检查主机登录及权限")
                stop_reason = (res.get("result") or {}).get("stopReason")
                if stop_reason == "end_turn":
                    return await self._finish("")
                if stop_reason == "cancelled":
                    return await self._finish("已停止")
                return await self._finish("任务失败，请检查主机")
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._end_thought()
            return await self._finish("Antigravity 请求失败，请检查主机登录及权限")

    async def phone(self, msg):
        slot = msg.get("_phone", "usb")
        op = msg.get("op")
        if op in ("stop", "decision") and slot != self.owner:
            return
        if op == "ping":
            return await self.send(slot, "pong")
        if op == "quota":
            return self._schedule_quota(slot, force=msg.get("force") is True)
        if op == "list":
            return await self._list_catalog(slot, msg.get("version"))
        if op in ("folders", "createProject"):
            return await self._project_request(slot, msg)
        if op == "skills":
            return await self._list_skills(slot, msg)
        if op == "history":
            return await self._read_history(slot, msg.get("threadId"), msg.get("cursor"), msg.get("version"))
        if op == "download":
            if self._download_fn:
                return await self._download_fn(slot, self.threads, msg, backend=BACKEND)
            return
        if op == "decision" and isinstance(msg.get("id"),(int,str)) and msg["id"] in self.approvals:
            entry = self.approvals.pop(msg["id"])
            allow = msg.get("allow") is True
            opts = entry.get("options") or []
            picked = next(
                (o["optionId"] for o in opts if ("allow" if allow else "reject") in str(o.get("kind") or "").lower()),
                None,
            )
            outcome = {"outcome": "selected", "optionId": picked} if picked else {"outcome": "cancelled"}
            self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
            await self.proc.stdin.drain()
            return
        if op == "stop" and self.text is not None:
            self.stop_requested = True
            if self.thread and self.proc and self.proc.returncode is None:
                try:
                    await self._notify("session/cancel", {"sessionId": self.thread})
                except Exception:
                    pass
            return
        if op not in ("send", "goal", "compact"):
            return
        async def reject(message):
            await self.send(slot, "done", error=message, reason="invalidTask", operation=op)

        if self.text is not None:
            return await reject("主机正在处理其他任务，请稍后重试")

        text = msg.get("text", "")
        tid = msg.get("threadId") or None
        image = msg.get("image")
        mode = msg.get("mode")
        skill_ids = msg.get("skillIds", [])
        if op == "compact":
            if not tid or not self.capabilities.get("compact"):
                return await reject("请先打开支持压缩的历史会话")
            text, image, mode, skill_ids = "", None, None, []
        elif op == "goal":
            text, image, mode, skill_ids = msg.get("objective"), None, "default", []
            if (msg.get("action") != "start" or not self.capabilities.get("goal")
                    or not isinstance(text, str) or not text.strip() or len(text) > 4000):
                return await reject("请在支持目标模式的会话中输入有效目标")
        if mode not in (None, "plan", "default") or (mode == "plan" and not self.capabilities.get("plan")):
            return await reject("当前主机不支持此模式")
        if (not isinstance(skill_ids, list) or len(skill_ids)>1 or
                any(not isinstance(k, str) or len(k)!=24 for k in skill_ids)):
            return await reject("请重新选择一个 Skill")
        try:
            images = image_inputs(image)
        except ValueError as exc:
            return await reject(str(exc))
        if not isinstance(text, str) or (not text.strip() and not image and not skill_ids and op!="compact") or len(text) > 32000:
            return await reject("任务内容无效或过长")
        try:
            cwd = self._workspace(msg)
        except ValueError as exc:
            return await reject(str(exc))
        model = msg.get("model")
        effort = msg.get("effort")
        if model and self.models and (not isinstance(model,str) or model not in self.models):
            return await reject("此主机不支持所选模型")
        effective = model or (self.threads.get(tid) or {}).get("model") or self.default_model
        if effort and self.models and effort not in self.models.get(effective, []):
            return await reject("所选模型不支持该思考强度")

        self.owner = slot
        self.workdir = cwd
        self.text = text
        self.operation = op
        self.last = dict(text=text, answer="", error="", events=[], operation=op, mode=mode)
        if type(msg.get("submission")) is int:
            self.last["submission"] = msg["submission"]
        self.thread = tid
        self.stop_requested = False
        self._set_busy_flag()
        self._turn_task = asyncio.create_task(
            self._run_turn(slot, tid, text, images, model, effort, op == "send" and msg.get("fork") is True, cwd, mode, skill_ids)
        )

    async def close(self):
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
            try:
                await self._turn_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._quota_task and not self._quota_task.done():
            self._quota_task.cancel()
            try:
                await self._quota_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.proc and self.proc.returncode is None:
            if self.proc.stdin and not self.proc.stdin.is_closing():
                self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.terminate()
                await self.proc.wait()
        for t in (self._reader, self._stderr_task):
            if t and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self.proc = None
