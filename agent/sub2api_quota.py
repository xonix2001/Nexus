"""Aggregate OpenAI OAuth (Codex) 5-hour and weekly quota pools from local sub2api.

Reusable pure-stdlib module for Nexus clients (Linux GUI, CLI, or future bridges).
Defaults to passive reads from sub2api's local accounts snapshot (zero upstream calls).
Pass ``refresh=True`` (or ``--refresh`` on CLI) to query live upstream quotas via
``GET /api/v1/admin/openai/accounts/{id}/quota``.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from settings import origin
DEFAULT_URL = ""
DEFAULT_CONFIG = Path.home() / ".config/org.nexus/sub2api.env"
DEFAULT_PLATFORM = "openai"
DEFAULT_ACCOUNT_TYPE = "oauth"
FIVE_HOUR_SECONDS = 5 * 3600
SEVEN_DAY_SECONDS = 7 * 86400

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Never follow a redirect from the passive list to an active endpoint, or
# forward the local admin header to another origin.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def load_config(config_path: Path | None = None) -> tuple[str, str]:
    """Return ``(base_url, admin_api_key)`` from env vars or ``~/.config/org.nexus/sub2api.env``."""
    cfg_path = config_path or DEFAULT_CONFIG
    file_env = _load_env_file(cfg_path)
    base_url = (
        os.environ.get("SUB2API_URL")
        or file_env.get("SUB2API_URL")
        or DEFAULT_URL
    ).rstrip("/")
    api_key = (
        os.environ.get("SUB2API_ADMIN_KEY")
        or file_env.get("SUB2API_ADMIN_KEY")
        or ""
    ).strip()
    if not api_key:
        raise RuntimeError(f"缺少 SUB2API_ADMIN_KEY，请检查 {cfg_path}")
    return origin(base_url), api_key


def _http_get_json(url: str, api_key: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "x-api-key": api_key,
            "Accept": "application/json",
            "User-Agent": "Nexus-Quota/1.0",
        },
    )
    with LOCAL_OPENER.open(req, timeout=timeout) as resp:
        payload = json.load(resp)
    if isinstance(payload, dict) and "code" in payload and payload["code"] != 0:
        msg = payload.get("message") or f"API error code {payload['code']}"
        raise RuntimeError(str(msg))
    return payload.get("data") if isinstance(payload, dict) and "data" in payload else payload


def _parse_ts(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return datetime.fromtimestamp(float(value), tz=timezone.utc).astimezone()
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def _iso_or_none(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt is not None else None


def _clamp_percent(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num < 0.0:
        return 0.0
    if num > 100.0:
        return 100.0
    return num


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _pick_reset_at(
    reset_at_raw: Any,
    reset_after_raw: Any,
    updated_at: datetime | None,
    now: datetime,
) -> datetime | None:
    dt = _parse_ts(reset_at_raw)
    if dt is not None:
        return dt
    secs = _to_int(reset_after_raw)
    if secs and secs > 0:
        base = updated_at or now
        return datetime.fromtimestamp(base.timestamp() + secs, tz=timezone.utc).astimezone()
    return None


def _normalize_window(
    used_percent: float | None,
    reset_at: datetime | None,
    now: datetime,
) -> tuple[float | None, int | None, bool]:
    """Return ``(used_percent, remaining_seconds, expired_reset)``."""
    if used_percent is None:
        return None, None, False
    if reset_at is not None:
        rem = int(reset_at.timestamp() - now.timestamp())
        if rem <= 0:
            return 0.0, 0, True
        return used_percent, rem, False
    return used_percent, None, False


def _extract_passive_windows(
    extra: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    updated_at = _parse_ts(extra.get("codex_usage_updated_at"))
    reset_5h = _pick_reset_at(
        extra.get("codex_5h_reset_at"),
        extra.get("codex_5h_reset_after_seconds"),
        updated_at,
        now,
    )
    reset_7d = _pick_reset_at(
        extra.get("codex_7d_reset_at"),
        extra.get("codex_7d_reset_after_seconds"),
        updated_at,
        now,
    )
    used_5h, rem_5h, expired_5h = _normalize_window(
        _clamp_percent(extra.get("codex_5h_used_percent")), reset_5h, now
    )
    used_7d, rem_7d, expired_7d = _normalize_window(
        _clamp_percent(extra.get("codex_7d_used_percent")), reset_7d, now
    )
    return {
        "source": "passive",
        "updated_at": updated_at,
        "used_5h": used_5h,
        "reset_5h": None if expired_5h else reset_5h,
        "remaining_seconds_5h": rem_5h,
        "used_7d": used_7d,
        "reset_7d": None if expired_7d else reset_7d,
        "remaining_seconds_7d": rem_7d,
        "limit_reached": None,
        "allowed": None,
        "reset_credits": None,
        "plan_type": None,
    }


def _match_live_window(
    rate_limit: dict[str, Any],
    target_seconds: int,
    fallback_key: str,
) -> dict[str, Any] | None:
    primary = rate_limit.get("primary_window")
    secondary = rate_limit.get("secondary_window")
    candidates = [w for w in (primary, secondary) if isinstance(w, dict)]
    for win in candidates:
        secs = _to_int(win.get("limit_window_seconds"))
        if secs and abs(secs - target_seconds) <= max(3600, int(target_seconds * 0.25)):
            return win
    fb = rate_limit.get(fallback_key)
    return fb if isinstance(fb, dict) else None


def _extract_live_windows(live_data: dict[str, Any], now: datetime) -> dict[str, Any]:
    fetched_at = _parse_ts(live_data.get("fetched_at")) or now
    rate_limit = live_data.get("rate_limit") or {}
    w5 = _match_live_window(rate_limit, FIVE_HOUR_SECONDS, "primary_window")
    w7 = _match_live_window(rate_limit, SEVEN_DAY_SECONDS, "secondary_window")

    reset_5h = (
        _pick_reset_at(w5.get("reset_at"), w5.get("reset_after_seconds"), fetched_at, now)
        if w5
        else None
    )
    reset_7d = (
        _pick_reset_at(w7.get("reset_at"), w7.get("reset_after_seconds"), fetched_at, now)
        if w7
        else None
    )
    used_5h, rem_5h, expired_5h = _normalize_window(
        _clamp_percent(w5.get("used_percent")) if w5 else None, reset_5h, now
    )
    used_7d, rem_7d, expired_7d = _normalize_window(
        _clamp_percent(w7.get("used_percent")) if w7 else None, reset_7d, now
    )
    credits_info = live_data.get("rate_limit_reset_credits") or {}
    return {
        "source": "live",
        "updated_at": fetched_at,
        "used_5h": used_5h,
        "reset_5h": None if expired_5h else reset_5h,
        "remaining_seconds_5h": rem_5h,
        "used_7d": used_7d,
        "reset_7d": None if expired_7d else reset_7d,
        "remaining_seconds_7d": rem_7d,
        "limit_reached": rate_limit.get("limit_reached"),
        "allowed": rate_limit.get("allowed"),
        "reset_credits": _to_int(credits_info.get("available_count")),
        "plan_type": live_data.get("plan_type") or None,
    }


def _fetch_accounts(
    base_url: str,
    api_key: str,
    platform: str = DEFAULT_PLATFORM,
    account_type: str = DEFAULT_ACCOUNT_TYPE,
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    matched = {}
    page = 1
    page_size = 100
    while page <= 10:
        # Filter at Sub2API as well as locally. Only read stored OpenAI OAuth
        # fields. In particular, /accounts/{id}/usage defaults to active probes.
        params = urllib.parse.urlencode(dict(platform=platform, type=account_type,
                                              lite="true", page=page, page_size=page_size))
        url = f"{base_url}/api/v1/admin/accounts?{params}"
        data = _http_get_json(url, api_key, timeout=timeout)
        items = (data or {}).get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("platform") == platform and item.get("type") == account_type:
                matched[int(item["id"])] = item
        total = _to_int((data or {}).get("total")) or len(items)
        if not items or page * page_size >= total:
            break
        page += 1
    return [matched[key] for key in sorted(matched)]


def _evaluate_account(
    raw: dict[str, Any],
    reading: dict[str, Any],
    now: datetime,
    error: str | None = None,
) -> dict[str, Any]:
    creds = raw.get("credentials") or {}
    status = str(raw.get("status") or "")
    schedulable = bool(raw.get("schedulable", False))
    plan_type = str(reading.get("plan_type") or creds.get("plan_type") or "unknown").lower()

    used_5h: float | None = reading["used_5h"]
    used_7d: float | None = reading["used_7d"]
    reset_5h: datetime | None = reading["reset_5h"]
    reset_7d: datetime | None = reading["reset_7d"]

    expires_at = _parse_ts(raw.get("expires_at"))
    temp_until = _parse_ts(raw.get("temp_unschedulable_until"))
    overload_until = _parse_ts(raw.get("overload_until"))
    rate_limit_until = _parse_ts(raw.get("rate_limit_reset_at"))
    live_allowed = reading.get("allowed")
    live_limit_reached = reading.get("limit_reached")

    # Determine whether the account is currently blocked from serving 5h capacity.
    block_code: str | None = None
    block_reason: str | None = None
    blocked_until: datetime | None = None

    if status != "active":
        block_code, block_reason = "disabled", f"状态 {status or '异常'}"
    elif not schedulable:
        block_code, block_reason = "disabled", "不可调度"
    elif expires_at is not None and now >= expires_at:
        block_code, block_reason, blocked_until = "expired", "账号已过期", None
    elif temp_until is not None and now < temp_until:
        block_code, block_reason, blocked_until = "temp_paused", "临时暂停", temp_until
    elif overload_until is not None and now < overload_until:
        block_code, block_reason, blocked_until = "overloaded", "过载冷却", overload_until
    elif used_7d is not None and used_7d >= 100.0:
        block_code, block_reason = "weekly_exhausted", "周限额已满"
        blocked_until = reset_7d or (
            rate_limit_until if rate_limit_until and now < rate_limit_until else None
        )
    elif used_5h is not None and used_5h >= 100.0:
        block_code, block_reason, blocked_until = "five_hour_exhausted", "5h 已满", reset_5h
    elif (
        reading["source"] == "live"
        and live_allowed is False
        and (live_limit_reached is True or live_limit_reached is None)
    ):
        block_code, block_reason = "rate_limited", "上游限流"
        blocked_until = reset_5h or reset_7d or rate_limit_until
    elif (
        reading["source"] != "live"
        and rate_limit_until is not None
        and now < rate_limit_until
    ):
        block_code, block_reason, blocked_until = "rate_limited", "限流冷却", rate_limit_until

    permanently_unavailable = block_code in ("disabled", "expired")
    blocked_for_5h = block_code is not None

    if used_5h is None:
        eff_5h_rem: float | None = 0.0 if blocked_for_5h else None
        eff_5h_used: float | None = 100.0 if blocked_for_5h else None
    elif blocked_for_5h:
        eff_5h_rem = 0.0
        eff_5h_used = 100.0
    else:
        eff_5h_rem = round(max(0.0, 100.0 - used_5h), 2)
        eff_5h_used = round(used_5h, 2)

    if used_7d is None:
        eff_7d_rem: float | None = 0.0 if permanently_unavailable else None
        eff_7d_used: float | None = 100.0 if permanently_unavailable else None
    elif permanently_unavailable:
        eff_7d_rem = 0.0
        eff_7d_used = 100.0
    else:
        eff_7d_rem = round(max(0.0, 100.0 - used_7d), 2)
        eff_7d_used = round(used_7d, 2)

    available_now = (not blocked_for_5h) and (used_5h is not None) and (eff_5h_rem or 0.0) > 0.0

    return {
        "id": int(raw["id"]),
        "name": str(raw.get("name") or f"#{raw['id']}"),
        "plan_type": plan_type,
        "status": status,
        "schedulable": schedulable,
        "source": reading["source"],
        "updated_at": _iso_or_none(reading["updated_at"]),
        "available_now": available_now,
        "block_code": block_code,
        "block_reason": block_reason,
        "blocked_until": _iso_or_none(blocked_until),
        "raw_5h_used_percent": round(used_5h, 2) if used_5h is not None else None,
        "raw_5h_remaining_percent": round(100.0 - used_5h, 2) if used_5h is not None else None,
        "effective_5h_used_percent": eff_5h_used,
        "effective_5h_remaining_percent": eff_5h_rem,
        "reset_5h_at": _iso_or_none(reset_5h),
        "raw_7d_used_percent": round(used_7d, 2) if used_7d is not None else None,
        "raw_7d_remaining_percent": round(100.0 - used_7d, 2) if used_7d is not None else None,
        "effective_7d_used_percent": eff_7d_used,
        "effective_7d_remaining_percent": eff_7d_rem,
        "reset_7d_at": _iso_or_none(reset_7d),
        "reset_credits": reading.get("reset_credits"),
        "error": error,
    }


def _next_event(
    items: list[tuple[datetime, dict[str, Any]]],
    now: datetime,
) -> dict[str, Any] | None:
    future = [(dt, acc) for dt, acc in items if dt > now]
    if not future:
        return None
    dt, acc = min(future, key=lambda pair: pair[0])
    return {
        "at": _iso_or_none(dt),
        "seconds": max(0, int(dt.timestamp() - now.timestamp())),
        "account_id": acc["id"],
        "account_name": acc["name"],
        "block_reason": acc.get("block_reason"),
    }


def get_pooled_quota(
    refresh: bool = False,
    config_path: Path | None = None,
    cached_live: dict[int, dict[str, Any]] | None = None,
    timeout: float = 10.0,
    before_refresh=None,
) -> dict[str, Any]:
    """Fetch and aggregate pooled 5h and 7d quotas across all OpenAI OAuth accounts.

    ``cached_live`` optionally stores prior live readings keyed by account ID so a
    passive poll never downgrades a fresher live snapshot back to an older passive one.
    """
    base_url, api_key = load_config(config_path)
    now = datetime.now(tz=timezone.utc).astimezone()
    raw_accounts = _fetch_accounts(base_url, api_key, timeout=min(timeout, 8.0))

    live_errors: dict[int, str] = {}
    fresh_live: dict[int, dict[str, Any]] = {}
    # One explicit action, at most one quota request per eligible account.
    # Automatic reads never enter this branch, even on stale or missing data.
    candidates = [int(a["id"]) for a in raw_accounts if
                  a.get("status") == "active" and a.get("schedulable") and
                  (not a.get("expires_at") or (_parse_ts(a["expires_at"]) or now) > now)]
    if refresh is True and candidates:
        if before_refresh:
            before_refresh()
        def _query_one(acc_id: int) -> tuple[int, dict[str, Any] | None, str | None]:
            try:
                data = _http_get_json(
                    f"{base_url}/api/v1/admin/openai/accounts/{acc_id}/quota",
                    api_key,
                    timeout=max(timeout, 15.0),
                )
                if not isinstance(data, dict):
                    return acc_id, None, "返回格式无效"
                reading = _extract_live_windows(data, now)
                if reading["used_5h"] is None and reading["used_7d"] is None:
                    return acc_id, None, "未返回可用窗口"
                return acc_id, reading, None
            except urllib.error.HTTPError as exc:
                return acc_id, None, f"HTTP {exc.code}"
            except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as exc:
                return acc_id, None, str(exc)[:80]

        with ThreadPoolExecutor(max_workers=min(2, len(candidates))) as pool:
            futures = [pool.submit(_query_one, acc_id) for acc_id in candidates]
            for fut in as_completed(futures):
                acc_id, reading, err = fut.result()
                if reading is not None:
                    fresh_live[acc_id] = reading
                elif err:
                    live_errors[acc_id] = err

    if cached_live is not None:
        for acc_id, reading in fresh_live.items():
            cached_live[acc_id] = reading

    accounts: list[dict[str, Any]] = []
    for raw in raw_accounts:
        acc_id = int(raw["id"])
        passive = _extract_passive_windows(raw.get("extra") or {}, now)
        candidate_live = fresh_live.get(acc_id) or (
            cached_live.get(acc_id) if cached_live else None
        )
        reading = passive
        if candidate_live is not None:
            live_ts = candidate_live.get("updated_at")
            passive_ts = passive.get("updated_at")
            if passive_ts is None or (live_ts is not None and live_ts >= passive_ts):
                reading = candidate_live
        accounts.append(_evaluate_account(raw, reading, now, error=live_errors.get(acc_id)))

    total = len(accounts)
    known_5h = [a for a in accounts if a["effective_5h_remaining_percent"] is not None]
    known_7d = [a for a in accounts if a["effective_7d_remaining_percent"] is not None]
    denom_5h = len(known_5h)
    denom_7d = len(known_7d)

    sum_5h_rem = sum(float(a["effective_5h_remaining_percent"]) for a in known_5h)
    sum_7d_rem = sum(float(a["effective_7d_remaining_percent"]) for a in known_7d)

    rem_5h_pct = round(sum_5h_rem / denom_5h, 1) if denom_5h else None
    used_5h_pct = round(100.0 - rem_5h_pct, 1) if rem_5h_pct is not None else None
    rem_7d_pct = round(sum_7d_rem / denom_7d, 1) if denom_7d else None
    used_7d_pct = round(100.0 - rem_7d_pct, 1) if rem_7d_pct is not None else None

    available_accounts = sum(1 for a in accounts if a["available_now"])
    blocked_weekly = sum(1 for a in accounts if a["block_code"] == "weekly_exhausted")
    blocked_other = sum(
        1 for a in accounts if a["block_code"] not in (None, "weekly_exhausted")
    )
    unknown_accounts = total - denom_5h

    next_5h_reset = _next_event(
        [
            (_parse_ts(a["reset_5h_at"]), a)
            for a in accounts
            if a["block_code"] is None
            and (a["raw_5h_used_percent"] or 0.0) > 0.0
            and _parse_ts(a["reset_5h_at"]) is not None
        ],
        now,
    )
    next_5h_release = _next_event(
        [
            (_parse_ts(a["blocked_until"]), a)
            for a in accounts
            if a["block_code"] is not None and _parse_ts(a["blocked_until"]) is not None
        ],
        now,
    )
    next_7d_reset = _next_event(
        [
            (_parse_ts(a["reset_7d_at"]), a)
            for a in accounts
            if a["block_code"] not in ("disabled", "expired")
            and (a["raw_7d_used_percent"] or 0.0) > 0.0
            and _parse_ts(a["reset_7d_at"]) is not None
        ],
        now,
    )
    release_gain_7d = None
    if next_7d_reset and denom_7d:
        target = next((a for a in accounts if a["id"] == next_7d_reset["account_id"]), None)
        if target and target["raw_7d_used_percent"] is not None:
            release_gain_7d = round(float(target["raw_7d_used_percent"]) / denom_7d, 1)

    updated_times = [
        dt for dt in (_parse_ts(a["updated_at"]) for a in accounts) if dt is not None
    ]
    sources = {a["source"] for a in accounts}
    pool_source = (
        "live"
        if sources == {"live"}
        else "mixed"
        if len(sources) > 1
        else "passive"
    )
    plan_types = sorted({a["plan_type"] for a in accounts if a["plan_type"] != "unknown"})

    return {
        "fetched_at": _iso_or_none(datetime.now().astimezone()),
        "source": pool_source,
        "refresh_requested": refresh,
        "refreshable_accounts": len(candidates),
        "refreshed_accounts": len(fresh_live),
        "total_accounts": total,
        "available_accounts": available_accounts,
        "blocked_weekly_accounts": blocked_weekly,
        "blocked_other_accounts": blocked_other,
        "unknown_accounts": unknown_accounts,
        "plan_types": plan_types,
        "mixed_plans": len(plan_types) > 1,
        "oldest_updated_at": _iso_or_none(min(updated_times)) if updated_times else None,
        "newest_updated_at": _iso_or_none(max(updated_times)) if updated_times else None,
        "refresh_errors": {str(k): v for k, v in live_errors.items()},
        "five_hour": {
            "remaining_percent": rem_5h_pct,
            "used_percent": used_5h_pct,
            "equivalent_remaining": round(sum_5h_rem / 100.0, 2) if denom_5h else None,
            "capacity_accounts": denom_5h,
            "next_reset": next_5h_reset,
            "next_release": next_5h_release,
        },
        "seven_day": {
            "remaining_percent": rem_7d_pct,
            "used_percent": used_7d_pct,
            "equivalent_remaining": round(sum_7d_rem / 100.0, 2) if denom_7d else None,
            "capacity_accounts": denom_7d,
            "next_reset": next_7d_reset,
            "release_gain_percent": release_gain_7d,
        },
        "accounts": accounts,
    }


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return ""
    if seconds <= 0:
        return "即将重置"
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}天{hours}小时后" if hours else f"{days}天后"
    if hours > 0:
        return f"{hours}小时{mins}分后" if mins else f"{hours}小时后"
    return f"{max(1, mins)}分钟后"


def format_short_time(iso_ts: str | None) -> str:
    dt = _parse_ts(iso_ts)
    if dt is None:
        return "--"
    now = datetime.now(tz=timezone.utc).astimezone()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m/%d %H:%M")


def _print_text(snap: dict[str, Any]) -> None:
    f5, f7 = snap["five_hour"], snap["seven_day"]
    src_label = {"live": "实时", "mixed": "混合", "passive": "快照"}.get(
        snap["source"], snap["source"]
    )
    print(
        f"GPT 总额度（{snap['total_accounts']} 个账号 · {src_label} · 实际可用口径）"
    )
    if f5["remaining_percent"] is not None:
        print(
            f"  5 小时限额：可用 {f5['remaining_percent']:.1f}%（已用 {f5['used_percent']:.1f}%，"
            f"{snap['available_accounts']}/{snap['total_accounts']} 账号可用，"
            f"等效 {f5['equivalent_remaining']:.2f}/{f5['capacity_accounts']}）"
        )
    else:
        print("  5 小时限额：暂无采样数据")
    if f7["remaining_percent"] is not None:
        print(
            f"  周限额(7天)：可用 {f7['remaining_percent']:.1f}%（已用 {f7['used_percent']:.1f}%，"
            f"等效 {f7['equivalent_remaining']:.2f}/{f7['capacity_accounts']}）"
        )
    else:
        print("  周限额(7天)：暂无采样数据")
    if f7["next_reset"]:
        nr = f7["next_reset"]
        gain = f"，+{f7['release_gain_percent']:.1f}%" if f7["release_gain_percent"] is not None else ""
        print(
            f"  最早周重置：{format_short_time(nr['at'])}（{nr['account_name']}，"
            f"{format_duration(nr['seconds'])}{gain}）"
        )
    for acc in snap["accounts"]:
        state = acc["block_reason"] or "可用"
        p5 = "--" if acc["raw_5h_used_percent"] is None else f"{acc['raw_5h_used_percent']:.0f}%"
        p7 = "--" if acc["raw_7d_used_percent"] is None else f"{acc['raw_7d_used_percent']:.0f}%"
        reset = format_short_time(acc["reset_7d_at"]) if acc["reset_7d_at"] else "--"
        err = f" [刷新失败: {acc['error']}]" if acc["error"] else ""
        print(f"  - {acc['name']} ({acc['plan_type']}): {state} | 5h已用 {p5} | 周已用 {p7} | 周重置 {reset}{err}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggregate sub2api OpenAI OAuth 5h/7d quotas.")
    parser.add_argument("--refresh", action="store_true", help="Query live upstream quotas via sub2api.")
    parser.add_argument("--json", action="store_true", help="Emit JSON snapshot.")
    parser.add_argument("--config", type=Path, default=None, help="Path to sub2api.env config file.")
    args = parser.parse_args(argv)
    try:
        if args.refresh and sys.platform.startswith("linux") and args.config in (None, DEFAULT_CONFIG):
            import quota_snapshot
            snap = quota_snapshot.publish(refresh=True)
        else:
            snap = get_pooled_quota(refresh=args.refresh, config_path=args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
    else:
        _print_text(snap)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
