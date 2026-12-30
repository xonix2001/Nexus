"""Check the anonymous wire format using synthetic accounts only."""
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import quota_snapshot as snapshot
import sub2api_quota as q

now=datetime.now(timezone.utc)
raw=[dict(id=i,name=f"private-{i}",status="active",schedulable=True,
          credentials={"token":"private-secret"},
          extra={"codex_usage_updated_at":now.isoformat(),
                 "codex_5h_used_percent":20,"codex_7d_used_percent":weekly,
                 "codex_5h_reset_at":(now+timedelta(hours=1)).isoformat(),
                 "codex_7d_reset_at":(now+timedelta(days=1)).isoformat()})
     for i,weekly in enumerate((100,50),1)]
with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot,"ROOT",Path(tmp)), \
     patch.object(q,"load_config",return_value=("","")), patch.object(q,"_fetch_accounts",return_value=raw):
    snapshot.publish()
    path=Path(tmp)/"quota.json"
    data=json.loads(path.read_text())
    assert "private" not in path.read_text() and "account_id" not in path.read_text()
    assert data["five"]["left"]==40 and data["week"]["left"]==25
    assert data["available"]==1 and data["accounts"][0]["state"]=="weekly_exhausted"
    assert not data["five"]["release"] and data["week"]["gain"]==50
    with patch.object(q,"_http_get_json",return_value={"rate_limit":{"primary_window":{"used_percent":5},"secondary_window":{"used_percent":20}}}):
        snapshot.publish(refresh=True)
    snapshot.publish()
    assert json.loads(path.read_text())["five"]["left"]==95
    raw.clear()
    snapshot.publish()
    assert json.loads(path.read_text())["five"]["left"] is None
print("Anonymous quota, blocked capacity, cache and empty state PASS")

# Exercise the production HTTP paths against loopback fixtures only. A redirect
# must never upgrade a passive read to a real account probe.
import http.server
import threading
import time
import os
import urllib.parse

class API(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        url=urllib.parse.urlparse(self.path)
        args=urllib.parse.parse_qs(url.query)
        self.server.calls.append(url.path)
        if url.path=="/api/v1/admin/accounts":
            assert args["lite"]==["true"] and args["platform"]==["openai"] and args["type"]==["oauth"]
            if self.server.redirect:
                self.send_response(302)
                self.send_header("Location","/api/v1/admin/openai/accounts/7/quota")
                self.end_headers()
                return
            def row(i, **extra):
                return dict(dict(id=i,name="private",status="active",schedulable=True,platform="openai",
                                 type="oauth",extra={}),**extra)
            data=dict(items=[row(1),row(1),row(2),row(3,status="inactive"),row(4,schedulable=False),
                             row(5,expires_at="2020-01-01T00:00:00Z"),row(6,platform="other")],total=7)
        elif url.path=="/api/v1/admin/openai/accounts/1/quota":
            data=dict(rate_limit=dict(primary_window=dict(used_percent=12),secondary_window=dict(used_percent=18)))
        else:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(code=0,data=data)).encode())

api=http.server.ThreadingHTTPServer(("127.0.0.1",0),API)
api.calls=[]
api.redirect=False
threading.Thread(target=api.serve_forever,daemon=True).start()
try:
    with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot,"ROOT",Path(tmp)), \
         patch.object(q,"load_config",return_value=(f"http://127.0.0.1:{api.server_port}","test-only")):
        for _ in range(4):
            data=snapshot.publish()
            assert data["source"]=="passive" and data["refreshable_accounts"]==2
        api.redirect=True
        try:
            snapshot.publish()
            raise AssertionError("redirect was followed")
        except q.urllib.error.HTTPError as exc:
            assert exc.code==302
        api.redirect=False
        assert api.calls==["/api/v1/admin/accounts"]*5
        assert not (Path(tmp)/"quota-last-query").exists()
        result=snapshot.manual_result()
        assert result["result"]=="partial" and result["updated"]==result["failed"]==1
        assert "private" not in json.dumps(result)
        assert 298 < result["quota"]["manualUntil"]-time.time() <= 300
        with (Path(tmp)/"quota.lock").open('a') as lock:
            snapshot.fcntl.flock(lock,snapshot.fcntl.LOCK_EX)
            assert snapshot.manual_result()["result"]=="busy"
        assert snapshot.manual_result()["result"]=="cooldown"
        try:
            snapshot.publish(refresh=True)
            raise AssertionError("Linux UI must use the same cooldown")
        except snapshot.Cooldown:
            pass
        for _ in range(5):
            snapshot.publish()
        assert sorted(p for p in api.calls if p.endswith("/quota"))==[
            "/api/v1/admin/openai/accounts/1/quota","/api/v1/admin/openai/accounts/2/quota"]
        os.utime(Path(tmp)/"quota-last-query", (0,0))
        assert snapshot.manual_result()["result"]=="partial"
        assert sum(p.endswith("/quota") for p in api.calls)==4
        print("PASS passive reads, no redirects, eligible account deduplication, manual-only probes, persistent shared cooldown and lock")
finally:
    api.shutdown()
    api.server_close()
