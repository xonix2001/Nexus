"""Nexus tray for the current Windows account."""
import json
from settings import post, private_origin
from datetime import datetime
import ctypes, os, queue, subprocess, sys, threading, time
from win32com.client import Dispatch
import pywintypes, win32event, win32api
from pathlib import Path
import tkinter as tk
from tkinter import messagebox
import psutil, pystray, qrcode, win32crypt
from PIL import Image, ImageDraw, ImageTk

HERE=Path(__file__).resolve()
AGENT=HERE.with_name("nexus.py")
STORE=Path(os.environ["LOCALAPPDATA"])/"org.nexus"
STORE.mkdir(parents=True,exist_ok=True)
WORKSPACE=STORE/"Workspace"
WORKSPACE.mkdir(exist_ok=True)
shell=Dispatch("WScript.Shell")
startup=Path(shell.SpecialFolders("Startup"))/"Nexus.lnk"
TITLE="Nexus · 远程设备"
BG="#f6f7f9"
INK="#182333"
ACCENT="#087f65"
MUTED="#657184"
signal=win32event.CreateEvent(None,False,False,"Local\\org.nexus.DesktopShow")
if win32api.GetLastError()==183:
    if "--tray" not in sys.argv:
        win32event.SetEvent(signal)
    sys.exit()

def shortcut(path,args):
    # Other installations may already use the same display name.
    if path.exists() and str(HERE) not in shell.CreateShortcut(str(path)).Arguments:
        messagebox.showwarning(TITLE,"已存在其他安装的 Nexus 快捷方式，已保留原文件。")
        return
    link=shell.CreateShortcut(str(path))
    link.TargetPath=str(Path(sys.executable).with_name("pythonw.exe"))
    link.Arguments=f'"{HERE}" {args}'
    link.WorkingDirectory=str(AGENT.parent.parent)
    link.IconLocation=str(STORE/"Nexus.ico")
    link.Save()

def toggle_login():
    if login.get():
        shortcut(startup,"--tray")
    elif startup.exists() and str(HERE) in shell.CreateShortcut(str(startup)).Arguments:
        startup.unlink()

def decrypt(data):
    return win32crypt.CryptUnprotectData(data,None,None,None,0)[1]

def existing():
    for p in psutil.process_iter(["name","cmdline"]):
        if p.info["name"]=="python.exe" and (p.info["cmdline"] or [])[1:]==["-u",str(AGENT)]:
            return p

def start():
    global proc
    proc=existing()
    if proc:return
    key=decrypt(bytes.fromhex((STORE/"agent.dpapi").read_text(encoding="utf-8-sig"))).decode("utf-16-le")
    with (STORE/"agent.log").open("wb") as out,(STORE/"agent-error.log").open("wb") as err:
        proc=psutil.Popen([str(Path(sys.executable).with_name("python.exe")),"-u",str(AGENT)],
            env=dict(os.environ,NEXUS_PRIVATE_RELAY=private_origin(),AGENT_TOKEN=key),cwd=WORKSPACE,
            creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,stdout=out,stderr=err)

def stop():
    global proc
    if proc and proc.is_running():
        proc.terminate()
        proc.wait(4)
    proc=None

def toggle():
    global enabled
    if enabled:
        if not messagebox.askokcancel(TITLE,"停止 Windows 远程连接？正在执行的手机任务可能中断。"):return
        enabled=False
        stop()
    else:
        enabled=True
        start()
    control.config(text="停止本机" if enabled else "启动本机")
    refresh()

def quit_app():
    if enabled and not messagebox.askokcancel(TITLE,"退出并停止本机远程连接？正在执行的手机任务可能中断。"):return
    stop()
    tray.stop()
    root.destroy()

def show():
    root.deiconify()
    root.lift()
    root.focus_force()
    global next_release
    next_release=0
    refresh()

def refresh(action="status"):
    global fetching
    if fetching:
        if action!="status":root.after(300,lambda:refresh(action))
        return
    fetching=True
    if action!="status":
        for b in (pair,mac,revoke):b.config(state="disabled")
    def request():
        data=None
        via=""
        try:
            token=decrypt((STORE/"desktop.dpapi").read_bytes()).decode()
            data=json.loads(post("/desktop?action="+action,token=token))
            via="管理端"
        except (OSError,ValueError,pywintypes.error):
            data=None
        if data is not None:
            data["_via"]=via
        results.put((action,data))
    threading.Thread(target=request,daemon=True).start()

