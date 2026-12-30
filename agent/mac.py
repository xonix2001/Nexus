"""Menu bar companion, run by the user LaunchAgent."""
import os, subprocess, sys, threading, time, urllib.request, json, atexit
import rumps
from pathlib import Path
from settings import post, private_origin
from datetime import datetime

ROOT=Path(__file__).resolve().parent
STATE=Path.home()/".config/org.nexus"
(STATE/"Workspace").mkdir(parents=True,exist_ok=True)
token=(STATE/"mac.token").read_text().strip()

class Nexus(rumps.App):
    def __init__(self):
        super().__init__("Nexus",title="N ◌",quit_button=None)
        self.enabled=True
        self.proc=None
        self.checking=False
        self.next_check=0
        self.pending=None
        self.info=rumps.MenuItem("Nexus "+json.loads((ROOT/"version.json").read_text())["version"])
        self.status=rumps.MenuItem("正在连接…")
        self.release=rumps.MenuItem("源码版")
        self.control=rumps.MenuItem("停止本机",callback=self.toggle)
        self.last_quota=False
        self.quota=rumps.MenuItem("正在同步 GPT 额度…",callback=self.quota_details)
        self.five=rumps.MenuItem("5 小时   —")
        self.week=rumps.MenuItem("7 天   —")
        self.menu=[self.info,self.status,self.release,None,self.quota,self.five,self.week,None,self.control,rumps.MenuItem("退出 Nexus",callback=self.quit)]
        self.tick(None)

    def show_quota(self,data):
        if data==self.last_quota:return
        self.last_quota=data
        if not data:
            self.quota.title="GPT 额度暂不可用"
            self.five.title="5 小时   —"
            self.week.title="7 天   —"
            return
        self.quota.title=f"GPT 剩余额度    {data['available']} / {data['total']} 个账号可用"
        for item,title,key in ((self.five,"5 小时","five"),(self.week,"7 天","week")):
            w=data[key]
            n=w["left"]
            count=round((n or 0)/10)
            bar="▰"*count+"▱"*(10-count)
            value=f"{n:g}%" if n is not None else "待采样"
            note=""
            if w["at"]:
                when=datetime.fromisoformat(w["at"]).astimezone().strftime("%m/%d %H:%M")
                note="   "+when+(" 解限" if w["release"] else " 重置")
            item.title=f"{title}    {bar}    {value}{note}"

    def quota_details(self,_):
        q=self.last_quota
        if not q:
            rumps.alert("GPT 额度","共享额度暂不可用，稍后将自动同步。")
            return
        def pct(n):return "—" if n is None else f"{n:g}%"
        lines=[]
        for i,a in enumerate(q["accounts"],1):
            state="周额用尽" if a["state"]=="weekly_exhausted" else "不可用" if a["state"] else "待采样" if a["five"] is None else "可用"
            lines.append(f"账号 {i:02d}   ·   5 小时 {pct(a['five'])}   ·   7 天 {pct(a['week'])}   ·   {state}")
        lines.append("每分钟只同步 Sub2API 已有数据，不主动查询账号。")
        if q.get("fetched"):
            lines.append("快照同步  "+datetime.fromisoformat(q["fetched"]).astimezone().strftime("%m/%d %H:%M:%S"))
        if q["updated"]:
            lines.append("最近采样  "+datetime.fromisoformat(q["updated"]).astimezone().strftime("%m/%d %H:%M"))
        rumps.alert("GPT 剩余额度","\n".join(lines) or "暂无账号")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=6)
        self.proc=None

    def toggle(self,_):
        self.enabled=not self.enabled
        if not self.enabled:self.stop()
        self.control.title="停止本机" if self.enabled else "启动本机"
        self.tick(None)

    def quit(self,_):
        self.stop()
        rumps.quit_application()

    def poll(self):
        self.online=None
        self.snapshot=None
        try:
            data=json.loads(post("/desktop?action=status",token=token))
            self.online=data["online"]
            self.snapshot=data.get("quota")
        except (OSError,ValueError):
            pass
        self.checking=False

    def tick(self,_):
        if self.enabled and (not self.proc or self.proc.poll() is not None):
            self.proc=subprocess.Popen([sys.executable,"-u",str(ROOT/"nexus.py")],
                cwd=STATE/"Workspace",env=dict(os.environ,NEXUS_PRIVATE_RELAY=private_origin(),AGENT_TOKEN=token))
        if hasattr(self,"online"):
            self.show_quota(getattr(self,"snapshot",None))
            self.title="N ●" if self.online and self.online.get("mac") else "N ○"
            self.status.title=("在线 · "+("、".join({"":"手机 1","default":"默认主机"}.get(k,k) for k,v in self.online.items() if v) or "无")) if self.online else "无法连接中继"
            self.release.title=getattr(self,"note","源码版")
        if not self.checking:
            self.checking=True
            threading.Thread(target=self.poll,daemon=True).start()

if __name__=="__main__":
    app=Nexus()
    atexit.register(app.stop)
    timer=rumps.Timer(app.tick,8)
    timer.start()
    app.run()
