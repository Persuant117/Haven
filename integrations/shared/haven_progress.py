"""Haven live progress: observation only; the original managed POST owns the job."""
import asyncio
import ctypes
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

import aiohttp

LOG = logging.getLogger("haven.progress")
DATA = Path(r"C:\HavenExample\Haven-v2\build\helpers")
JOBS = Path(r"C:\HavenExample\Haven-v2-Private\haven_progress_jobs")
DEFAULTS = {"enabled": True, "interval_seconds": 5.0, "gpu": True, "ram": True}


def config():
    out = dict(DEFAULTS)
    try:
        user = json.loads((DATA / "haven_progress_settings.json").read_text(encoding="utf-8-sig"))
        for key in ("enabled", "gpu", "ram"):
            if isinstance(user.get(key), bool):
                out[key] = user[key]
        interval = float(user.get("interval_seconds", 5))
        if math.isfinite(interval) and interval >= 0.5:
            out["interval_seconds"] = interval
    except Exception:
        pass
    return out


def elapsed(seconds):
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h else f"{m}m {s:02d}s"


def _ram():
    try:
        import psutil
        m = psutil.virtual_memory()
        return f"RAM: {(m.total-m.available)/2**30:.1f}/{m.total/2**30:.1f} GiB"
    except Exception:
        pass
    if os.name == "nt":
        try:
            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in (
                        "total", "available", "page_total", "page_available",
                        "virtual_total", "virtual_available", "extended_available")]
            m = MemoryStatus()
            m.length = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return f"RAM: {(m.total-m.available)/2**30:.1f}/{m.total/2**30:.1f} GiB"
        except Exception:
            pass
    return None