def issue():
    if messagebox.askokcancel("绑定手机","每部手机需要单独的配对码。持码人可完全控制全部主机的 Codex。继续生成吗？"):
        refresh("issue")

def bind_mac():
    if messagebox.askokcancel("添加 Mac","此码供 Mac 安装程序输入，会替换旧 macOS 绑定。继续吗？"):
        refresh("mac")

def forget():
    if messagebox.askokcancel("撤销配对","撤销所有扫码或手输码绑定，并作废待用码？静态手机令牌仍有效。"):
        refresh("revoke")

def update(action,data):
    global fetching,expires,next_check
    fetching=False
    next_check=time.monotonic()+5
    for b in (pair,mac):b.config(state="normal")
    if action=="status" or data is None:quota_card.show(data.get("quota") if data else None)
    if data is None:
        status.config(text="中继暂时无法连接 · 正在重试",fg="#ab591c")
        for card in cards:card.show(None)
        return
    online=data["online"]
    for card in cards:card.show(online)
    status.config(text="Windows 本机  ·  "+(data.get("_via") or "中继已连接"),fg=ACCENT)
    tray.title="Nexus · 远程设备"
    revoke.config(state="normal" if data["paired"] or data["pending"] else "disabled")
    if action in ("issue","mac"):
        panel.mac=action=="mac"
        code=data["code"]
        qr=qrcode.QRCode(box_size=6,border=4)
        qr.add_data("nexus-pair:"+code)
        qr.make(fit=True)
        picture.image=ImageTk.PhotoImage(qr.make_image().convert("RGB"))
        picture.config(image=picture.image if not panel.mac else "")
        digits.config(text="  ".join(code[i:i+4] for i in range(0,12,4)))
        expires=time.monotonic()+118
        panel.title("添加 Mac" if panel.mac else "绑定手机")
        panel.deiconify()
        panel.lift()
    if not data["pending"]:
        panel.withdraw()
        expires=0

def tick():
    global retry,expires
    if win32event.WaitForSingleObject(signal,0)==0:show()
    now=time.monotonic()
    if enabled and now>=retry and (not proc or not proc.is_running()):
        retry=now+15
        start()
    while not results.empty():
        action,data=results.get()
        update(action,data)
    if expires:
        left=max(0,int(expires-now))
        hint.config(text=(("在 Mac 配对窗口输入" if panel.mac else "手机 → 连接设置 → 绑定远程设备")+f" · {left} 秒") if left else "配对码已过期")
        if not left:panel.withdraw();expires=0
    if now>=next_check and root.state()=="normal":refresh()
    root.after(300,tick)

ctypes.windll.user32.SetProcessDPIAware()
root=tk.Tk()
root.title(TITLE)
root.config(bg=BG,padx=22,pady=18)
root.resizable(False,False)
root.protocol("WM_DELETE_WINDOW",lambda:(panel.withdraw(),root.withdraw()))
root.option_add("*Font",("Microsoft YaHei UI",10))
def label(parent,text,size=10,color=INK,bold=False):
    return tk.Label(parent,text=text,bg=parent["bg"],fg=color,padx=0,pady=0,font=("Microsoft YaHei UI",size,"bold" if bold else "normal"))

scale=root.winfo_fpixels("1i")/96
def px(n):return round(n*scale)

def rounded(w,h,r,fill,edge):
    img=Image.new("RGB",(w*3,h*3),BG)
    ImageDraw.Draw(img).rounded_rectangle((0,0,w*3-1,h*3-1),r*3,fill,edge,width=3)
    return ImageTk.PhotoImage(img.resize((w,h),Image.Resampling.LANCZOS))

image=Image.open(HERE.with_name("Nexus.png")).convert("RGBA")
image.save(STORE/"Nexus.ico")
header=tk.Frame(root,bg=BG)
header.pack(fill="x")
logo=ImageTk.PhotoImage(image.resize((px(46),px(46)),Image.Resampling.LANCZOS))
tk.Label(header,image=logo,bg=BG).pack(side="left",padx=(0,12))
label(header,"Nexus",18,bold=True).pack(anchor="w")
status=label(header,"正在连接中继…",9,MUTED)
status.pack(anchor="w")

