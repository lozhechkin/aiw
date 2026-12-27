#!/usr/bin/env python3
"""AIWA Vendor-Independent Google Workspace Read-Only Bridge (Public Standalone Module, AD-19 Clean).

Provides a zero-dependency, read-only CLI for Gmail, Google Calendar, and Google Drive
that works identically from any AI agent runtime (Claude Code, Codex, OpenCode, Gemini CLI,
systemd timers) without relying on vendor-specific IDE plugins.

Security invariants:
  - Strict `0600` OAuth token file stored outside Git repos and cloud-sync folders (`O_NOFOLLOW`).
  - Allowlists only official Google HTTPS API hosts; disables HTTP redirects.
  - Redacts OTP codes and secret patterns from returned snippets.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TOKEN_PATH = Path(
    os.environ.get("AIWA_GWS_OAUTH_FILE", str(Path.home() / ".config" / "aiwa" / "gws-oauth.json"))
).expanduser()

_MAX_TOKEN_BYTES = 32 * 1024
_MAX_HTTP_BYTES = 2 * 1024 * 1024
_ALLOWED_GOOGLE_HOSTS = frozenset({
    "oauth2.googleapis.com",
    "gmail.googleapis.com",
    "www.googleapis.com",
    "docs.googleapis.com",
})
_READONLY_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.metadata.readonly",
    "https://www.googleapis.com/auth/documents.readonly",
)
_OTP_RE = re.compile(r"(?i)\b(?:verification|security|login|one[- ]time|otp|passcode|code)\b[^0-9]{0,16}(\d{4,8})\b")


class GwsBridgeError(RuntimeError):
    """Fail-closed error for standalone Google Workspace bridge."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirects_disabled", headers, fp)


_HTTPS_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def scrub_snippet(text: str, max_len: int = 240) -> str:
    cleaned = _OTP_RE.sub(lambda m: m.group(0).replace(m.group(1), "[OTP_REDACTED]"), str(text or ""))
    return " ".join(cleaned.split())[:max_len]


