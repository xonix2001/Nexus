"""Local setup and control. Secrets stay in role-specific files outside the checkout."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from settings import child_env, post

CONFIG = Path.home() / ".config/org.nexus"


def initialize():
    if CONFIG.resolve().is_relative_to(ROOT):
        raise SystemExit("Use a home directory outside the source tree")
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    if CONFIG.is_symlink() or CONFIG.stat().st_mode & 0o077:
        raise SystemExit("Expected a private directory (0700)")
    if any((CONFIG / name).exists() for name in ("relay.env", "agent.env", "desktop.env", "phones.json", "phones.json.mac")):
        raise SystemExit("Already initialized. No files changed.")
    agent, phone, admin = (secrets.token_hex(32) for _ in range(3))
    groups = {
        "relay": dict(PHONE_TOKEN=phone, AGENT_TOKEN=agent, NEXUS_DESKTOP_TOKEN=admin,
                      NEXUS_PRIVATE_ADDR="127.0.0.1:9181", NEXUS_PUBLIC_ADDR="127.0.0.1:9180",
                      NEXUS_PAIR_FILE=str(CONFIG / "phones.json"), NEXUS_UPSTREAM_URL="",
                      NEXUS_DIRECT_PORT="0"),
        "agent": dict(AGENT_TOKEN=agent, NEXUS_PRIVATE_RELAY="http://127.0.0.1:9181"),
        "desktop": dict(NEXUS_DESKTOP_TOKEN=admin),
    }
    for role, values in groups.items():
        with (CONFIG / (role + ".env")).open("x") as out:
            for key, value in values.items():
                print(f"{key}={value}", file=out)
    print("Created relay.env, agent.env and desktop.env in ~/.config/org.nexus")


def read(role):
    path = CONFIG / (role + ".env")
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise SystemExit("Expected a private config file (0600)")
    values = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not (key in {"AGENT_TOKEN", "PHONE_TOKEN"} or key.startswith(("AGENT_TOKEN_", "NEXUS_"))):
            raise SystemExit("Unknown configuration entry")
        values[key] = value.strip()
    return values


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "relay", "agent", "issue", "mac", "status", "revoke"])
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "init":
        initialize()
    elif args.action == "relay":
        binary = ROOT / "build/nexus-relay"
        os.execve(binary, [str(binary)], {**child_env(), **read("relay")})
    elif args.action == "agent":
        if Path.cwd().is_relative_to(ROOT):
            raise SystemExit("Start the agent from a separate project directory")
        os.execve(sys.executable, [sys.executable, str(ROOT / "agent/nexus.py"), "--local-relay"],
                  {**child_env(), **read("agent")})
    else:
        token = read("desktop")["NEXUS_DESKTOP_TOKEN"]
        data = json.loads(post("/desktop?action=" + args.action, token=token))
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