class QuotaCard(tk.Canvas):
    def __init__(self):
        super().__init__(root,width=px(408),height=px(116),bg=BG,highlightthickness=0,
                         cursor="hand2",takefocus=True)
        self.pack(pady=(px(12),0))
        self.face=rounded(px(408),px(116),px(12),"white","#e1e5eb")
        for event in ("<Button-1>","<Return>","<space>"):
            self.bind(event,self.details)
        self.show(None)

    def line(self,x,y,text,size=9,color=MUTED,bold=False,anchor="w"):
        self.create_text(px(x),px(y),text=text,fill=color,anchor=anchor,
                         font=("Microsoft YaHei UI",size,"bold" if bold else "normal"))

    def show(self,data):
        self.data=data
        self.delete("all")
        self.create_image(0,0,image=self.face,anchor="nw")
        self.line(16,19,"GPT 剩余额度",10,INK,True)
        if not data:
            self.line(16,61,"共享额度暂不可用")
            return
        self.line(392,19,f"{data['available']} / {data['total']} 个账号可用     明细 ›",anchor="e")
        for x,title,key in ((16,"5 小时","five"),(218,"7 天","week")):
            w=data[key]
            n=w["left"]
            color=MUTED if n is None else ACCENT if n>=40 else "#b56509" if n>=15 else "#c13641"
            self.line(x,49,title,10,INK)
            self.line(x+174,49,"—" if n is None else f"{n:g}%",15,color,True,"e")
            for length,ink in ((174,"#e8edf1"),(174*(n or 0)/100,color)):
                if length:
                    self.create_line(px(x+3),px(72),px(x+3+length*168/174),px(72),
                                     width=px(6),fill=ink,capstyle=tk.ROUND)
            note="待采样" if n is None else "暂无重置计划"
            if w["at"]:
                when=datetime.fromisoformat(w["at"]).astimezone()
                note=when.strftime("%m/%d %H:%M")+(" 解限" if w["release"] else " 重置")
            self.line(x,94,note)

    def details(self,_):
        if not self.data:return
        q=self.data
        lines=["共享账号    5 小时剩余    7 天剩余    状态"]
        def pct(n):return "—" if n is None else f"{n:g}%"
        for i,a in enumerate(q["accounts"],1):
            state="周额用尽" if a["state"]=="weekly_exhausted" else "不可用" if a["state"] else "待采样" if a["five"] is None else "可用"
            lines.append(f"账号 {i:02d}        {pct(a['five'])}             {pct(a['week'])}        {state}")
        lines.append("每分钟只同步 Sub2API 已有数据，不主动查询账号。")
        if q.get("fetched"):
            lines.append("快照同步  "+datetime.fromisoformat(q["fetched"]).astimezone().strftime("%m/%d %H:%M:%S"))
        if q["updated"]:
            lines.append("\n最近采样  "+datetime.fromisoformat(q["updated"]).astimezone().strftime("%m/%d %H:%M"))
        messagebox.showinfo("GPT 额度明细","\n".join(lines),parent=root)

quota_card=QuotaCard()