def _gpu_sync():
    try:
        binary = shutil.which("nvidia-smi")
        if not binary and os.name == "nt":
            fallback = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
            if fallback.is_file():
                binary = str(fallback)
        if not binary:
            return []
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        result = subprocess.run(
            [binary, "--query-gpu=index,utilization.gpu,temperature.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=2.0, check=False, **kwargs)
        if result.returncode != 0:
            return []
        rows = []
        for line in result.stdout.decode(errors="replace").splitlines():
            cols = [v.strip() for v in line.split(",")]
            if len(cols) != 5:
                continue
            idx, util, temp, used, total = cols
            pieces = []
            if util.isdigit():
                pieces.append(f"{util}%")
            if temp.isdigit():
                pieces.append(f"{temp} C")
            if used.isdigit() and total.isdigit():
                pieces.append(f"VRAM: {int(used)/1024:.1f}/{int(total)/1024:.1f} GiB")
            if pieces:
                rows.append(f"GPU {idx}: " + " | ".join(pieces))
        return rows
    except Exception:
        return []


async def _gpu():
    # Works with Windows Selector as well as Proactor event loops. A cancelled
    # observer may leave one subprocess call to finish its own short timeout.
    return await asyncio.to_thread(_gpu_sync)


class State:
    def __init__(self, workflow):
        self.classes = {str(k): str(v.get("class_type", "")) for k, v in workflow.items()
                        if isinstance(v, dict)}
        self.prompt_id = None
        self.phase = "Waiting for managed execution / result"
        self.node = None
        self.steps = None

    def bind(self, prompt_id):
        self.prompt_id = prompt_id
        self.phase = "Submitted; awaiting execution events"
        self.node = None
        self.steps = None

    def disconnected(self):
        self.phase = "Execution status unavailable; still waiting for result"
        self.node = None
        self.steps = None

    def _node(self, node):
        self.node = str(node) if node is not None else None
        self.steps = None
        name = self.classes.get(self.node, "")
        lower = name.lower()
        if "sampler" in lower or "sampling" in lower:
            self.phase = "Sampling"
        elif "decode" in lower:
            self.phase = "Decoding"
        elif "save" in lower or "video combine" in lower or "videocombine" in lower:
            self.phase = "Saving"
        elif "loader" in lower or "load" in lower:
            self.phase = "Loading / preparing"
        else:
            self.phase = f"Executing {name}" if name else "Executing"

    def event(self, message):
        # Do not trust unrelated/broadcast events, or events without a verified prompt ID.
        if not isinstance(message, dict):
            return
        data = message.get("data")
        if not isinstance(data, dict) or not self.prompt_id or data.get("prompt_id") != self.prompt_id:
            return
        typ = message.get("type")
        if typ == "execution_start":
            self.phase = "Executing / preparing"
            self.node = self.steps = None
        elif typ == "executing":
            if data.get("node") is None:
                self.phase = "Execution ended; awaiting result"
                self.node = self.steps = None
            else:
                self._node(data["node"])
        elif typ == "progress":
            self._progress(data.get("node"), data.get("value"), data.get("max"))
        elif typ == "progress_state":
            nodes = data.get("nodes")
            if isinstance(nodes, dict):
                active = [(k, v) for k, v in nodes.items()
                          if isinstance(v, dict) and v.get("state") == "running"]
                # Ambiguous parallel progress is intentionally not combined.
                if len(active) == 1:
                    k, v = active[0]
                    # Registry initialization uses a placeholder 0/1.
                    # Wait for a meaningful counter or a direct progress event.
                    if not (v.get("value") == 0 and v.get("max") == 1):
                        self._progress(k, v.get("value"), v.get("max"))
        elif typ in ("execution_error", "execution_interrupted"):
            self.phase = "Backend reported interruption/error; awaiting result"
            self.node = self.steps = None
        elif typ == "execution_success":
            self.phase = "Execution finished; awaiting result"
            self.node = self.steps = None

    def _progress(self, node, value, maximum):
        if node is None:
            return
        if str(node) != self.node:
            self._node(node)
        try:
            if isinstance(value, bool) or isinstance(maximum, bool):
                return
            v, m = float(value), float(maximum)
            if not (math.isfinite(v) and math.isfinite(m) and 0 <= v <= m and m > 0):
                return
            self.steps = (v, m)
        except (TypeError, ValueError, OverflowError):
            pass

    def description(self):
        if not self.steps:
            return self.phase
        v, m = self.steps
        label = "Sampling" if self.phase == "Sampling" else f"{self.phase} - node progress"
        return f"{label}: {v:g}/{m:g} ({v/m:.0%})"


def _rendezvous(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = data["prompt_id"]
        port = data["port"]
        if isinstance(pid, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", pid) and \
                isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535:
            return pid, port
    except Exception:
        pass
    return None


async def _events(state, token, job_path):
    # This socket goes directly to the already-running loopback backend, never llama-swap.
    # The only managed request is the generation POST.
    while True:
        info = _rendezvous(job_path)
        if not info:
            await asyncio.sleep(0.25)
            continue
        pid, port = info
        state.bind(pid)
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=2)
            ) as session:
                async with session.ws_connect(
                    f"http://127.0.0.1:{port}/ws", params={"clientId": token},
                    heartbeat=15
                ) as ws:
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                state.event(json.loads(msg.data))
                            except Exception:
                                LOG.debug("Ignored invalid progress event", exc_info=True)
                        elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                            break
        except Exception:
            LOG.debug("Native progress socket unavailable", exc_info=True)
        state.disconnected()
        await asyncio.sleep(0.75)


async def _report(state, emitter, label, settings, start):
    while True:
        parts = []
        if settings["gpu"]:
            gpu = await _gpu()
            parts.extend(gpu or ["GPU telemetry unavailable"])
        if settings["ram"]:
            parts.append(_ram() or "RAM telemetry unavailable")
        description = f"{label} | {state.description()} | Elapsed: {elapsed(time.monotonic()-start)}"
        if parts:
            description += " | " + " | ".join(parts)
        try:
            # Only the UI receives these events, never the model's tool result.
            await emitter({"type": "status", "data": {"description": description, "done": False}})
        except Exception:
            LOG.debug("Haven status emitter unavailable", exc_info=True)
        await asyncio.sleep(settings["interval_seconds"])


async def _post(session, endpoint, payload, headers=None):
    kwargs = {"json": payload}
    if headers:
        kwargs["headers"] = headers
    async with session.post(endpoint, **kwargs) as response:
        if response.status >= 400:
            raise RuntimeError(f"Execution HTTP {response.status}: {await response.text()}")
        return await response.json()


async def execute(session, endpoint, payload, emitter, label):
    """Same POST, timeout, and returned JSON as the original tool. Never retries."""
    # Observer setup failures cannot cause an automatic second submission.
    try:
        settings = config()
        if not settings["enabled"] or not callable(emitter):
            state = None
        else:
            token = uuid.uuid4().hex
            job_path = JOBS / (token + ".json")
            state = State(payload.get("workflow", {}))
            start = time.monotonic()
    except Exception:
        LOG.debug("Haven progress setup unavailable", exc_info=True)
        state = None
    tasks = []
    headers = None
    try:
        if state is not None:
            try:
                tasks.append(asyncio.create_task(_events(state, token, job_path)))
                tasks.append(asyncio.create_task(_report(state, emitter, label, settings, start)))
                headers = {"X-Haven-Progress": token}
            except Exception:
                LOG.debug("Haven progress task setup unavailable", exc_info=True)
        return await _post(session, endpoint, payload, headers)
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
