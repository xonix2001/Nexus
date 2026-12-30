"""Linux loopback smoke test with throwaway state and a simulated Codex CLI."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

import websockets

ROOT = Path(__file__).resolve().parents[1]
MANAGE = [sys.executable, str(ROOT / "tools/manage.py")]


async def check(address, token):
    async with websockets.connect("ws://" + address + "/ws?v=3",
                                  extra_headers={"Authorization": "Bearer " + token}) as ws:
        while True:
            data = json.loads(await ws.recv())
            peer = next(d for d in data["devices"] if d["id"] == "default")
            if peer["session"]:
                break
        await ws.send(json.dumps({**peer, "payload": {"op": "ping"}}))
        assert json.loads(await ws.recv())["payload"]["type"] == "pong"


def main(folder):
    env = dict(HOME=str(folder), PATH=str(folder) + os.pathsep + os.defpath,
               PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.getenv("PYTHONPATH", ""))
    mock = folder / "codex"
    mock.write_text("""#!/usr/bin/env python3
import json, os, sys
assert not any(name.startswith(('AGENT_TOKEN','NEXUS_','PHONE_TOKEN','SUB2API_')) for name in os.environ)
for line in sys.stdin:
    packet=json.loads(line)
    if 'id' in packet:
        print(json.dumps(dict(id=packet['id'],result={'data':[]})),flush=True)
""")
    mock.chmod(0o700)
    def run(action):
        return subprocess.check_output(MANAGE + [action], cwd=folder, env=env)
    run("init")
    config = folder / ".config/org.nexus"
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        public, private = [str(s.getsockname()[1]) for s in (a, b)]
    for name in ("agent.env", "relay.env"):
        path = config / name
        path.write_text(path.read_text().replace(":9180", ":" + public).replace(":9181", ":" + private))
    env["NEXUS_PRIVATE_RELAY"] = "http://127.0.0.1:" + private
    processes = []
    try:
        for role in ("relay", "agent"):
            processes.append(subprocess.Popen(MANAGE + [role], cwd=folder, env=env))
        import time
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        address = "127.0.0.1:" + public
        for _ in range(60):
            try:
                opener.open("http://" + address + "/health", timeout=1).close()
                break
            except OSError:
                time.sleep(.05)
        code = json.loads(run("issue"))["code"]
        with opener.open("http://" + address + "/pair", code.encode(), timeout=3) as response:
            token = response.read().decode()
        asyncio.run(asyncio.wait_for(check(address, token), timeout=10))
        assert json.loads(run("status"))["paired"]
        assert not json.loads(run("revoke"))["paired"]
        print("PASS setup, relay, pairing, simulated CLI, agent round trip and revocation")
    finally:
        for process in reversed(processes):
            process.terminate()
            process.wait(timeout=5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp))
