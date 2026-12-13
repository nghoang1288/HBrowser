"""Local LLM Brain for Profile Warm-up (Ternary-Bonsai-2.5 local llama-server, Ollama, OpenAI-compatible, and Hvideo fallback)."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import unicodedata
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from scout.analyzer import _strip_json_response, load_llm_config
from .models import ActionDecision, FeedItem, LlmBrainConfig, WarmupPlan

_BONSAI_MTP_REL = Path("runtime") / "models" / "local-llm" / "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"
_BONSAI_BASE_REL = Path("runtime") / "models" / "local-llm" / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf"
_LLAMA_BIN_REL = Path("runtime") / "llama-cpp" / ("llama-server.exe" if os.name == "nt" else "llama-server")


def _normalize_openai_base(base_url: str) -> str:
    b = (base_url or "http://127.0.0.1:11435/v1").strip().rstrip("/")
    if not b.endswith("/v1") and "/v1/" not in b:
        b = f"{b}/v1"
    return b


def _bonsai_state_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    pdir = repo_root / "portable-data" / "publisher"
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


def resolve_bonsai_runtime(hvideo_exe_path: str = "") -> Tuple[Optional[Path], Optional[Path]]:
    """Locate local llama-server.exe and Ternary-Bonsai-2.5 GGUF model on disk."""
    roots: List[Path] = []
    if hvideo_exe_path:
        roots.append(Path(hvideo_exe_path).resolve().parent)
    env_root = os.environ.get("HVIDEO_ROOT", "").strip()
    if env_root:
        roots.append(Path(env_root))
    repo_root = Path(__file__).resolve().parents[2]
    roots.extend([
        repo_root,
        Path(r"D:\Hvideo-Portable"),
        Path(r"E:\Code linh tinh\Hvideo"),
    ])

    llama_bin: Optional[Path] = None
    gguf_path: Optional[Path] = None
    for root in roots:
        if llama_bin is None:
            cand_bin = root / _LLAMA_BIN_REL
            if cand_bin.is_file():
                llama_bin = cand_bin
        if gguf_path is None:
            for rel in (_BONSAI_MTP_REL, _BONSAI_BASE_REL):
                cand_gguf = root / rel
                if cand_gguf.is_file() and cand_gguf.stat().st_size > 0:
                    gguf_path = cand_gguf
                    break
        if llama_bin is not None and gguf_path is not None:
            break
    return llama_bin, gguf_path


def _parse_host_port(base_url: str) -> Tuple[str, int]:
    parsed = urlparse(base_url or "http://127.0.0.1:11435/v1")
    host = parsed.hostname or "127.0.0.1"
    port = int(parsed.port or 11435)
    return host, port


_BONSAI_THREAD_LOCKS: Dict[int, threading.Lock] = {}
_BONSAI_THREAD_LOCKS_GUARD = threading.Lock()


def _get_thread_lock(port: int) -> threading.Lock:
    with _BONSAI_THREAD_LOCKS_GUARD:
        lock = _BONSAI_THREAD_LOCKS.get(port)
        if lock is None:
            lock = threading.Lock()
            _BONSAI_THREAD_LOCKS[port] = lock
        return lock


def _probe_bonsai_health(health_url: str, timeout: float = 2.0) -> Optional[int]:
    """Return HTTP status code from llama-server /health (e.g. 200, 503), or None if unreachable."""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(health_url)
            return int(r.status_code)
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    """Return True if process `pid` currently exists and has not exited."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = wintypes.DWORD(0)
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _find_running_bonsai_pids(port: int) -> List[int]:
    """Find running llama-server.exe PIDs targeting `port` so concurrent launches never duplicate."""
    if os.name != "nt":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" "
        "| Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=0x08000000,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    raw = (res.stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    rows = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    port_re = re.compile(rf"(?:^|\s)--port(?:\s+|=){int(port)}(?:\s|$)")
    pids: List[int] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cmd_line = str(row.get("CommandLine") or "")
        if not port_re.search(cmd_line):
            continue
        try:
            pid = int(row.get("ProcessId") or 0)
        except Exception:
            pid = 0
        if pid > 0 and pid not in pids:
            pids.append(pid)
    return pids


