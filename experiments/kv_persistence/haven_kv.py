"""Haven Everyday pilot: native llama-swap lifecycle, session-local slot cache.
No packages installed. Original config and launcher are never written.
"""
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# Embedded Python can omit the entry script directory from sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ownership import own_process_tree, watch_gateway, kernel, ROOT, SWAP, WORK

SELF = Path(__file__).resolve()
STARTUP = 300
UNLOAD = 30
SAVE_TIMEOUT = 18
RESTORE_TIMEOUT = 30
SESSIONS = Path(r'C:\HavenExample\Haven-v2-Private\PilotSessions')


def atomic_json(path, value):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(value), encoding='utf-8')
    os.replace(tmp, path)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def event(directory, name, **fields):
    line = json.dumps(dict(event=name, time=time.time(), **fields))
    print('[Haven KV] ' + line, flush=True)
    with (directory / 'events.jsonl').open('a', encoding='utf-8') as f:
        f.write(line + '\n')


def request(port, path, body=None, timeout=3):
    data = None if body is None else json.dumps(body).encode('utf-8')
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data,
                                 headers={'Content-Type':'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
        return json.loads(r.read())


def parse_config(text):
    # Deliberately match the current uploaded layout. Refuse rather than silently
    # drop a model setting if the user edits the command or lifecycle fields.
    pat = r'(?m)^  bonsai_q8_64k:\s*\n    cmd: >\s*\n((?:^      [^\n]+\n)+)'
    m = re.search(pat, text)
    if not m or len(re.findall(pat, text)) != 1:
        raise RuntimeError('Everyday command layout changed; inspect config manually')
    args = shlex.split(' '.join(x.strip() for x in m.group(1).splitlines()))
    if args[0].lower() != 'c:/havenexample/bonsai-demo/bin/cuda/llama-server.exe' or args.count('${PORT}') != 1:
        raise RuntimeError('Unexpected model executable or port macro')
    if any(a == '--path' or a.startswith('--path=') for a in args):
        raise RuntimeError('Existing static path conflicts with readiness gate')
    for flag, val in [('-np','1'),('-c','65536'),('-ctk','q8_0'),('-ctv','q8_0')]:
        if args.count(flag) != 1 or args[args.index(flag)+1] != val:
            raise RuntimeError('Unexpected Everyday setting: ' + flag)
    if args.count('--slot-save-path') > 1:
        raise RuntimeError('Multiple slot-save-path options')
    if '--slot-save-path' in args:
        i = args.index('--slot-save-path'); del args[i:i+2]
    rest = re.split(r'(?m)^  \S[^\n]*:\s*$', text[m.end():], maxsplit=1)[0]
    if re.search(r'(?m)^    (cmdStop|checkEndpoint|unloadTimeout):', rest):
        raise RuntimeError('Existing lifecycle settings conflict')
    return m, args


def generated_config(text, directory, probe=False):
    m, args = parse_config(text)
    py, script, d = Path(sys.executable).as_posix(), SELF.as_posix(), directory.as_posix()
    prefix = f'"{py}" "{script}"'
    cmd = f'{prefix} start "{d}" ${{PORT}}'
    stop = f'{prefix} stop "{d}" ${{PORT}} ${{PID}}'
    replacement = ('  bonsai_q8_64k:\n'
                   f'    cmd: {json.dumps(cmd)}\n'
                   f'    cmdStop: {json.dumps(stop)}\n'
                   '    checkEndpoint: /haven-ready.txt\n'
                   f'    unloadTimeout: {UNLOAD}\n')
    if probe:
        # Only the real Everyday backend and a lightweight switch target.
        result = ('healthCheckTimeout: 300\nmodels:\n' + replacement +
                  '    useModelName: bonsai\n'
                  '  kv_dummy:\n' + f'    cmd: {json.dumps(prefix + " dummy ${PORT}")}\n'
                  '    checkEndpoint: /health\n')
    else:
        result = text[:m.start()] + replacement + text[m.end():]
    return result, args


def identity(args):
    # Fast compatibility fingerprint: exact launch args + file metadata. No
    # cross-session reuse. In-place edits preserving size/mtime are not detected.
    paths = [args[0]]
    for flag in ('-m','--mmproj','--lora','--kv-mean-center'):
        for i, a in enumerate(args[:-1]):
            if a == flag:
                paths.append(args[i+1])
    files = []
    for name in paths:
        p = Path(name); s = p.stat()
        files.append([str(p.resolve()), s.st_size, s.st_mtime_ns])
    return hashlib.sha256(json.dumps([args,files],sort_keys=True).encode()).hexdigest()


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            block = f.read(4*1024*1024)
            if not block:
                return h.hexdigest()
            h.update(block)


def invalidate(directory):
    # Delete commit marker FIRST. A crash can leave bytes, but not a valid cache.
    for name in ('commit.json','slot.bin','pending.bin','commit.json.tmp'):
        (directory / 'cache' / name).unlink(missing_ok=True)


def safe_invalidate(directory):
    try:
        invalidate(directory)
        return True
    except OSError:
        # A separate marker disables future restore/save for this session. If
        # even this cannot be created, fail closed instead of reusing stale data.
        (directory / 'cache-disabled').touch()
        event(directory, 'cache_disabled', reason='cannot_remove_snapshot')
        return False


def validate_cache(directory, fingerprint):
    if (directory / 'cache-disabled').exists():
        return None
    c = directory / 'cache'; meta = c / 'commit.json'; path = c / 'slot.bin'
    if not meta.exists():
        return None
    m = read_json(meta)
    if (m['identity'] != fingerprint or m['size'] <= 0 or m['tokens'] <= 0 or
        path.stat().st_size != m['size'] or digest(path) != m['sha256']):
        raise RuntimeError('Cache compatibility or integrity check failed')
    return m


def save_cache(directory, port, fingerprint):
    if (directory / 'cache-disabled').exists():
        return
    if not safe_invalidate(directory):
        return
    c = directory / 'cache'; pending = c / 'pending.bin'
    slots = request(port, '/slots')
    if len(slots) != 1 or slots[0]['id'] != 0 or slots[0]['is_processing']:
        event(directory, 'save_skipped', reason='slot_not_idle')
        return
    t = time.monotonic()
    r = request(port, '/slots/0?action=save', {'filename':'pending.bin'}, timeout=SAVE_TIMEOUT)
    if r.get('id_slot') != 0 or r.get('n_saved',0) <= 0:
        event(directory, 'save_skipped', reason='empty_or_unsupported_slot')
        safe_invalidate(directory); return
    size = pending.stat().st_size
    if size <= 0 or size != r.get('n_written'):
        raise RuntimeError('Save response/file size mismatch')
    sha = digest(pending)
    os.replace(pending, c / 'slot.bin')
    atomic_json(c / 'commit.json', dict(identity=fingerprint,size=size,tokens=r['n_saved'],sha256=sha))
    event(directory, 'save', tokens=r['n_saved'], bytes=size, seconds=round(time.monotonic()-t,3))


def terminate(child):
    if child is not None and child.poll() is None:
        child.terminate()
        child.wait(timeout=5)


def wait_native(child, port, stopfile, deadline):
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError('Bonsai exited: ' + str(child.returncode))
        if stopfile.exists():
            return False
        try:
            r = request(port, '/health', timeout=2)
            if r.get('status') == 'ok':
                return True
        except Exception:
            pass
        time.sleep(.2)
    raise RuntimeError('Native readiness timed out')


def start(directory, port):
    # Both primitives passed the user's four ownership cases independently.
    job = own_process_tree()
    parent = watch_gateway()
    marker = directory / 'static/haven-ready.txt'
    stopfile = directory / 'stop.json'; stopped = directory / 'stopped.json'
    for path in (marker, stopfile, stopped):
        path.unlink(missing_ok=True)
    instance = uuid.uuid4().hex
    original = read_json(directory / 'args.json')
    fingerprint = identity(original)
    args = [str(port) if a == '${PORT}' else a for a in original]
    args += ['--slot-save-path', str(directory/'cache'), '--path', str(directory/'static')]
    atomic_json(directory/'state.json', dict(instance=instance,wrapper=os.getpid(),port=port,gateway=parent))
    child = None
    def launch():
        p = subprocess.Popen(args,cwd=WORK,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        atomic_json(directory/'state.json',dict(instance=instance,wrapper=os.getpid(),port=port,gateway=parent,child=p.pid))
        event(directory,'start', child=p.pid, port=port)
        return p
    try:
        deadline = time.monotonic()+STARTUP
        child = launch()
        if not wait_native(child,port,stopfile,deadline):
            return
        try:
            m = validate_cache(directory,fingerprint)
        except Exception as e:
            event(directory,'cache_rejected', reason=type(e).__name__)
            safe_invalidate(directory); m = None
        if m and not stopfile.exists():
            t = time.monotonic()
            try:
                r = request(port,'/slots/0?action=restore',{'filename':'slot.bin'},timeout=RESTORE_TIMEOUT)
                if r.get('id_slot') != 0 or r.get('n_restored') != m['tokens'] or r.get('n_read') != m['size']:
                    raise RuntimeError('Restore response mismatch')
                event(directory,'restore',tokens=r['n_restored'],seconds=round(time.monotonic()-t,3))
            except Exception as e:
                # A failed/timed-out restore may have changed the live slot. A
                # genuinely clean child is safer than forwarding into that state.
                event(directory,'restore_fallback',reason=type(e).__name__)
                terminate(child); child = None
                safe_invalidate(directory)
                if stopfile.exists(): return
                child = launch()
                if not wait_native(child,port,stopfile,deadline): return
        # Consume the checkpoint; never restore a previous snapshot if a future
        # unload fails to save. No duplicate checkpoint while model is resident.
        safe_invalidate(directory)
        if stopfile.exists(): return
        marker.write_text('READY',encoding='ascii')
        event(directory,'gate_open')
        while child.poll() is None and not stopfile.exists():
            time.sleep(.1)
        if child.poll() is not None:
            raise RuntimeError('Bonsai exited unexpectedly: '+str(child.returncode))
        marker.unlink(missing_ok=True)
        if read_json(stopfile).get('instance') == instance and not (directory/'shutdown').exists():
            try:
                if identity(original) != fingerprint:
                    raise RuntimeError('Model files changed during session')
                save_cache(directory,port,fingerprint)
            except Exception as e:
                event(directory,'save_fallback',reason=type(e).__name__)
                safe_invalidate(directory)
    finally:
        marker.unlink(missing_ok=True)
        terminate(child)
        event(directory,'child_stopped',child=child.pid if child else None)
        atomic_json(stopped,{'instance':instance})


def stop(directory,port,pid):
    s=read_json(directory/'state.json')
    if (s['wrapper'] != pid or s['port'] != port or s['gateway'] != os.getppid()):
        raise RuntimeError('Stop hook identity mismatch')
    atomic_json(directory/'stop.json',{'instance':s['instance']})
    end=time.monotonic()+UNLOAD-2
    while time.monotonic()<end:
        p=directory/'stopped.json'
        if p.exists() and read_json(p).get('instance') == s['instance']:
            return
        time.sleep(.1)
    raise RuntimeError('Stop hook budget exceeded; llama-swap must terminate wrapper')


class JobAccounting(C.Structure):
    _fields_=[(n,C.c_int64) for n in ('TotalUserTime','TotalKernelTime','ThisPeriodTotalUserTime','ThisPeriodTotalKernelTime')]+[(n,W.DWORD) for n in ('TotalPageFaultCount','TotalProcesses','ActiveProcesses','TotalTerminatedProcesses')]


def active_job(job):
    k=kernel(); f=k.QueryInformationJobObject
    f.argtypes=[W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.c_void_p]; f.restype=W.BOOL
    info=JobAccounting()
    if not f(job,1,C.byref(info),C.sizeof(info),None):
        raise C.WinError(C.get_last_error())
    return info.ActiveProcesses


def choose_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); return s.getsockname()[1]


def preflight():
    if os.name!='nt': raise RuntimeError('Windows-only pilot')
    ps = ("Get-CimInstance Win32_Process | Where-Object { "
          "$_.Name -in @('llama-swap.exe','llama-server.exe') -or "
          "($_.Name -match '^python(w)?\\.exe$' -and $_.CommandLine -match 'ComfyUI[\\\\/]main\\.py') "
          "} | Select-Object -ExpandProperty ProcessId")
    active=subprocess.check_output([r'C:\HavenExample\PowerShell7\PowerShell-7.7.1-win-x64\pwsh.exe','-NoProfile','-Command',ps],text=True).strip()
    if active: raise RuntimeError('Stop existing llama-swap/Bonsai/ComfyUI first; active PID(s): '+active)
    if not SWAP.is_file(): raise RuntimeError('Missing llama-swap')


def dummy(port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            b=b'{"status":"ok"}'; self.send_response(200); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        def log_message(self,*args): pass
    ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()


def probe_requests(directory, port, gateway):
    end=time.monotonic()+20
    while time.monotonic()<end:
        if gateway.poll() is not None: raise RuntimeError('Gateway exited before ready')
        try: request(port,'/v1/models'); break
        except Exception: time.sleep(.2)
    else: raise RuntimeError('Gateway readiness timeout')
    base='/upstream/bonsai_q8_64k/completion'
    prompt='\n'.join(f'Record {i} contains a blue mountain, a silver river, and a wooden bridge.' for i in range(1,601))+'\nAnswer with one word: ready.'
    body=dict(prompt=prompt,n_predict=1,cache_prompt=True,id_slot=0,temperature=0)
    first=request(port,base,body,timeout=360)
    print('First timings:',first['timings'],flush=True)
    request(port,'/upstream/kv_dummy/health',timeout=90)
    if not (directory/'cache/commit.json').exists(): raise RuntimeError('No committed snapshot')
    second=request(port,base,dict(body,prompt=prompt+'\nThe video generation finished. Summarize the result.'),timeout=360)
    t=second['timings']; reuse=t['cache_n']/(t['cache_n']+t['prompt_n'])
    print('Restored timings:',t,flush=True); print(f'Prompt cache reuse: {reuse:.2%}',flush=True)
    if reuse<.95: raise RuntimeError('Reuse below 95% regression target')
    events=[json.loads(l)['event'] for l in (directory/'events.jsonl').read_text().splitlines()]
    if events != ['start','gate_open','save','child_stopped','start','restore','gate_open']:
        raise RuntimeError('Unexpected lifecycle order: '+str(events))
    # Force gateway exit while Bonsai is active; watchdog + nested job must clean it.
    gateway.kill(); gateway.wait(timeout=10)


def process_birth(k, handle):
    # FILETIME is a 64-bit creation timestamp, not an elapsed time.
    f = k.GetProcessTimes
    f.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
    f.restype = W.BOOL
    times = [W.FILETIME() for _ in range(4)]
    if not f(handle, *(C.byref(t) for t in times)):
        raise C.WinError(C.get_last_error())
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def open_launcher(k):
    # Bind the live supervisor to its actual launching process, not a window
    # title or a recurring PID lookup. Check for PID reuse before accepting it.
    h = k.OpenProcess(0x00100000 | 0x1000, False, os.getppid())
    if not h:
        raise C.WinError(C.get_last_error())
    try:
        if (process_birth(k, h) > process_birth(k, k.GetCurrentProcess()) or
                k.WaitForSingleObject(h, 0) != 258):
            raise RuntimeError('Launching process has already exited')
        return h
    except BaseException:
        k.CloseHandle(h)
        raise


def wait_live(directory, gateway, k, launcher):
    # No timeout on normal inference. Poll only the local shutdown controls.
    while gateway.poll() is None:
        if (directory / 'shutdown-request').exists():
            return 'explicit_stop'
        status = k.WaitForSingleObject(launcher, 0)
        if status == 0:
            return 'launcher_exited'
        if status != 258:
            raise RuntimeError('Launcher process wait failed')
        try:
            gateway.wait(timeout=.25)
        except subprocess.TimeoutExpired:
            pass
    return 'gateway_exited'


def stop_live():
    if os.name != 'nt':
        raise RuntimeError('Windows-only pilot')
    k = kernel()
    active = []
    try:
        for d in SESSIONS.glob('session-*'):
            control = d / 'live-control.json'
            try:
                m = read_json(control)
            except FileNotFoundError:
                continue
            h = k.OpenProcess(0x00100000 | 0x1000, False, int(m['pid']))
            if not h:
                # ERROR_INVALID_PARAMETER: PID no longer exists. Other errors
                # are not evidence of termination; report instead of guessing.
                if C.get_last_error() == 87:
                    continue
                raise C.WinError(C.get_last_error())
            keep = False
            try:
                if process_birth(k, h) != m['birth']:
                    continue
                status = k.WaitForSingleObject(h, 0)
                if status == 0:
                    continue
                if status != 258:
                    raise RuntimeError('Supervisor process wait failed')
                active.append((d,h)); keep = True
            finally:
                if not keep:
                    k.CloseHandle(h)
        if not active:
            print('No active v3 KV pilot supervisor found.', flush=True)
            return
        if len(active) != 1:
            raise RuntimeError('Multiple active sessions found; refusing ambiguous shutdown')
        d,h = active[0]
        (d/'shutdown-request').touch()
        print('Stop requested for:', d, flush=True)
        if k.WaitForSingleObject(h, 65000) != 0:
            raise RuntimeError('Stop not confirmed within 65 seconds; inspect processes, do not restart yet')
        if (d/'cache').exists() or (d/'static').exists():
            raise RuntimeError('Supervisor exited but session cleanup not verified: ' + str(d))
        print('RESULT: SUPERVISOR EXITED; SESSION CACHE DELETED', flush=True)
    finally:
        for d,h in active:
            k.CloseHandle(h)


def run(probe):
    preflight()
    # This outer job adds ownership for the gateway and all descendants, including
    # otherwise unmodified ComfyUI/other profiles, if nested jobs work locally.
    job=own_process_tree()
    k=kernel() if not probe else None
    launcher=open_launcher(k) if not probe else None
    d=SESSIONS/('session-'+uuid.uuid4().hex)
    for name in ('static','cache'): (d/name).mkdir(parents=True,exist_ok=True)
    text=(ROOT/'config.yaml').read_text(encoding='utf-8-sig')
    config,args=generated_config(text,d,probe)
    identity(args)
    atomic_json(d/'args.json',args)
    cfg=d/'runtime.yaml'; cfg.write_text(config,encoding='utf-8')
    port=choose_port() if probe else 8090
    print('Session:',d,flush=True)
    gateway=None; ok=False
    try:
        gateway=subprocess.Popen([str(SWAP),'-config',str(cfg),'-listen',f'127.0.0.1:{port}'],cwd=WORK,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        if probe: probe_requests(d,port,gateway)
        else:
            atomic_json(d/'live-control.json',dict(pid=os.getpid(),birth=process_birth(k,k.GetCurrentProcess())))
            print('Haven Everyday pilot gateway running; Ctrl+C or stop-live stops it.',flush=True)
            try:
                reason=wait_live(d,gateway,k,launcher)
            except KeyboardInterrupt:
                reason='console_interrupt'
            print('Stopping gateway: '+reason,flush=True)
        ok=True
    finally:
        if gateway is not None and gateway.poll() is None:
            (d/'shutdown').touch()
            try:
                gateway.send_signal(signal.CTRL_BREAK_EVENT); gateway.wait(timeout=35)
            except (OSError,subprocess.TimeoutExpired):
                gateway.kill(); gateway.wait(timeout=10)
        deadline=time.monotonic()+8
        while active_job(job)>1 and time.monotonic()<deadline: time.sleep(.1)
        if active_job(job)>1:
            print('FAIL: descendants remain; exiting closes outer job and kills them. Cache directory retained; never reused.',flush=True)
            os._exit(2)
        # All job members except supervisor exited. Delete only this session's
        # private checkpoint and readiness data. Retain non-content event log.
        shutil.rmtree(d/'cache'); shutil.rmtree(d/'static')
        (d/'live-control.json').unlink(missing_ok=True)
        if launcher is not None:
            k.CloseHandle(launcher)
        print('All managed descendants exited; session cache deleted.',flush=True)
    if ok and probe: print('RESULT: COMBINED KV AND OWNERSHIP PASS',flush=True)


if __name__=='__main__':
    try:
        mode=sys.argv[1] if len(sys.argv)>1 else 'probe'
        if mode=='probe': run(True)
        elif mode=='live':
            if sys.argv[2:] != ['--allow-real-chat-cache']:
                raise RuntimeError('Live mode writes recoverable private chat state; explicit --allow-real-chat-cache required')
            run(False)
        elif mode=='stop-live':
            if sys.argv[2:]: raise RuntimeError('stop-live takes no arguments')
            stop_live()
        elif mode=='start': start(Path(sys.argv[2]),int(sys.argv[3]))
        elif mode=='stop': stop(Path(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]))
        elif mode=='dummy': dummy(int(sys.argv[2]))
        else: raise RuntimeError('Unknown mode')
    except Exception as exc:
        print('RESULT: FAILED -',repr(exc),file=sys.stderr,flush=True); sys.exit(1)