class DeviceCard(tk.Canvas):
    def __init__(self,title,phones=False):
        self.phones=phones
        heading=tk.Frame(root,bg=BG)
        heading.pack(fill="x",pady=(px(15),px(7)))
        label(heading,title,10,bold=True).pack(side="left")
        if phones:label(heading,"同一部手机可有多条记录",9,MUTED).pack(side="right")
        self.width=px(408)
        super().__init__(root,width=self.width,height=1,bg=BG,highlightthickness=0)
        self.pack()
        self.keys=[]
        self.show(None)

    def show(self,online):
        names={"default":"Windows","linux":"Linux","mac":"macOS","":"Android 1"}
        if online is not None:
            keys=[k for k in online if (not k or k.startswith("Android · "))==self.phones]
            self.keys=sorted(keys,key=lambda k:list(names).index(k) if k in names else 4)
        elif not self.keys:
            self.keys=[""] if self.phones else ["default"]
        self.delete("all")
        w,h=self.width,px(40*len(self.keys)+12)
        self.config(height=h)
        self.bg=rounded(w,h,px(12),"white","#e1e5eb")
        self.create_image(0,0,image=self.bg,anchor="nw")
        for i,key in enumerate(self.keys):
            y=px(26+40*i)
            if i:self.create_line(px(16),y-px(20),w-px(16),y-px(20),fill="#eff1f4")
            title=names.get(key,key.replace(" · "," "))
            note=("静态令牌" if not key else "配对授权") if self.phones else {"default":"本机","linux":"Linux"}.get(key,"")
            name=self.create_text(px(16),y,text=title,fill=INK,anchor="w",font=("Microsoft YaHei UI",10))
            self.create_text(self.bbox(name)[2]+px(10),y,text=note,fill=MUTED,anchor="w",font=("Microsoft YaHei UI",9))
            on=online and online.get(key)
            color=ACCENT if on else MUTED
            self.create_oval(w-px(59),y-px(3),w-px(53),y+px(3),outline=color,fill=color if on else "white")
            self.create_text(w-px(16),y,text="未知" if online is None else "在线" if on else "离线",
                             fill=color,anchor="e",font=("Microsoft YaHei UI",10))

cards=[DeviceCard("Codex 主机"),DeviceCard("手机授权记录",True)]
bar=tk.Frame(root,bg=BG)
bar.pack(fill="x",pady=px(14))
def button(parent,text,cmd,primary=False,width=128):
    fill=ACCENT if primary else "white"
    fg="white" if primary else INK
    face=rounded(px(width),px(36),px(8),fill,ACCENT if primary else "#dce1e8")
    b=tk.Button(parent,text=text,command=cmd,image=face,compound="center",cursor="hand2",
                relief="flat",borderwidth=0,highlightthickness=0,bg=BG,activebackground=BG,fg=fg,activeforeground=fg)
    b.image=face
    b.pack(side="left",expand=parent is bar)
    return b
pair=button(bar,"绑定手机",issue,True)
mac=button(bar,"添加 Mac",bind_mac)
revoke=button(bar,"撤销配对…",forget)
panel=tk.Toplevel(root,bg="white",padx=24,pady=20)
panel.withdraw()
panel.transient(root)
panel.protocol("WM_DELETE_WINDOW",panel.withdraw)
panel.resizable(False,False)
picture=label(panel,"")
picture.pack()
digits=label(panel,"",17,bold=True)
digits.pack(pady=(0,8))
hint=label(panel,"",9,MUTED)
hint.pack()
tk.Frame(root,bg="#dfe4eb",height=1).pack(fill="x")
footer=tk.Frame(root,bg=BG)
footer.pack(fill="x",pady=px(12))
control=button(footer,"停止本机",toggle,width=102)
login=tk.BooleanVar(value=startup.exists() and str(HERE) in shell.CreateShortcut(str(startup)).Arguments)
tk.Checkbutton(footer,text="登录 Windows 后自动启动",variable=login,command=toggle_login,bg=BG,fg=INK,activebackground=BG).pack(side="right")
label(root,"关闭窗口后继续在系统托盘运行",9,MUTED).pack(anchor="w")
if "--install" in sys.argv:
    login.set(True)
    toggle_login()
    shortcut(Path(shell.SpecialFolders("Desktop"))/"Nexus.lnk","")
icon=ImageTk.PhotoImage(image)
root.iconphoto(True,icon)
tray=pystray.Icon("Nexus",image,"Nexus · 远程设备",pystray.Menu(
    pystray.MenuItem("打开 Nexus",lambda:root.after(0,show),default=True),
    pystray.MenuItem("退出并停止本机",lambda:root.after(0,quit_app))))
version_text="Nexus "+json.loads(HERE.with_name("version.json").read_text())["version"]
version=label(root,version_text+" · 源码版",9,"#626870")
version.pack(anchor="w")
results=queue.Queue()
enabled=True
fetching=False
retry=next_check=expires=0
proc=None
if "--tray" in sys.argv:root.withdraw()
tray.run_detached()
root.after(0,tick)
root.mainloop()