def _terminate_pid(pid: int) -> bool:
    """Force-terminate process `pid` and its child tree."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10.0,
                creationflags=0x08000000,
            )
            return res.returncode == 0
        except Exception:
            return False
    try:
        os.kill(pid, 15)
        return True
    except Exception:
        return False


def _read_pid_file(pid_path: Path) -> Optional[int]:
    if not pid_path.is_file():
        return None
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
        return pid if pid > 0 else None
    except Exception:
        return None


@contextmanager
def _acquire_bonsai_lock(port: int, lock_path: Path, health_url: str, deadline: float) -> Iterator[bool]:
    """Serialize startup checks across threads and processes; yields False if server became ready while waiting."""
    tlock = _get_thread_lock(port)
    tlock_acquired = False
    try:
        while not tlock.acquire(blocking=False):
            if _probe_bonsai_health(health_url) == 200:
                yield False
                return
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("Hết thời gian chờ tiến trình khác khởi động llama-server.exe.")
            time.sleep(min(0.4, rem))
        tlock_acquired = True

        fh = open(lock_path, "a+b")
        file_locked = False
        try:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    file_locked = True
                    break
                except OSError:
                    if _probe_bonsai_health(health_url) == 200:
                        yield False
                        return
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("Hết thời gian chờ khóa khởi động llama-server.exe.")
                    time.sleep(min(0.4, rem))
            yield True
        finally:
            if file_locked:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()
    finally:
        if tlock_acquired:
            tlock.release()


def resolve_hllm_exe() -> Optional[Path]:
    """Locate the shared HLLM Gateway executable on Windows if installed."""
    candidates: List[Path] = []
    env_exe = os.environ.get("HLLM_EXE", "").strip()
    if env_exe:
        candidates.append(Path(env_exe))
    candidates.extend([
        Path(r"D:\HLLM\HLLM.exe"),
        Path(r"E:\Code linh tinh\Localllm\dist\HLLM\HLLM.exe"),
    ])
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _probe_hllm_health(health_url: str, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    """Return HLLM /health JSON payload if an HLLM Gateway is listening, else None."""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(health_url)
            if r.status_code != 200:
                return None
            data = r.json()
            if isinstance(data, dict) and str(data.get("service") or "").strip().upper() == "HLLM":
                return data
    except Exception:
        return None
    return None


def _ensure_hllm_gateway(host: str, port: int, timeout: float = 20.0) -> Optional[Dict[str, Any]]:
    """Reuse a running HLLM Gateway or start HLLM.exe if installed locally."""
    health_url = f"http://{host}:{port}/health"
    existing = _probe_hllm_health(health_url)
    if existing is not None:
        return existing

    if host.lower() not in ("127.0.0.1", "localhost", "::1"):
        return None

    exe = resolve_hllm_exe()
    if exe is None:
        return None

    pop_kwargs: Dict[str, Any] = {
        "cwd": str(exe.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        pop_kwargs["creationflags"] = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
    else:
        pop_kwargs["start_new_session"] = True

    subprocess.Popen([str(exe)], **pop_kwargs)

    wait_budget = min(max(3.0, float(timeout)), 20.0)
    deadline = time.monotonic() + wait_budget
    while time.monotonic() < deadline:
        snap = _probe_hllm_health(health_url, timeout=1.5)
        if snap is not None:
            return snap
        time.sleep(0.4)

    snap = _probe_hllm_health(health_url, timeout=1.5)
    if snap is not None:
        return snap
    raise TimeoutError(f"HLLM.exe ({exe}) chưa phản hồi tại {health_url} sau {wait_budget:.0f}s")


def ensure_bonsai_server(
    base_url: str = "http://127.0.0.1:11435/v1",
    *,
    hvideo_exe_path: str = "",
    timeout: float = 90.0,
) -> str:
    """Connect to the shared HLLM Gateway (or fall back to a single local llama-server.exe)."""
    host, port = _parse_host_port(base_url)
    health_url = f"http://{host}:{port}/health"
    api_base = f"http://{host}:{port}/v1"

    if _probe_hllm_health(health_url) is not None:
        return api_base

    if _probe_bonsai_health(health_url) == 200:
        return api_base

    if _ensure_hllm_gateway(host, port, timeout=min(float(timeout), 20.0)) is not None:
        return api_base

    state_dir = _bonsai_state_dir()
    log_path = state_dir / "bonsai_warmup_server.log"
    pid_path = state_dir / "bonsai_warmup_server.pid"
    lock_path = state_dir / f"bonsai_warmup_server_{port}.lock"
    budget = max(0.2, float(timeout))
    deadline = time.monotonic() + budget

    with _acquire_bonsai_lock(port, lock_path, health_url, deadline) as should_check:
        if not should_check:
            return api_base

        status = _probe_bonsai_health(health_url)
        if status == 200:
            return api_base

        # Server is already bound on this port and loading weights (HTTP 503): wait, never spawn a duplicate.
        if status == 503:
            while time.monotonic() < deadline:
                time.sleep(min(1.0, max(0.05, deadline - time.monotonic())))
                if _probe_bonsai_health(health_url) == 200:
                    return api_base
            raise TimeoutError(f"llama-server.exe đang nạp model nhưng chưa sẵn sàng sau {budget:.0f}s")

        # Another llama-server.exe may still be warming up CUDA/mmap before binding HTTP.
        existing_pids = _find_running_bonsai_pids(port)
        tracked = _read_pid_file(pid_path)
        if tracked and tracked not in existing_pids and _pid_alive(tracked):
            existing_pids.append(tracked)

        if existing_pids:
            pid_path.write_text(str(existing_pids[0]), encoding="utf-8")
            while time.monotonic() < deadline:
                s = _probe_bonsai_health(health_url)
                if s == 200:
                    return api_base
                if s != 503 and not any(_pid_alive(p) for p in existing_pids):
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                time.sleep(min(1.0, rem))
            if _probe_bonsai_health(health_url) == 200:
                return api_base
            if any(_pid_alive(p) for p in existing_pids) or _probe_bonsai_health(health_url) == 503:
                raise TimeoutError(f"llama-server.exe (PID {existing_pids[0]}) chưa sẵn sàng sau {budget:.0f}s")

        llama_bin, gguf_path = resolve_bonsai_runtime(hvideo_exe_path=hvideo_exe_path)
        if llama_bin is None:
            raise FileNotFoundError("Không tìm thấy llama-server.exe trong D:\\Hvideo-Portable\\runtime\\llama-cpp hoặc E:\\Code linh tinh\\Hvideo\\runtime\\llama-cpp.")
        if gguf_path is None:
            raise FileNotFoundError("Không tìm thấy file model Ternary-Bonsai-2.5-27B-PTQ1_0(-mtp).gguf.")

        use_mtp = gguf_path.name.lower().endswith("-mtp.gguf")
        cmd = [
            str(llama_bin),
            "-m",
            str(gguf_path),
            "--host",
            host,
            "--port",
            str(port),
            "--alias",
            "Ternary-Bonsai-2.5",
            "-ngl",
            "99",
            "-fa",
            "on",
            "-c",
            "4096",
            "-np",
            "2",
            "--min-p",
            "0",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
        ]
        if use_mtp:
            cmd.extend([
                "--spec-type",
                "draft-mtp",
                "--spec-draft-n-min",
                "0",
                "--spec-draft-n-max",
                "3",
                "--spec-draft-p-min",
                "0.1",
            ])

        env = os.environ.copy()
        llama_dir = str(llama_bin.parent)
        cur_path = env.get("PATH", "")
        if llama_dir.lower() not in cur_path.lower():
            env["PATH"] = f"{llama_dir}{os.pathsep}{cur_path}" if cur_path else llama_dir

        pop_kwargs: Dict[str, Any] = {
            "cwd": llama_dir,
            "env": env,
            "stdin": subprocess.DEVNULL,
        }
        if os.name == "nt":
            pop_kwargs["creationflags"] = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
        else:
            pop_kwargs["start_new_session"] = True

        log_fh = open(log_path, "wb")
        try:
            proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, **pop_kwargs)
        finally:
            log_fh.close()

        pid_path.write_text(str(proc.pid), encoding="utf-8")

        last_err = ""
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                tail = ""
                try:
                    tail = log_path.read_text(encoding="utf-8", errors="replace")[-500:]
                except Exception:
                    pass
                if _read_pid_file(pid_path) == proc.pid:
                    pid_path.unlink(missing_ok=True)
                raise RuntimeError(f"llama-server.exe thoát sớm (code {rc}): {tail}")
            try:
                with httpx.Client(timeout=2.0) as client:
                    r = client.get(health_url)
                    if r.status_code == 200:
                        return api_base
                    last_err = f"HTTP {r.status_code}"
            except Exception as exc:
                last_err = str(exc)
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(1.0, rem))

        _terminate_pid(proc.pid)
        if _read_pid_file(pid_path) == proc.pid:
            pid_path.unlink(missing_ok=True)
        raise TimeoutError(f"llama-server.exe chưa sẵn sàng sau {budget:.0f}s ({last_err})")


def stop_bonsai_server(port: int = 11435) -> Dict[str, Any]:
    """Ask HLLM to unload VRAM cleanly (or terminate legacy llama-server processes)."""
    health_url = f"http://127.0.0.1:{port}/health"
    hllm = _probe_hllm_health(health_url)
    if hllm is not None:
        in_flight = int(hllm.get("in_flight_requests") or 0) + int(hllm.get("queued_requests") or 0)
        llama_pid = hllm.get("llama_pid")
        if in_flight > 0:
            return {
                "stopped": False,
                "pid": llama_pid,
                "pids": [],
                "message": "HLLM đang phục vụ yêu cầu khác nên giữ nguyên; HLLM sẽ tự giải phóng VRAM sau khi rảnh.",
            }
        if str(hllm.get("llm_state") or "").lower() == "idle" and not llama_pid:
            return {
                "stopped": False,
                "pid": None,
                "pids": [],
                "message": "HLLM đang ở trạng thái nghỉ (0 MB VRAM).",
            }
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(f"http://127.0.0.1:{port}/admin/unload")
            resp.raise_for_status()
        pids = [int(llama_pid)] if llama_pid else []
        return {
            "stopped": True,
            "pid": llama_pid,
            "pids": pids,
            "message": "Đã yêu cầu HLLM giải phóng VRAM (HLLM Gateway vẫn sẵn sàng ở System Tray).",
        }

    pid_path = _bonsai_state_dir() / "bonsai_warmup_server.pid"
    tracked_pid = _read_pid_file(pid_path)

    targets: List[int] = []
    if tracked_pid is not None:
        targets.append(tracked_pid)
    for pid in _find_running_bonsai_pids(port):
        if pid not in targets:
            targets.append(pid)

    if not targets:
        pid_path.unlink(missing_ok=True)
        return {"stopped": False, "pid": None, "pids": [], "message": "Không có tiến trình Ternary-Bonsai-2.5 nào đang chạy."}

    killed = [pid for pid in targets if _terminate_pid(pid)]
    pid_path.unlink(missing_ok=True)
    if killed:
        pid_str = ", ".join(str(p) for p in killed)
        msg = f"Đã tắt Ternary-Bonsai-2.5 (PID {pid_str}) để giải phóng VRAM."
    else:
        pid_str = ", ".join(str(p) for p in targets)
        msg = f"Tiến trình PID {pid_str} đã dừng từ trước."
    return {
        "stopped": bool(killed),
        "pid": killed[0] if killed else tracked_pid,
        "pids": killed,
        "message": msg,
    }


def list_local_models(
    cfg: LlmBrainConfig,
    *,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> List[str]:
    """Query available models from Bonsai local llama-server, Ollama, OpenAI-compatible server, or Hvideo config."""
    provider = cfg.provider.lower()
    if provider == "bonsai_local":
        api_base = ensure_bonsai_server(cfg.base_url, hvideo_exe_path=hvideo_exe_path)
        try:
            with httpx.Client(timeout=4.0) as client:
                resp = client.get(f"{api_base}/models")
                resp.raise_for_status()
                rows = (resp.json() or {}).get("data") or []
                models = [str(m.get("id") or "").strip() for m in rows if isinstance(m, dict) and m.get("id")]
                return models or ["default"]
        except Exception:
            return ["default"]

    if provider == "hvideo_shared":
        hv = load_llm_config(hvideo_url=hvideo_url, hvideo_exe_path=hvideo_exe_path)
        out: List[str] = []
        for m in [hv.get("primary_model"), *(hv.get("fallback_models") or [])]:
            ms = str(m or "").strip()
            if ms and ms not in out:
                out.append(ms)
        return out

    timeout = min(4.0, max(1.5, cfg.timeout_sec))
    headers: Dict[str, str] = {}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"

    if provider == "ollama":
        url = f"{cfg.base_url.rstrip('/')}/api/tags"
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            models = data.get("models") if isinstance(data, dict) else []
            return [str(m.get("name") or "").strip() for m in (models or []) if isinstance(m, dict) and m.get("name")]

    openai_base = _normalize_openai_base(cfg.base_url)
    with httpx.Client(timeout=timeout) as client:
        resp = client.get(f"{openai_base}/models", headers=headers)
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("data") if isinstance(data, dict) else []
        return [str(m.get("id") or "").strip() for m in (rows or []) if isinstance(m, dict) and m.get("id")]


def _call_chat_json(
    cfg: LlmBrainConfig,
    prompt: str,
    *,
    max_tokens: int = 240,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> str:
    provider = cfg.provider.lower()
    timeout = cfg.timeout_sec

    if provider == "bonsai_local":
        api_base = ensure_bonsai_server(cfg.base_url, hvideo_exe_path=hvideo_exe_path)
        host, port = _parse_host_port(cfg.base_url)
        hllm = _probe_hllm_health(f"http://{host}:{port}/health")
        if hllm and hllm.get("vram_leased"):
            return ""
        effective_timeout = (
            max(timeout, 150.0)
            if hllm and str(hllm.get("llm_state") or "").lower() != "running"
            else timeout
        )
        model = (cfg.model or "").strip() or "default"
        with httpx.Client(timeout=effective_timeout) as client:
            resp = client.post(
                f"{api_base}/chat/completions",
                headers={
                    "Content-Type": "application/json",
                    "X-Client-App": "hbrowser-warmup",
                },
                json={
                    "model": model,
                    "temperature": 0.2,
                    "max_tokens": max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            if resp.status_code == 503 and "vram_leased" in (getattr(resp, "text", "") or "").lower():
                return ""
            resp.raise_for_status()
            return str(resp.json()["choices"][0]["message"]["content"])

    if provider == "hvideo_shared":
        hv = load_llm_config(hvideo_url=hvideo_url, hvideo_exe_path=hvideo_exe_path)
        base = str(hv.get("base_url") or "").strip().rstrip("/")
        api_key = str(hv.get("api_key") or "").strip()
        model = cfg.model or str(hv.get("primary_model") or "").strip()
        if not base or not model:
            return ""
        headers = {"Content-Type": "application/json"}
        if api_key and api_key != "your_api_key_here":
            headers["Authorization"] = f"Bearer {api_key}"
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                f"{base}/chat/completions",
                headers=headers,
                json={
                    "model": model,
                    "temperature": 0.25,
                    "max_tokens": max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            return str(resp.json()["choices"][0]["message"]["content"])

    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"

    if provider == "ollama":
        model = cfg.model
        if not model:
            models = list_local_models(cfg)
            if not models:
                return ""
            model = models[0]
        url = f"{cfg.base_url.rstrip('/')}/api/chat"
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                url,
                headers=headers,
                json={
                    "model": model,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": 0.25, "num_predict": max_tokens},
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return str(((data.get("message") or {}) if isinstance(data, dict) else {}).get("content") or "")

    # OpenAI-compatible local server (LM Studio, llama.cpp, vLLM, Jan, etc.)
    openai_base = _normalize_openai_base(cfg.base_url)
    model = cfg.model
    if not model:
        models = list_local_models(cfg)
        model = models[0] if models else "local-model"
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(
            f"{openai_base}/chat/completions",
            headers=headers,
            json={
                "model": model,
                "temperature": 0.25,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        resp.raise_for_status()
        return str(resp.json()["choices"][0]["message"]["content"])


def test_local_llm(
    cfg: LlmBrainConfig,
    *,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> Dict[str, Any]:
    """Verify local LLM reachability, discover models, and measure JSON completion latency."""
    t0 = time.perf_counter()
    available: List[str] = []
    try:
        available = list_local_models(cfg, hvideo_url=hvideo_url, hvideo_exe_path=hvideo_exe_path)
    except Exception as exc:
        return {
            "ok": False,
            "provider": cfg.provider,
            "base_url": cfg.base_url,
            "model": cfg.model,
            "available_models": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "message": f"Không kết nối được {cfg.provider} tại {cfg.base_url}: {exc}",
        }

    chosen_model = cfg.model or (available[0] if available else "")
    if not chosen_model:
        return {
            "ok": False,
            "provider": cfg.provider,
            "base_url": cfg.base_url,
            "model": "",
            "available_models": available,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "message": f"Đã kết nối {cfg.provider} nhưng chưa có model nào được tải.",
        }

    if cfg.provider.lower() == "bonsai_local":
        host, port = _parse_host_port(cfg.base_url)
        hllm = _probe_hllm_health(f"http://{host}:{port}/health")
        if hllm and hllm.get("vram_leased"):
            caller = str(hllm.get("lease_caller") or "ứng dụng khác").strip()
            rem = int(hllm.get("lease_remaining_sec") or 0)
            return {
                "ok": False,
                "provider": cfg.provider,
                "base_url": cfg.base_url,
                "model": chosen_model,
                "available_models": available,
                "latency_ms": round((time.perf_counter() - t0) * 1000),
                "message": f"HLLM đang nhường VRAM cho '{caller}' (còn ~{rem}s). Vui lòng thử lại sau khi {caller} xử lý xong GPU.",
            }

    probe_cfg = LlmBrainConfig(
        enabled=True,
        provider=cfg.provider,
        base_url=cfg.base_url,
        model=chosen_model,
        api_key=cfg.api_key,
        timeout_sec=max(cfg.timeout_sec, 15.0),
        decision_mode=cfg.decision_mode,
    )
    try:
        raw = _call_chat_json(
            probe_cfg,
            'Return ONLY valid JSON: {"ok": true, "note": "ready"}',
            hvideo_url=hvideo_url,
            hvideo_exe_path=hvideo_exe_path,
        )
        parsed = json.loads(_strip_json_response(raw))
        ok = isinstance(parsed, dict) and bool(parsed.get("ok", True))
        latency_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "ok": ok,
            "provider": cfg.provider,
            "base_url": cfg.base_url,
            "model": chosen_model,
            "available_models": available,
            "latency_ms": latency_ms,
            "message": f"Kết nối thành công {chosen_model} ({latency_ms}ms) — tìm thấy {len(available)} model.",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "provider": cfg.provider,
            "base_url": cfg.base_url,
            "model": chosen_model,
            "available_models": available,
            "latency_ms": latency_ms,
            "message": f"Thấy {len(available)} model nhưng model '{chosen_model}' phản hồi lỗi: {exc}",
        }


def _infer_target_lang(plan: WarmupPlan) -> str:
    blob = " ".join([plan.name, plan.niche_description, *plan.include_keywords[:10]])
    if any(unicodedata.category(ch) == "Mn" for ch in unicodedata.normalize("NFD", blob)) or "đ" in blob.lower():
        return "vi"
    if re.search(r"\b(vi|vn|viet|tieng viet|vietnam)\b", blob.lower()):
        return "vi"
    return "en"


def decide_post_action(
    item: FeedItem,
    plan: WarmupPlan,
    base_score: int,
    recent_context: Optional[Dict[str, Any]] = None,
    *,
    target_lang: str = "",
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> Optional[ActionDecision]:
    """Ask the configured Local LLM whether this post fits the persona, plus trend keywords & idea capture."""
    if not plan.llm.enabled or plan.llm.decision_mode == "rules_only":
        return None

    ctx = recent_context or {}
    recent_likes = int(ctx.get("session_likes", 0))
    recent_viewed = int(ctx.get("session_viewed", 0))
    kw_str = ", ".join(plan.include_keywords[:18]) or "(auto)"
    ex_str = ", ".join(plan.exclude_keywords[:12]) or "(none)"
    tags_str = " ".join(item.hashtags[:10]) or "(none)"
    lang = (target_lang or _infer_target_lang(plan)).strip().lower()
    lang_label = "Vietnamese" if lang == "vi" else "US English ONLY (zero Vietnamese)"

    prompt = (
        "You simulate a real human browsing social media for ONE specific profile persona.\n"
        f"Profile Name: {plan.name}\n"
        f"Niche Persona: {plan.niche_description or kw_str}\n"
        f"Target Topics/Keywords: {kw_str}\n"
        f"Avoid Topics: {ex_str}\n"
        f"Target Language: {lang_label}\n"
        f"Session so far: viewed={recent_viewed}, liked={recent_likes}/{plan.max_likes_per_platform}\n\n"
        "Post on screen:\n"
        f"- platform: {item.platform}\n"
        f"- author: {item.author[:60]}\n"
        f"- is_video: {item.is_video} (duration_sec={item.video_duration_sec:.1f})\n"
        f"- hashtags: {tags_str}\n"
        f"- text: {(item.text or '')[:350]}\n"
        f"- image_alt: {(item.alt_text or '')[:140]}\n"
        f"- rule_score_hint: {base_score}/100\n\n"
        "Decide naturally like a real user who wants their feed algorithm tuned to the Target Topics.\n"
        "Do NOT like spam, clickbait ads, or off-topic posts. Even on matching posts, do not like blindly every single time.\n"
        "If score >= 78 and this post reveals fresh trending keywords or a strong content idea worth remaking for our channel, extract them in Target Language.\n"
        "Return ONLY valid JSON with exact keys:\n"
        '{"relevant": bool, "score": int(0..100), "watch_ratio": float(0.15..1.0), '
        '"should_like": bool, "expand_caption": bool, "reason": "short <=15 words", '
        '"new_keywords": ["0-2 fresh trend keywords/phrases in Target Language ONLY if score>=78 else []"], '
        '"idea_worthy": bool, "idea_hook": "<=14 words catchy hook in Target Language if idea_worthy else \'\'", '
        '"idea_angle": "<=20 words remake angle in Target Language if idea_worthy else \'\'"}'
    )

    try:
        raw = _call_chat_json(
            plan.llm,
            prompt,
            max_tokens=340,
            hvideo_url=hvideo_url,
            hvideo_exe_path=hvideo_exe_path,
        )
        if not raw.strip():
            return None
        parsed = json.loads(_strip_json_response(raw))
        if not isinstance(parsed, dict):
            return None
        score = max(0, min(100, int(round(float(parsed.get("score", base_score))))))
        relevant = bool(parsed.get("relevant", score >= plan.min_relevance_score))
        watch_ratio = max(0.15, min(1.0, float(parsed.get("watch_ratio", 0.65 if relevant else 0.25))))
        should_like = bool(parsed.get("should_like", False)) and relevant and score >= plan.min_relevance_score
        expand_caption = bool(parsed.get("expand_caption", False)) and len(item.text or "") > 90
        reason = str(parsed.get("reason") or "").strip()[:100] or "LLM judged persona fit"

        raw_new_kws = parsed.get("new_keywords") or []
        clean_kws: List[str] = []
        if isinstance(raw_new_kws, list) and score >= 75:
            seen_kw: set[str] = set()
            for k in raw_new_kws:
                ks = str(k or "").strip().lstrip("#").strip()
                if 3 <= len(ks) <= 48 and ks.lower() not in seen_kw:
                    seen_kw.add(ks.lower())
                    clean_kws.append(ks)
                if len(clean_kws) >= 6:
                    break

        idea_worthy = bool(parsed.get("idea_worthy", False)) and relevant and score >= 78
        idea_hook = str(parsed.get("idea_hook") or "").strip()[:160] if idea_worthy else ""
        idea_angle = str(parsed.get("idea_angle") or "").strip()[:240] if idea_worthy else ""

        return ActionDecision(
            relevant=relevant,
            score=score,
            watch_ratio=watch_ratio,
            should_like=should_like,
            expand_caption=expand_caption,
            reason=reason,
            source="local_llm",
            new_keywords=clean_kws,
            idea_worthy=idea_worthy,
            idea_hook=idea_hook,
            idea_angle=idea_angle,
        )
    except Exception:
        return None
