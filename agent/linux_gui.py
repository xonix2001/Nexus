"""GTK control panel for a local relay and agent."""
import json
import math
from pathlib import Path
import subprocess
import sys
import threading
import time
from settings import post

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, GdkPixbuf, Pango

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import qrcode
import sub2api_quota
import quota_snapshot

AGENT = HERE
CONFIG = Path.home()/".config/org.nexus/desktop.env"
ICON = str(HERE/"Nexus.png")

def request(action):
    key = next(line.partition("=")[2].strip().strip('"') for line in CONFIG.read_text().splitlines()
               if line.startswith("NEXUS_DESKTOP_TOKEN="))
    return json.loads(post("/desktop?action="+action, token=key))

def systemctl(command):
    return subprocess.run(["systemctl","--user",command,"org.nexus.agent.service"],
                          capture_output=True, timeout=10).returncode == 0

def label(text, style="", xalign=0, **kwargs):
    widget = Gtk.Label(label=text, xalign=xalign, **kwargs)
    if style:
        widget.get_style_context().add_class(style)
    return widget

def box(vertical=False, spacing=10):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=spacing)

class Panel(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Nexus · 远程设备", resizable=False)
        self.set_icon_from_file(ICON)
        self.set_default_size(470, -1)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            .headline { font-size: 21px; font-weight: bold; }
            .section { font-size: 13px; font-weight: bold; }
            .note { font-size: 12px; opacity: 0.72; }
            .online { color: #149579; font-weight: bold; }
            .warn { color: #c26d00; font-weight: bold; }
            .low { color: #cf2a2a; font-weight: bold; }
            .muted-value { font-weight: bold; opacity: 0.72; }
            .quota-meta { font-size: 12px; opacity: 0.76; }
            .quota-value { font-size: 29px; font-weight: bold; font-feature-settings: "tnum"; }
            .quota-tile { padding: 10px 12px; border-radius: 12px; background-color: alpha(@theme_fg_color,0.045); }
            .quota-caption { font-size: 12px; font-weight: bold; }
            .quota-num { font-size: 12px; font-feature-settings: "tnum"; }
            .quota-state { font-size: 11px; font-weight: bold; }
            .quota-btn { font-size: 11px; padding: 2px 10px; min-height: 24px; border-radius: 6px; }
            .quota-bar trough { min-height: 7px; border-radius: 4px; background-image: none; background-color: alpha(@theme_fg_color,0.10); border: none; }
            .quota-bar progress { min-height: 7px; border-radius: 4px; background-image: none; border: none; }
            .quota-ok progress { background-color: #149579; }
            .quota-warn progress { background-color: #e79729; }
            .quota-low progress { background-color: #dc2626; }
            .quota-none progress { background-color: alpha(@theme_fg_color,0.22); }
            .code { font-size: 23px; font-family: monospace; font-weight: bold; }
            .card { background-color: @theme_base_color; border: 1px solid alpha(@theme_fg_color,0.12);
                    padding: 14px; border-radius: 12px; }
        """)
        Gtk.StyleContext.add_provider_for_screen(self.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        content = box(True, 12)
        content.set_border_width(22)
        # Keep pairing codes and controls reachable when account details expand.
        viewport = Gtk.ScrolledWindow()
        viewport.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        viewport.set_propagate_natural_height(True)
        display = self.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        viewport.set_max_content_height(max(320, monitor.get_workarea().height - 100))
        viewport.add(content)
        self.add(viewport)
        header = box()
        header.add(Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(ICON,48,48,True)))
        title = box(True, 2)
        title.add(label("Nexus", "headline"))
        self.status = label("正在读取本机中继…", "note")
        title.add(self.status)
        header.add(title)
        content.add(header)
        quota_header = box(spacing=8)
        self.quota_heading = label("GPT 额度", "section")
        self.quota_count = label("", "quota-meta")
        quota_header.add(self.quota_heading)
        quota_header.add(self.quota_count)
        self.quota_refresh_btn = Gtk.Button(label="刷新真实额度")
        self.quota_refresh_btn.get_style_context().add_class("quota-btn")
        self.quota_refresh_btn.set_tooltip_text("仅在确认后向账号查询，所有设备共用 5 分钟间隔")
        self.quota_refresh_btn.connect("clicked", self.confirm_quota)
        quota_header.pack_end(self.quota_refresh_btn, False, False, 0)

        quota_card = box(True, 8)
        quota_card.get_style_context().add_class("card")
        quota_card.add(quota_header)
        meters = box(spacing=10)
        meters.set_homogeneous(True)
        quota_card.add(meters)
        self.quota_5h = self._build_quota_meter("5 小时剩余")
        self.quota_7d = self._build_quota_meter("7 天剩余")
        meters.add(self.quota_5h["box"])
        meters.add(self.quota_7d["box"])
        self.quota_expander = Gtk.Expander(label="账号明细")
        self.quota_expander.set_expanded(False)
        self.quota_expander.connect("notify::expanded", lambda *_: GLib.idle_add(self.resize, 470, 1))
        self.quota_details = box(True, 4)
        self.quota_details.set_margin_top(6)
        details_scroll = self.details_scroll = Gtk.ScrolledWindow()
        details_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        details_scroll.set_propagate_natural_height(True)
        details_scroll.set_max_content_height(160)
        details_scroll.add(self.quota_details)
        self.quota_expander.add(details_scroll)
        quota_card.add(self.quota_expander)
        self.quota_footer = label("正在读取 sub2api 额度快照…", "quota-meta")
        self.quota_footer.set_line_wrap(True)
        self.quota_footer.set_max_width_chars(44)
        quota_card.add(self.quota_footer)
        content.add(quota_card)
        self.cards = []
        for heading in ("Codex 主机", "手机授权记录  ·  同一部手机可能有多条记录"):
            content.add(label(heading, "section"))
            card = box(True)
            card.get_style_context().add_class("card")
            self.cards.append(card)
            content.add(card)
        self.buttons = box()
        self.buttons.set_homogeneous(True)
        content.add(self.buttons)
        for title, action in [("绑定手机","issue"),("添加 Mac","mac"),("撤销配对…","revoke")]:
            button = Gtk.Button(label=title)
            button.connect("clicked", lambda _, a=action: self.run_action(a))
            if action == "issue":
                button.get_style_context().add_class("suggested-action")
            self.buttons.add(button)
        self.code = box(True, 5)
        self.code.set_halign(Gtk.Align.CENTER)
        self.code.set_no_show_all(True)
        content.add(self.code)
        content.add(Gtk.Separator())
        footer = box()
        self.toggle = Gtk.Button(label="启动本机")
        self.toggle.connect("clicked",lambda _: self.run_action("stop" if self.running else "start"))
        footer.add(self.toggle)
        footer.add(label("开机启动代理"))
        self.boot = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.boot.connect("notify::active",self.autostart)
        footer.add(self.boot)
        content.add(footer)
        content.add(label("关闭窗口不影响后台服务。绑定手机后可完全控制所有主机。","note"))
        self.busy = self.running = self.setting = False
        self.quota_busy = False
        self.quota_data = None
        self.until = 0
        self.last = None
        self.timer = GLib.timeout_add_seconds(4,self.refresh)
        self.quota_timer = GLib.timeout_add_seconds(60,self.refresh_quota)
        self.connect("destroy",self._on_destroy)
        self.show_all()
        self.refresh()
        self.refresh_quota()

    def _on_destroy(self, _):
        GLib.source_remove(self.timer)
        GLib.source_remove(self.quota_timer)

    def _build_quota_meter(self, title):
        wrap = box(True, 5)
        wrap.get_style_context().add_class("quota-tile")
        wrap.add(label(title, "quota-caption"))
        value = label("—", "quota-value")
        wrap.add(value)
        bar = Gtk.ProgressBar()
        bar.get_style_context().add_class("quota-bar")
        wrap.add(bar)
        note = label("正在读取…", "quota-meta")
        wrap.add(note)
        return {"box": wrap, "value": value, "bar": bar, "note": note}

    def _show_window(self, meter, window):
        pct = window["remaining_percent"]
        self._set_meter_style(meter, pct)
        meter["value"].set_text("待采样" if pct is None else f"{pct:.1f}%")
        info = []
        if pct is not None:
            info.append(f"等效剩余 {window['equivalent_remaining']:.2f} / {window['capacity_accounts']} 个账号")
        release = window.get("next_release")
        events = [e for e in (release, window["next_reset"]) if e]
        note = "暂无重置计划" if pct is not None else "点击刷新获取额度"
        for index, event in enumerate(sorted(events, key=lambda e: e["seconds"])):
            action = "解限" if event is release else "重置"
            when = sub2api_quota.format_short_time(event["at"])
            if index == 0:
                note = f"{when}  {action}"
                gain = window.get("release_gain_percent")
                if gain:
                    note += f"  +{gain:g}%"
            info.append(f"{event['account_name']} · {sub2api_quota.format_duration(event['seconds'])}{action}")
        meter["note"].set_text(note)
        meter["box"].set_tooltip_text("\n".join(info) or None)

    def _set_meter_style(self, meter, remaining_pct):
        val_ctx = meter["value"].get_style_context()
        bar_ctx = meter["bar"].get_style_context()
        for cls in ("online", "warn", "low", "muted-value"):
            val_ctx.remove_class(cls)
        for cls in ("quota-ok", "quota-warn", "quota-low", "quota-none"):
            bar_ctx.remove_class(cls)
        if remaining_pct is None:
            val_ctx.add_class("muted-value")
            bar_ctx.add_class("quota-none")
            meter["bar"].set_fraction(0.0)
            return
        if remaining_pct >= 40.0:
            val_ctx.add_class("online")
            bar_ctx.add_class("quota-ok")
        elif remaining_pct >= 15.0:
            val_ctx.add_class("warn")
            bar_ctx.add_class("quota-warn")
        else:
            val_ctx.add_class("low")
            bar_ctx.add_class("quota-low")
        meter["bar"].set_fraction(max(0.0, min(1.0, remaining_pct / 100.0)))

    def confirm_quota(self, _):
        count = (self.quota_data or {}).get("refreshable_accounts")
        if count == 0 or self.quota_busy:
            return
        target = f"{count} 个账号" if count else "可用账号"
        if self.confirm(f"通过 Sub2API 查询{target}的真实额度？\n所有设备共用 5 分钟的查询间隔。"):
            self.refresh_quota(active=True)

    def quota_button(self):
        remaining = max(0, math.ceil(quota_snapshot.manual_until() - time.time()))
        enabled = (self.quota_data or {}).get("refreshable_accounts") != 0
        self.quota_refresh_btn.set_sensitive(enabled and not remaining)
        self.quota_refresh_btn.set_label(f"{(remaining+59)//60} 分钟后可查" if remaining else "刷新真实额度")

    def refresh_quota(self, active=False):
        if self.quota_busy:
            return True
        self.quota_busy = True
        if active:
            self.quota_refresh_btn.set_sensitive(False)
            self.quota_refresh_btn.set_label("刷新中…")
        def worker():
            data = None
            error = ""
            try:
                data = quota_snapshot.publish(refresh=active)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)[:100]
            GLib.idle_add(self.update_quota, data, error, active)
        threading.Thread(target=worker, daemon=True).start()
        return True

    def update_quota(self, data, error, active=False):
        self.quota_busy = False
        if data is None:
            self.quota_button()
            if active and error:
                self.quota_footer.set_text("未刷新真实额度 · " + error)
                return
            if self.quota_data is None:
                self.quota_heading.set_text("GPT 额度")
                for meter in (self.quota_5h, self.quota_7d):
                    self._set_meter_style(meter, None)
                    meter["value"].set_text("--")
                    meter["note"].set_text("暂时无法读取")
                self.quota_expander.set_label("账号明细 (0)")
            self.quota_footer.set_text(
                f"sub2api 读取失败：{error or '请检查服务配置'}"
            )
            return
        self.quota_data = data
        self.quota_button()
        total = data["total_accounts"]
        self.quota_count.set_text(f"{data['available_accounts']} / {total} 个账号可用")
        self._show_window(self.quota_5h, data["five_hour"])
        self._show_window(self.quota_7d, data["seven_day"])
        summary = ["账号明细"]
        for key, title in (("blocked_weekly_accounts", "周额度用尽"),
                           ("blocked_other_accounts", "暂不可用"), ("unknown_accounts", "待采样")):
            if data[key]:
                summary.append(f"{data[key]} 个{title}")
        self.quota_expander.set_label("   ·   ".join(summary))
        for child in self.quota_details.get_children():
            child.destroy()
        if not total:
            self.quota_details.add(label("未检测到 OpenAI OAuth 账号", "quota-meta"))
        else:
            grid = Gtk.Grid(column_spacing=14, row_spacing=6)
            self.quota_details.add(grid)
            for col, title in enumerate(("账号", "5 小时剩余", "7 天剩余", "状态")):
                grid.attach(label(title, "quota-meta", xalign=int(col > 0)), col, 0, 1, 1)
            for i, acc in enumerate(data["accounts"], 1):
                title = acc["name"]
                if data["mixed_plans"]:
                    title += " · " + acc["plan_type"]
                name = label(title, "quota-num", hexpand=True, ellipsize=Pango.EllipsizeMode.END)
                name.set_max_width_chars(14)
                name.set_tooltip_text(title)
                grid.attach(name, 0, i, 1, 1)
                for col, key in enumerate(("5h", "7d"), 1):
                    pct = acc[f"effective_{key}_remaining_percent"]
                    value = label("—" if pct is None else f"{pct:g}%", "quota-num", xalign=1)
                    reset = sub2api_quota.format_short_time(acc[f"reset_{key}_at"])
                    value.set_tooltip_text(f"窗口重置  {reset}")
                    grid.attach(value, col, i, 1, 1)
                state = label(acc["block_reason"] or "可用", "online" if acc["available_now"] else "warn", xalign=1)
                state.get_style_context().add_class("quota-state")
                if acc["blocked_until"]:
                    state.set_tooltip_text("预计解限  " + sub2api_quota.format_short_time(acc["blocked_until"]))
                grid.attach(state, 3, i, 1, 1)
        self.quota_details.show_all()
        self.details_scroll.set_min_content_height(min(155, self.quota_details.get_preferred_height()[1]))

        src_label = {"live": "实时查询", "mixed": "部分实时", "passive": "快照"}.get(
            data["source"], data["source"]
        )
        stamp = sub2api_quota.format_short_time(data["newest_updated_at"])
        oldest = sub2api_quota.format_short_time(data["oldest_updated_at"])
        stamp_text = f"{oldest}–{stamp}" if oldest != stamp else stamp
        footer = f"{src_label}采样 {stamp_text} · 每分钟只同步 Sub2API 已有数据"
        if data.get("mixed_plans"):
            footer += f" · 含混合套餐（{'/'.join(data['plan_types'])}，等权）"
        if data.get("refresh_errors"):
            footer += f" · {len(data['refresh_errors'])} 个账号实时刷新失败"
        elif active and error:
            footer += f" · {error}"
        self.quota_footer.set_text(footer)

    def confirm(self, message):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.OK_CANCEL, text=message)
        result = dialog.run()
        dialog.destroy()
        return result == Gtk.ResponseType.OK

    def autostart(self, button, _):
        if not self.setting:
            self.run_action("enable" if button.get_active() else "disable")

    def run_action(self, action):
        if action == "revoke" and not self.confirm("撤销所有扫码和手动配对的手机，并作废待用码？\n静态令牌仍然有效。"):
            return
        if action == "stop" and not self.confirm("停止 Linux 代理？本机正在执行的远程任务可能中断。"):
            return
        self.refresh(action)

    def refresh(self, action="status"):
        if not self.quota_busy:
            self.quota_button()
        if self.busy:
            return True
        self.busy = True
        self.buttons.set_sensitive(False)
        self.toggle.set_sensitive(False)
        self.boot.set_sensitive(False)
        def worker():
            data = None
            error = ""
            try:
                if action in ("start","stop","enable","disable"):
                    if not systemctl(action):
                        error = "本机服务操作失败"
                data = request(action if action in ("issue","mac","revoke") else "status")
            except (OSError,ValueError,StopIteration,subprocess.TimeoutExpired):
                error = "无法完成操作，请检查本机中继"
            try:
                running, enabled = systemctl("is-active"), systemctl("is-enabled")
            except (OSError,subprocess.TimeoutExpired):
                running = enabled = False
                error = "无法读取本机服务"
            GLib.idle_add(self.update, action, data, running, enabled, error)
        threading.Thread(target=worker,daemon=True).start()
        return True

    def update(self, action, data, running, enabled, error):
        self.busy = False
        self.running = running
        self.toggle.set_label("停止本机" if running else "启动本机")
        self.toggle.set_sensitive(True)
        self.setting = True
        self.boot.set_active(enabled)
        self.setting = False
        self.boot.set_sensitive(True)
        self.buttons.set_sensitive(data is not None)
        version = json.loads((AGENT/"version.json").read_text())["version"]
        self.status.set_text( "Linux  ·  "+(error or "本机中继已连接")+"  ·  代理 "+version)
        online = data["online"] if data else {}
        if self.last != online:
            self.last = online
            for card in self.cards:
                for child in card.get_children():
                    child.destroy()
                if not data:
                    card.add(label("暂时无法获取状态","note"))
            names = {"default":"默认主机","linux":"Linux","mac":"macOS",
                     "":"Android 1  ·  静态令牌"}
            for key in sorted(online,key=lambda k:(list(names).index(k) if k in names else 4,k)):
                phone = not key or key.startswith("Android · ")
                row = box()
                row.add(label(names.get(key,key.replace(" · "," ")+"  ·  配对授权" if phone else key)))
                row.pack_end(label("●  在线" if online[key] else "○  离线","online" if online[key] else "note"),False,False,0)
                self.cards[int(phone)].add(row)
            for card in self.cards:
                card.show_all()
        if not data or not data["pending"] or "code" in data or time.monotonic()>=self.until:
            self.code.hide()
            for child in self.code.get_children():
                child.destroy()
        if data and "code" in data:
            digits = data["code"]
            self.until = time.monotonic()+118
            if action == "issue":
                qr = qrcode.make("nexus-pair:"+digits,box_size=5,border=4).convert("RGB")
                pix = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(qr.tobytes()),GdkPixbuf.Colorspace.RGB,
                                                     False,8,qr.width,qr.height,qr.width*3)
                self.code.add(Gtk.Image.new_from_pixbuf(pix))
            self.code.add(label(" ".join(digits[i:i+4] for i in range(0,12,4)),"code",selectable=True))
            self.code.add(label(("手机扫码或输入" if action=="issue" else "在 Mac 上输入")+" · 两分钟内有效","note"))
            for child in self.code.get_children():
                child.show()
            self.code.show()

def activate(app):
    (app.get_active_window() or Panel(app)).present()

if __name__=="__main__":
    app = Gtk.Application(application_id="org.nexus.Linux")
    app.connect("activate",activate)
    sys.exit(app.run())
