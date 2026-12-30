"""Publish a small, anonymous snapshot for paired Nexus clients on Linux."""
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

import sub2api_quota as quota

ROOT = Path.home()/".local/state/org.nexus"
MANUAL_INTERVAL = 300


class Cooldown(RuntimeError):
    def __init__(self, seconds):
        self.seconds = seconds
        super().__init__(f"已限制重复查询，请在 {seconds} 秒后再试")


def summary(data):
    def window(row):
        release = row.get("next_release")
        events = [e for e in (release, row["next_reset"]) if e]
        event = min(events, key=lambda e: e["seconds"], default=None)
        return dict(left=row["remaining_percent"], sampled=row["capacity_accounts"],
                    at=event["at"] if event else None, release=bool(event and event is release),
                    gain=row.get("release_gain_percent"))

    return dict(version=1, fetched=data["fetched_at"], updated=data["newest_updated_at"],
                source=data["source"], refreshable=data["refreshable_accounts"],
                manualUntil=data.get("manual_until", 0),
                oldest=data["oldest_updated_at"], available=data["available_accounts"],
                total=data["total_accounts"], five=window(data["five_hour"]),
                week=window(data["seven_day"]), mixed=data["mixed_plans"],
                accounts=[dict(five=a["effective_5h_remaining_percent"],
                               week=a["effective_7d_remaining_percent"],
                               state=a["block_code"], until=a["blocked_until"])
                          for a in data["accounts"]])


def write(name, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, delete=False) as f:
        try:
            json.dump(value, f, default=datetime.isoformat, allow_nan=False)
            f.close()
            os.replace(f.name, ROOT/name)
        finally:
            Path(f.name).unlink(missing_ok=True)


def manual_until():
    marker = ROOT/"quota-last-query"
    try:
        return marker.stat().st_mtime + MANUAL_INTERVAL
    except FileNotFoundError:
        return 0


def reserve_query():
    # Called under quota.lock immediately before contacting any account.
    # Keep the reservation across crashes, timeouts, failures and reconnects.
    remaining = math.ceil(manual_until() - time.time())
    if remaining > 0:
        raise Cooldown(remaining)
    (ROOT/"quota-last-query").touch(mode=0o600)


def publish(*, refresh=False, config_path=None):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT/"quota.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if refresh else 0))
        cache = {}
        # A recent manual refresh takes precedence over older account samples.
        path = ROOT/"quota-live.json"
        if path.exists():
            for key, reading in json.loads(path.read_text()).items():
                for field in ("updated_at", "reset_5h", "reset_7d"):
                    if reading[field]:
                        reading[field] = datetime.fromisoformat(reading[field])
                now = datetime.now().astimezone()
                if 0 <= (now-reading["updated_at"]).total_seconds() < MANUAL_INTERVAL and all(
                        not reading[k] or reading[k] > now for k in ("reset_5h", "reset_7d")):
                    cache[int(key)] = reading
        data = quota.get_pooled_quota(refresh=refresh, cached_live=cache, config_path=config_path,
                                     before_refresh=reserve_query)
        data["manual_until"] = manual_until()
        if refresh or path.exists():
            write(path.name, cache)
        write("quota.json", summary(data))
        return data


def manual_result():
    """Only the anonymous fields may cross the paired device connection."""
    try:
        data = publish(refresh=True)
    except Cooldown as exc:
        return dict(result="cooldown", wait=exc.seconds)
    except BlockingIOError:
        return dict(result="busy")
    except (OSError, ValueError, RuntimeError):
        return dict(result="failed")
    updated, errors = data["refreshed_accounts"], len(data["refresh_errors"])
    result = ("partial" if updated else "failed") if errors else ("ok" if updated else "empty")
    return dict(result=result, updated=updated, failed=errors, quota=summary(data))


if __name__ == "__main__":
    if sys.argv[1:] == ["--manual"]:
        print(json.dumps(manual_result(), allow_nan=False))
    elif len(sys.argv) == 1:
        publish()
    else:
        raise SystemExit("Usage: quota_snapshot.py [--manual]")