def _is_forbidden_path(path: Path) -> bool:
    parts_low = [p.lower() for p in path.parts]
    if any(p in ("google drive", "googledrive", "my drive", ".git") for p in parts_low):
        return True
    cur = path.parent
    for _ in range(8):
        if (cur / ".git").exists():
            return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def load_standalone_oauth(token_path: Path = DEFAULT_TOKEN_PATH) -> dict[str, str] | None:
    p = Path(token_path).expanduser()
    for check_p in (p.parent, p):
        try:
            st_l = os.lstat(check_p)
        except FileNotFoundError:
            if check_p == p:
                return None
            continue
        if stat.S_ISLNK(st_l.st_mode):
            raise GwsBridgeError(f"Refusing symlink for OAuth file: {check_p.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(p), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise GwsBridgeError("Refusing symlink OAuth file") from exc
        raise GwsBridgeError(f"Cannot open OAuth file: {type(exc).__name__}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GwsBridgeError("OAuth path is not a regular file")
        if (st.st_mode & 0o077) != 0:
            raise GwsBridgeError("OAuth file permissions must be 0600")
        if st.st_size > _MAX_TOKEN_BYTES:
            raise GwsBridgeError("OAuth file exceeds 32 KB limit")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(_MAX_TOKEN_BYTES + 1)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GwsBridgeError("Invalid JSON in OAuth file") from exc
    if not isinstance(data, dict):
        raise GwsBridgeError("OAuth file must be a JSON object")
    out: dict[str, str] = {}
    for k in ("client_id", "client_secret", "refresh_token"):
        val = str(data.get(k) or "").strip()
        if not val:
            raise GwsBridgeError(f"Missing required field '{k}'")
        out[k] = val
    return out


def save_standalone_oauth(data: dict[str, Any], token_path: Path = DEFAULT_TOKEN_PATH) -> Path:
    p = Path(token_path).expanduser()
    if _is_forbidden_path(p):
        raise GwsBridgeError("Refusing to store OAuth credentials inside Git repo or Google Drive")
    for check_p in (p.parent, p):
        if check_p.is_symlink():
            raise GwsBridgeError(f"Refusing symlink path: {check_p.name}")
    clean = {}
    for k in ("client_id", "client_secret", "refresh_token"):
        val = str(data.get(k) or "").strip()
        if not val or "\n" in val or "\r" in val:
            raise GwsBridgeError(f"Invalid or missing field '{k}'")
        clean[k] = val
    clean["token_uri"] = "https://oauth2.googleapis.com/token"
    clean["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".gws-oauth-", dir=str(p.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            json.dump(clean, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(p))
        os.chmod(p, 0o600)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return p


def _google_https_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_GOOGLE_HOSTS:
        raise GwsBridgeError(f"Blocked non-Google API host: {parsed.hostname}")
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with _HTTPS_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_HTTP_BYTES).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise GwsBridgeError(f"Google API HTTP {exc.code}") from exc
    except (OSError, urllib.error.URLError) as exc:
        raise GwsBridgeError(f"Google API network error: {type(exc).__name__}") from exc
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise GwsBridgeError("Unexpected JSON payload")
    return data


def _refresh_access_token(creds: dict[str, str]) -> str:
    form = urllib.parse.urlencode({
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "refresh_token": creds["refresh_token"],
        "grant_type": "refresh_token",
    }).encode("utf-8")
    res = _google_https_json(
        "https://oauth2.googleapis.com/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
    )
    tok = str(res.get("access_token") or "").strip()
    if not tok:
        raise GwsBridgeError("Empty access_token from OAuth refresh")
    return tok


def detect_status(token_path: Path = DEFAULT_TOKEN_PATH) -> dict[str, Any]:
    ready = False
    err = ""
    try:
        ready = load_standalone_oauth(token_path) is not None
    except GwsBridgeError as exc:
        err = str(exc)[:140]
    gog = bool(shutil.which("gog"))
    active = "standalone-oauth" if ready else ("gog-cli" if gog else "unconfigured")
    return {
        "ok": active != "unconfigured",
        "read_only": True,
        "active_provider": active,
        "vendor_independent": active in ("standalone-oauth", "gog-cli"),
        "standalone_oauth": {"ready": ready, "error": err},
        "gog_cli": {"installed": gog},
    }


def build_auth_url(client_id: str, redirect_uri: str = "http://127.0.0.1") -> str:
    cid = str(client_id or "").strip()
    if not cid or any(ch.isspace() for ch in cid):
        raise GwsBridgeError("Invalid client_id")
    params = urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "access_type": "offline",
        "prompt": "consent",
        "scope": " ".join(_READONLY_SCOPES),
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


def rest_mail_query(access_token: str, query: str, max_results: int = 10) -> dict[str, Any]:
    lim = max(1, min(25, int(max_results)))
    hdrs = {"Authorization": f"Bearer {access_token}"}
    qs = urllib.parse.urlencode({"q": query, "maxResults": lim})
    listing = _google_https_json(f"https://gmail.googleapis.com/gmail/v1/users/me/messages?{qs}", headers=hdrs)
    items = []
    for stub in (listing.get("messages") or [])[:lim]:
        mid = str((stub or {}).get("id") or "").strip()
        if not mid:
            continue
        meta_qs = urllib.parse.urlencode([("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject"), ("metadataHeaders", "Date")])
        msg = _google_https_json(f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{urllib.parse.quote(mid)}?{meta_qs}", headers=hdrs)
        hmap = {str(h.get("name") or "").lower(): str(h.get("value") or "") for h in ((msg.get("payload") or {}).get("headers") or []) if isinstance(h, dict)}
        items.append({
            "id": mid,
            "date": hmap.get("date", "")[:64],
            "from": hmap.get("from", "")[:120],
            "subject": scrub_snippet(hmap.get("subject", ""), 160),
            "snippet": scrub_snippet(str(msg.get("snippet") or ""), 240),
        })
    return {"ok": True, "provider": "standalone-oauth", "read_only": True, "count": len(items), "messages": items}


def rest_calendar_agenda(access_token: str, days: int = 7) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=max(1, min(30, int(days))))
    qs = urllib.parse.urlencode({
        "timeMin": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timeMax": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": 30,
    })
    data = _google_https_json(f"https://www.googleapis.com/calendar/v3/calendars/primary/events?{qs}", headers={"Authorization": f"Bearer {access_token}"})
    events = [
        {
            "id": str(ev.get("id") or ""),
            "start": str((ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""),
            "end": str((ev.get("end") or {}).get("dateTime") or (ev.get("end") or {}).get("date") or ""),
            "summary": scrub_snippet(str(ev.get("summary") or "(no title)"), 140),
        }
        for ev in (data.get("items") or [])[:30]
        if isinstance(ev, dict)
    ]
    return {"ok": True, "provider": "standalone-oauth", "read_only": True, "count": len(events), "events": events}


def rest_drive_search(access_token: str, query: str, max_results: int = 10) -> dict[str, Any]:
    lim = max(1, min(25, int(max_results)))
    safe_q = query.replace("\\", "\\\\").replace("'", "\\'")
    qs = urllib.parse.urlencode({"q": f"name contains '{safe_q}' and trashed = false", "pageSize": lim, "fields": "files(id,name,mimeType,modifiedTime)"})
    data = _google_https_json(f"https://www.googleapis.com/drive/v3/files?{qs}", headers={"Authorization": f"Bearer {access_token}"})
    files = [
        {"id": str(f.get("id") or ""), "name": scrub_snippet(str(f.get("name") or ""), 140), "mimeType": str(f.get("mimeType") or ""), "modifiedTime": str(f.get("modifiedTime") or "")}
        for f in (data.get("files") or [])[:lim]
        if isinstance(f, dict)
    ]
    return {"ok": True, "provider": "standalone-oauth", "read_only": True, "count": len(files), "files": files}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AIWA Vendor-Independent Google Workspace Read-Only Bridge")
    ap.add_argument("--token-file", default=str(DEFAULT_TOKEN_PATH))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_auth = sub.add_parser("auth-url")
    p_auth.add_argument("--client-id", required=True)
    p_imp = sub.add_parser("import-token")
    p_imp.add_argument("--from-stdin", action="store_true", required=True)
    p_mail = sub.add_parser("mail")
    p_mail.add_argument("action", choices=("inbox", "search"))
    p_mail.add_argument("query", nargs="?", default="")
    p_mail.add_argument("--max", type=int, default=10)
    p_cal = sub.add_parser("calendar")
    p_cal.add_argument("action", choices=("agenda",))
    p_cal.add_argument("--days", type=int, default=7)
    p_drv = sub.add_parser("drive")
    p_drv.add_argument("action", choices=("search",))
    p_drv.add_argument("query")
    p_drv.add_argument("--max", type=int, default=10)

    args = ap.parse_args(argv)
    tpath = Path(args.token_file)
    try:
        if args.cmd == "status":
            st = detect_status(tpath)
            print(json.dumps(st, indent=2))
            return 0 if st["ok"] else 1
        if args.cmd == "auth-url":
            print(build_auth_url(args.client_id))
            return 0
        if args.cmd == "import-token":
            parsed = json.loads(sys.stdin.read(_MAX_TOKEN_BYTES + 1))
            saved = save_standalone_oauth(parsed, tpath)
            print(json.dumps({"ok": True, "saved": str(saved), "mode": "0600"}))
            return 0
        creds = load_standalone_oauth(tpath)
        if creds is None:
            raise GwsBridgeError("Standalone OAuth not configured; run import-token --from-stdin")
        tok = _refresh_access_token(creds)
        if args.cmd == "mail":
            out = rest_mail_query(tok, "in:inbox" if args.action == "inbox" else (args.query or "in:inbox"), args.max)
        elif args.cmd == "calendar":
            out = rest_calendar_agenda(tok, args.days)
        else:
            out = rest_drive_search(tok, args.query, args.max)
        print(json.dumps(out, indent=2))
        return 0
    except (GwsBridgeError, ValueError, OSError) as exc:
        sys.stderr.write(f"gws-bridge: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
