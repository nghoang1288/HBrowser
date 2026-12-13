"""Thin standalone client for HBrowser Portable Local Automation API."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def mint_hs256_jwt(secret: str, ttl_seconds: int = 3600) -> str:
    """Mint an HS256 JWT compatible with HBrowser's local axum API."""
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(
        json.dumps({"sub": "shardx-api", "iat": now, "exp": now + ttl_seconds}, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def resolve_portable_settings() -> Dict[str, Any]:
    """Locate portable-data/settings.json and derive API URL & JWT token."""
    candidates: List[Path] = []
    env_dir = os.environ.get("SHARDBROWSER_PORTABLE_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir) / "settings.json")
    repo_root = Path(__file__).resolve().parent.parent.parent
    candidates.append(repo_root / "portable-data" / "settings.json")

    settings: Dict[str, Any] = {}
    for cand in candidates:
        if cand.is_file():
            try:
                settings = json.loads(cand.read_text(encoding="utf-8-sig"))
                break
            except Exception:
                pass

    port = int(settings.get("api_port") or 40326)
    api_url = (os.environ.get("SHARDX_API") or f"http://127.0.0.1:{port}").rstrip("/")
    token = os.environ.get("SHARDX_TOKEN") or ""
    if not token and settings.get("api_secret"):
        token = mint_hs256_jwt(str(settings["api_secret"]))
    env_exe = os.environ.get("SHARDX_EXE", "").strip()
    app_exe = env_exe or str(repo_root / "HBrowser.exe")
    return {"api_url": api_url, "token": token, "app_exe": app_exe}


class ShardLocalClient:
    """Client for HBrowser Local API (http://127.0.0.1:40326)."""

    def __init__(
        self,
        api_url: Optional[str] = None,
        token: Optional[str] = None,
        app_exe: Optional[str] = None,
    ) -> None:
        cfg = resolve_portable_settings()
        self.api_url = (api_url or cfg["api_url"]).rstrip("/")
        self.token = token or cfg["token"]
        self.app_exe = app_exe or cfg["app_exe"]
        if not self.token:
            raise RuntimeError("HBrowser API token/secret not found. Set SHARDX_TOKEN or portable-data/settings.json.")
        self.headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    def ensure_app_running(self) -> None:
        """Launch HBrowser.exe automatically if local automation API is unreachable."""
        try:
            r = requests.get(f"{self.api_url}/health", timeout=2)
            if r.ok:
                return
        except requests.exceptions.RequestException:
            pass
        exe_path = Path(self.app_exe) if self.app_exe else None
        if not exe_path or not exe_path.is_file():
            raise RuntimeError(f"Cannot reach {self.api_url} and HBrowser executable not found: {self.app_exe}")
        subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent))
        for _ in range(25):
            time.sleep(1.0)
            try:
                if requests.get(f"{self.api_url}/health", timeout=2).ok:
                    return
            except requests.exceptions.RequestException:
                continue
        raise RuntimeError(f"Launched {exe_path}, but {self.api_url}/health did not respond within 25s.")

    def _req(self, method: str, path: str, auth: bool = True, timeout: int = 35, **kwargs: Any) -> Any:
        hdrs = self.headers if auth else {}
        try:
            resp = requests.request(method, f"{self.api_url}{path}", headers=hdrs, timeout=timeout, **kwargs)
        except requests.exceptions.ConnectionError:
            self.ensure_app_running()
            resp = requests.request(method, f"{self.api_url}{path}", headers=hdrs, timeout=timeout, **kwargs)
        if not resp.ok:
            raise RuntimeError(f"HBrowser API {resp.status_code} on {method} {path}: {resp.text[:400]}")
        return resp.json() if resp.text.strip() else {}

    def health(self) -> Dict[str, Any]:
        return self._req("GET", "/health", auth=False, timeout=5)

    def list_profiles(self) -> List[Dict[str, Any]]:
        res = self._req("GET", "/profiles", timeout=10)
        return res if isinstance(res, list) else (res.get("data") or res.get("profiles") or [])

    def list_running(self) -> Any:
        return self._req("GET", "/running", timeout=10)

    def resolve_profile(self, name_or_id: str) -> Dict[str, Any]:
        profiles = self.list_profiles()
        for prof in profiles:
            if prof.get("id") == name_or_id:
                return prof
        low = name_or_id.strip().lower()
        for prof in profiles:
            if (prof.get("name") or "").strip().lower() == low:
                return prof
        compact = re.sub(r"\s+", "", low)
        fuzzy = [prof for prof in profiles if re.sub(r"\s+", "", (prof.get("name") or "").lower()) == compact]
        if len(fuzzy) == 1:
            return fuzzy[0]
        raise RuntimeError(f"Profile '{name_or_id}' not found in HBrowser.")

    def start_profile(self, profile_id: str, headless: bool = False) -> Dict[str, Any]:
        return self._req("POST", f"/profiles/{profile_id}/start", json={"headless": headless}, timeout=45)

    def stop_profile(self, profile_id: str) -> Dict[str, Any]:
        return self._req("POST", f"/profiles/{profile_id}/stop", timeout=15)

    def ensure_cdp(self, name_or_id: str, restart_if_no_cdp: bool = True, headless: bool = False) -> Tuple[Dict[str, Any], str]:
        prof = self.resolve_profile(name_or_id)
        pid = prof["id"]
        cdp = prof.get("cdp") or {}
        if prof.get("running") and cdp.get("web_socket_debugger_url"):
            return prof, cdp["web_socket_debugger_url"]

        if prof.get("running") and not cdp.get("web_socket_debugger_url"):
            if not restart_if_no_cdp:
                raise RuntimeError(
                    f"Profile '{prof.get('name')}' is running without CDP enabled. Close it or pass restart_if_no_cdp=True."
                )
            self.stop_profile(pid)
            deadline = time.time() + 12
            while time.time() < deadline:
                cur = self.resolve_profile(pid)
                if not cur.get("running"):
                    break
                time.sleep(0.5)

        res = self.start_profile(pid, headless=headless)
        ws = (res.get("cdp") or {}).get("web_socket_debugger_url")
        if not ws:
            raise RuntimeError(f"Failed to acquire CDP WebSocket URL for profile '{prof.get('name')}': {res.get('cdp_error')}")
        return self.resolve_profile(pid), ws
