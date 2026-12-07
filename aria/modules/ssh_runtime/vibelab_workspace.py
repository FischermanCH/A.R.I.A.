"""SSH-backed implementation of the neutral VibeLab workspace port."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import select
import shlex
import time
from typing import Any, Callable

import paramiko

from .vibelab_sandbox import PROBE_COMMAND

from aria.modules.platform_primitives.remote_workspace import (
    RemoteDirectoryListing,
    RemoteWorkspaceInfo,
)


@dataclass(frozen=True, slots=True)
class _RemoteFileResult:
    path: str
    size: int
    reused: bool = False


@dataclass(frozen=True, slots=True)
class _RemoteProbeResult:
    available: bool
    version: str = ""
    binary_path: str = ""
    login_status: str = "unknown"
    capabilities: tuple[str, ...] = ()
    error: str = ""
    sandbox: str = ""        # "ok" | "missing" | "blocked" | "" (not probed): can the host run the agent inside bubblewrap?


# Capability needles matched literally (substring) against `claude --help`.
# This is the exact flag set ARIA launches Claude with; every needle must be a
# string the real 2.1.310 help actually prints. Drift here silently blocks every
# Claude run via agent_runtime's required-capability gate (see test_alpha1070).
CLAUDE_HELP_CAPABILITY_NEEDLES: dict[str, tuple[str, ...]] = {
    "stream-json": ("--input-format <format>", "--output-format <format>"),
    "partial-messages": ("--include-partial-messages",),
    "permission-prompt-tool": ("--permission-prompt-tool",),
    "verbose": ("--verbose",),
    "model": ("--model <model>",),
    "resume": ("--resume [value]",),
}

# Optional capabilities: never required to start a run (the required set above is a contract, see test_alpha1070).
# `effort` lets ARIA pass the chosen effort level to Claude.
CLAUDE_OPTIONAL_CAPABILITY_NEEDLES: dict[str, tuple[str, ...]] = {
    "effort": ("--effort <level>",),
}

# claude 2.1.310's --help is ~22 KB and `--verbose` sits near its end (offset
# ~18.7k). `_run` caps stdout at 16_000 for ordinary remote ops; that cap
# dropped the verbose capability and blocked every Claude run (alpha1070 live).
# The probe reads with this larger, still-bounded limit (see test_alpha1071).
CLAUDE_PROBE_OUTPUT_LIMIT = 65_536


class SSHPTYSession:
    """Ephemeral PTY. Input and output are deliberately never persisted."""

    def __init__(self, client: paramiko.SSHClient, channel: paramiko.Channel) -> None:
        self._client = client
        self._channel = channel

    async def read(self, limit: int = 32_768) -> bytes:
        def consume() -> bytes:
            if self._channel.recv_ready():
                return bytes(self._channel.recv(max(1, min(limit, 65_536))))
            return b""
        return await asyncio.to_thread(consume)

    def read_blocking(self, limit: int = 32_768) -> bytes:
        """Wait for PTY data in the lease's dedicated reader thread."""

        if self.closed:
            return b""
        ready, _, _ = select.select([self._channel], [], [], 1.0)
        if not ready or not self._channel.recv_ready():
            return b""
        return bytes(self._channel.recv(max(1, min(limit, 65_536))))

    async def probe(self) -> bool:
        return not self.closed and bool(await asyncio.to_thread(lambda: self._channel.send_ready()))

    async def write(self, payload: bytes) -> None:
        await asyncio.to_thread(self._channel.sendall, bytes(payload)[:65_536])

    async def resize(self, columns: int, rows: int) -> None:
        await asyncio.to_thread(
            self._channel.resize_pty,
            width=max(20, min(int(columns), 500)), height=max(5, min(int(rows), 200)),
        )

    @property
    def closed(self) -> bool:
        return bool(self._channel.closed or self._channel.exit_status_ready())

    async def close(self) -> None:
        def finish() -> None:
            self._channel.close()
            self._client.close()
        await asyncio.to_thread(finish)


_BINARY_RE = re.compile(r"^[A-Za-z0-9_./+-]{1,300}$")


class SSHRemoteWorkspaceAdapter:
    def __init__(self, settings_getter: Callable[[], Any]) -> None:
        self._settings_getter = settings_getter

    def _profile(self, ssh_ref: str) -> Any:
        profiles = getattr(getattr(self._settings_getter(), "connections", None), "ssh", {}) or {}
        profile = profiles.get(str(ssh_ref or "").strip())
        if profile is None:
            raise ValueError("vibelab_ssh_connection_not_found")
        return profile

    @staticmethod
    def _ssh_args(profile: Any, command: str) -> list[str]:
        policy = str(getattr(profile, "strict_host_key_checking", "accept-new") or "accept-new")
        if policy not in {"yes", "no", "accept-new"}:
            policy = "accept-new"
        args = [
            "ssh", "-p", str(int(getattr(profile, "port", 22) or 22)),
            "-o", "BatchMode=yes", "-o", f"StrictHostKeyChecking={policy}",
            "-o", f"ConnectTimeout={min(10, max(2, int(getattr(profile, 'timeout_seconds', 10) or 10)))}",
        ]
        key_path = str(getattr(profile, "key_path", "") or "").strip()
        if key_path:
            args.extend(["-i", key_path])
        if policy == "no":
            args.extend(["-o", "UserKnownHostsFile=/dev/null"])
        args.extend([f"{getattr(profile, 'user', '')}@{getattr(profile, 'host', '')}", command])
        return args

    async def _run(self, ssh_ref: str, command: str, *, timeout: float = 8.0, max_stdout: int = 16_000) -> tuple[int, str, str]:
        profile = self._profile(ssh_ref)
        if not str(getattr(profile, "host", "") or "").strip() or not str(getattr(profile, "user", "") or "").strip():
            raise ValueError("vibelab_ssh_connection_invalid")
        # A just-recovered SSH daemon can reject the first couple of fresh
        # transports with exit 255 while its listener/session state settles.
        # Keep this retry bounded and limited to connection-level failures;
        # command failures and any command output remain authoritative.
        max_attempts = 4
        for attempt in range(max_attempts):
            process = await asyncio.create_subprocess_exec(
                *self._ssh_args(profile, command), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
                raise TimeoutError("vibelab_remote_timeout") from None
            result = (
                int(process.returncode or 0), stdout.decode("utf-8", "replace")[:max_stdout],
                stderr.decode("utf-8", "replace")[:2000],
            )
            if result[0] != 255 or result[1] or attempt == max_attempts - 1:
                return result
            await asyncio.sleep(0.1 * (attempt + 1))
        return result

    async def validate_workspace(self, *, ssh_ref: str, root: str, relative_path: str) -> str:
        info = await self.inspect_workspace(
            ssh_ref=ssh_ref, root=root, path=relative_path,
        )
        if not info.exists:
            raise ValueError("vibelab_workspace_not_found")
        return info.resolved_path

    async def inspect_workspace(
        self, *, ssh_ref: str, root: str, path: str
    ) -> RemoteWorkspaceInfo:
        clean_root = str(root or "").strip().rstrip("/") or "/"
        raw_path = str(path or "").strip()
        if not clean_root.startswith("/") or not raw_path or ".." in PurePosixPath(raw_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        script = """import json,os,subprocess,sys
root=os.path.realpath(sys.argv[1]); raw=sys.argv[2]
candidate=os.path.realpath(raw if os.path.isabs(raw) else os.path.join(root,raw))
exists=os.path.isdir(candidate); is_git=False; branch=''
if exists:
 p=subprocess.run(['git','-C',candidate,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=2)
 is_git=p.returncode==0 and os.path.realpath(p.stdout.strip())==candidate
 if is_git:
  b=subprocess.run(['git','-C',candidate,'branch','--show-current'],text=True,capture_output=True,timeout=2)
  branch=b.stdout.strip()[:160] if b.returncode==0 else ''
print(json.dumps({'root':root,'resolved_path':candidate,'exists':exists,'is_git_repo':is_git,'branch':branch}))"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(clean_root)} "
            f"{shlex.quote(raw_path)}"
        )
        code, stdout, _stderr = await self._run(ssh_ref, command, timeout=5.0)
        if code != 0:
            raise ValueError("vibelab_workspace_realpath_failed")
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_workspace_realpath_failed") from exc
        real_root = str(payload.get("root") or "").rstrip("/") or "/"
        resolved = str(payload.get("resolved_path") or "").rstrip("/") or "/"
        if resolved != real_root and not resolved.startswith(real_root.rstrip("/") + "/"):
            raise ValueError("vibelab_workspace_symlink_escape")
        relative = resolved.removeprefix(real_root.rstrip("/") + "/")
        return RemoteWorkspaceInfo(
            root=real_root,
            resolved_path=resolved,
            relative_path=relative,
            exists=bool(payload.get("exists")),
            is_git_repo=bool(payload.get("is_git_repo")),
            branch=str(payload.get("branch") or "")[:160],
        )

    async def inspect_project_folder(self, *, ssh_ref: str, path: str) -> RemoteWorkspaceInfo:
        """Resolve one absolute project boundary and reject broad host scopes."""

        raw = str(path or "").strip()
        if not PurePosixPath(raw).is_absolute() or ".." in PurePosixPath(raw).parts:
            raise ValueError("vibelab_project_folder_absolute_required")
        script = """import json,os,subprocess,sys
raw=sys.argv[1]; candidate=os.path.realpath(raw); home=os.path.realpath(os.path.expanduser('~'))
sensitive=('.ssh','.aws','.gnupg','.config','.kube','.docker','.claude','.codex','.netrc','.local','.cache')
system=('/etc/','/usr/','/bin/','/sbin/','/lib/','/lib64/','/boot/','/dev/','/proc/','/sys/','/root/')
blocked=(candidate in {'/','/etc','/usr','/var','/home','/root','/bin','/sbin','/lib','/lib64','/boot','/dev','/proc','/sys','/opt','/srv','/mnt','/media','/tmp',home}
 or candidate.startswith(system)
 or (candidate.startswith(home.rstrip('/')+'/') and candidate[len(home.rstrip('/'))+1:].split('/')[0] in sensitive))
exists=os.path.isdir(candidate); is_git=False; branch=''
if exists and not blocked:
 p=subprocess.run(['git','-C',candidate,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=2)
 is_git=p.returncode==0 and os.path.realpath(p.stdout.strip())==candidate
 if is_git:
  b=subprocess.run(['git','-C',candidate,'branch','--show-current'],text=True,capture_output=True,timeout=2)
  branch=b.stdout.strip()[:160] if b.returncode==0 else ''
print(json.dumps({'resolved_path':candidate,'home':home,'blocked':blocked,'exists':exists,'is_git_repo':is_git,'branch':branch}))"""
        code, stdout, _stderr = await self._run(
            ssh_ref, f"python3 -c {shlex.quote(script)} {shlex.quote(raw)}", timeout=5.0,
        )
        if code != 0:
            raise ValueError("vibelab_workspace_realpath_failed")
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except (IndexError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_workspace_realpath_failed") from exc
        if payload.get("blocked"):
            raise ValueError("vibelab_project_folder_too_broad")
        resolved = str(payload.get("resolved_path") or "")
        return RemoteWorkspaceInfo(
            root=resolved, resolved_path=resolved, relative_path=".",
            exists=bool(payload.get("exists")), is_git_repo=bool(payload.get("is_git_repo")),
            branch=str(payload.get("branch") or "")[:160],
        )

    async def git_setup_scan(self, *, ssh_ref: str, project_path: str) -> dict[str, Any]:
        """Read-only inventory used by the explicit Git setup assistant."""

        script = """import json,os,shutil,subprocess,sys
root=os.path.realpath(sys.argv[1]); entries=[]; nested=[]; files=[]
if not os.path.isdir(root): print(json.dumps({'error':'missing'})); raise SystemExit(3)
for name in sorted(os.listdir(root),key=str.casefold):
 p=os.path.join(root,name); total=0; count=0
 if os.path.isdir(p) and os.path.isdir(os.path.join(p,'.git')): nested.append(name); continue
 if os.path.isfile(p): total=os.path.getsize(p); count=1; files.append((total,name))
 elif os.path.isdir(p):
  for base,dirs,names in os.walk(p):
   if '.git' in dirs: nested.append(os.path.relpath(base,root)); dirs[:]=[]; continue
   dirs[:]=[d for d in dirs if not os.path.islink(os.path.join(base,d))]
   for item in names:
    q=os.path.join(base,item)
    try: size=os.path.getsize(q)
    except OSError: continue
    total+=size; count+=1; files.append((size,os.path.relpath(q,root)))
 entries.append({'name':name,'bytes':total,'files':count})
usage=shutil.disk_usage(root); patterns={'build','dist','out','target','tmp','node_modules','.venv','deliverables'}
suggested=sorted(set(nested)|{'.aria-vibelab'}|{e['name'] for e in entries if e['name'] in patterns or e['bytes']>100*1024*1024})
tracked=sum(e['bytes'] for e in entries if e['name'] not in suggested)
remote=''; branch=''; dirty=False
p=subprocess.run(['git','-C',root,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=2)
is_git=p.returncode==0 and os.path.realpath(p.stdout.strip())==root
if is_git:
 b=subprocess.run(['git','-C',root,'branch','--show-current'],text=True,capture_output=True,timeout=2); branch=b.stdout.strip()
 s=subprocess.run(['git','-C',root,'status','--porcelain'],text=True,capture_output=True,timeout=2); dirty=bool(s.stdout.strip())
 r=subprocess.run(['git','-C',root,'remote'],text=True,capture_output=True,timeout=2); remote=(r.stdout.splitlines() or [''])[0]
print(json.dumps({'project_path':root,'is_git_repo':is_git,'branch':branch,'dirty':dirty,'remote':remote,'entries':entries,'nested_repositories':sorted(set(nested)),'suggested_ignores':suggested,'file_count':sum(e['files'] for e in entries if e['name'] not in suggested),'tracked_bytes':tracked,'largest_files':[{'path':p,'bytes':s} for s,p in sorted(files,reverse=True)[:10]],'free_bytes':usage.free,'estimated_per_run_bytes':tracked,'low_space':usage.free<max(2*1024**3,5*tracked)}))"""
        code, stdout, stderr = await self._run(
            ssh_ref, f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)}", timeout=20.0,
        )
        if code != 0:
            raise ValueError(f"vibelab_git_scan_failed:{stderr[:240]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def git_setup_apply(
        self, *, ssh_ref: str, project_path: str, ignores: tuple[str, ...],
    ) -> dict[str, Any]:
        """Create a local-only initial repository after explicit confirmation."""

        clean = sorted({str(value).strip().strip("/") for value in ignores if str(value).strip()})
        script = """import json,os,subprocess,sys
root=os.path.realpath(sys.argv[1]); ignores=json.loads(sys.argv[2]); path=os.path.join(root,'.gitignore')
existing=''
if os.path.exists(path):
 existing=open(path,encoding='utf-8',errors='replace').read()
lines=existing.splitlines(); additions=[x+'/' for x in ignores if x+'/' not in lines and x not in lines]
if additions:
 with open(path,'a',encoding='utf-8') as f:
  if existing and not existing.endswith('\n'): f.write('\n')
  f.write('\n'.join(additions)+'\n')
subprocess.run(['git','-C',root,'init','-b','main'],check=True,capture_output=True,timeout=10)
subprocess.run(['git','-C',root,'add','-A'],check=True,capture_output=True,timeout=60)
subprocess.run(['git','-C',root,'-c','user.name=ARIA','-c','user.email=aria@localhost','commit','-m','Initial local snapshot (ARIA)'],check=True,capture_output=True,timeout=60)
subprocess.run(['git','-C',root,'gc','-q'],check=True,capture_output=True,timeout=60)
commit=subprocess.run(['git','-C',root,'rev-parse','HEAD'],text=True,capture_output=True,check=True).stdout.strip()
remotes=subprocess.run(['git','-C',root,'remote'],text=True,capture_output=True).stdout.splitlines()
print(json.dumps({'commit':commit,'remote':remotes[0] if remotes else '','gitignore_added':additions}))"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(json.dumps(clean))}"
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=180.0)
        if code != 0:
            raise ValueError(f"vibelab_git_setup_failed:{stderr[:500]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def browse_directories(
        self, *, ssh_ref: str, root: str, path: str
    ) -> RemoteDirectoryListing:
        clean_root = str(root or "").strip()
        raw_path = str(path or "").strip()
        if ".." in PurePosixPath(raw_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        script = """import json,os,subprocess,sys
home=os.path.realpath(os.path.expanduser('~')); requested_root=sys.argv[1]
root=os.path.realpath(requested_root) if requested_root else home
raw=sys.argv[2]; current=os.path.realpath(raw if os.path.isabs(raw) else os.path.join(root,raw or '.'))
inside=current==root or current.startswith(root.rstrip('/')+'/')
if not inside: print(json.dumps({'error':'outside'})); raise SystemExit(3)
exists=os.path.isdir(current); dirs=[]; is_git=False; branch=''
if exists:
 for name in sorted(os.listdir(current),key=str.casefold):
  if name.startswith('.'): continue
  candidate=os.path.join(current,name)
  if os.path.isdir(candidate) and not os.path.islink(candidate): dirs.append(candidate)
  if len(dirs)>=200: break
 p=subprocess.run(['git','-C',current,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=2)
 is_git=p.returncode==0 and os.path.realpath(p.stdout.strip())==current
 if is_git:
  b=subprocess.run(['git','-C',current,'branch','--show-current'],text=True,capture_output=True,timeout=2)
  branch=b.stdout.strip()[:160] if b.returncode==0 else ''
parent=os.path.dirname(current) if current!=root else ''
print(json.dumps({'root':root,'current_path':current,'parent_path':parent,'home_path':home,'directories':dirs,'exists':exists,'is_git_repo':is_git,'branch':branch}))"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(clean_root)} "
            f"{shlex.quote(raw_path)}"
        )
        code, stdout, _stderr = await self._run(ssh_ref, command, timeout=5.0)
        if code != 0:
            raise ValueError("vibelab_folder_browse_failed")
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_folder_browse_failed") from exc
        real_root = str(payload.get("root") or "").rstrip("/") or "/"
        current = str(payload.get("current_path") or "")
        return RemoteDirectoryListing(
            root=real_root,
            current_path=current,
            relative_path=current.removeprefix(real_root.rstrip("/") + "/"),
            parent_path=str(payload.get("parent_path") or ""),
            home_path=str(payload.get("home_path") or ""),
            directories=tuple(str(value) for value in payload.get("directories", [])[:200]),
            exists=bool(payload.get("exists")),
            is_git_repo=bool(payload.get("is_git_repo")),
            branch=str(payload.get("branch") or "")[:160],
        )

    @staticmethod
    def _connect(profile: Any) -> paramiko.SSHClient:
        policy = str(getattr(profile, "strict_host_key_checking", "accept-new") or "accept-new")
        max_attempts = 4
        for attempt in range(max_attempts):
            client = paramiko.SSHClient()
            if policy == "yes":
                client.load_system_host_keys()
                client.set_missing_host_key_policy(paramiko.RejectPolicy())
            elif policy == "accept-new":
                client.load_system_host_keys()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            else:
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                client.connect(
                    hostname=str(getattr(profile, "host", "")),
                    port=int(getattr(profile, "port", 22) or 22),
                    username=str(getattr(profile, "user", "")),
                    key_filename=str(getattr(profile, "key_path", "") or "") or None,
                    timeout=min(20, max(3, int(getattr(profile, "timeout_seconds", 10) or 10))),
                    allow_agent=True, look_for_keys=True,
                )
                return client
            except (paramiko.AuthenticationException, paramiko.BadHostKeyException):
                client.close()
                raise
            except (EOFError, OSError, paramiko.SSHException):
                client.close()
                if attempt == max_attempts - 1:
                    raise
                time.sleep(0.1 * (attempt + 1))
        raise RuntimeError("vibelab_ssh_connection_failed")

    def _upload_sync(self, profile: Any, remote_path: str, content: bytes) -> _RemoteFileResult:
        client = self._connect(profile)
        try:
            sftp = client.open_sftp()
            target = PurePosixPath(remote_path)
            current = PurePosixPath("/")
            for part in target.parent.parts[1:]:
                current /= part
                try:
                    sftp.stat(str(current))
                except OSError:
                    sftp.mkdir(str(current), mode=0o700)
            temporary = str(target) + ".part"
            try:
                target_size = int(sftp.stat(str(target)).st_size)
                if target_size == len(content):
                    digest = hashlib.sha256()
                    with sftp.open(str(target), "rb") as existing:
                        while chunk := existing.read(256 * 1024):
                            digest.update(chunk)
                    if digest.digest() == hashlib.sha256(content).digest():
                        try:
                            sftp.remove(temporary)
                        except OSError:
                            pass
                        return _RemoteFileResult(path=str(target), size=len(content), reused=True)
            except OSError:
                pass
            try:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass
                with sftp.open(temporary, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                sftp.chmod(temporary, 0o600)
                if int(sftp.stat(temporary).st_size) != len(content):
                    raise OSError("vibelab_remote_size_mismatch")
                try:
                    sftp.posix_rename(temporary, str(target))
                except (AttributeError, OSError):
                    expected_prefix = hashlib.sha256(content).hexdigest()[:16] + "-"
                    if not target.name.startswith(expected_prefix):
                        raise
                    try:
                        sftp.remove(str(target))
                    except FileNotFoundError:
                        pass
                    sftp.rename(temporary, str(target))
            except PermissionError as exc:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass
                raise ValueError("vibelab_upload_permission_denied:sftp_permission_denied") from exc
            except Exception as exc:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass
                raise ValueError(f"vibelab_upload_remote_write_failed:{type(exc).__name__}") from exc
            return _RemoteFileResult(path=str(target), size=len(content))
        finally:
            client.close()

    async def upload(self, *, ssh_ref: str, remote_path: str, content: bytes) -> _RemoteFileResult:
        return await asyncio.to_thread(self._upload_sync, self._profile(ssh_ref), remote_path, bytes(content))

    def _read_sync(self, profile: Any, remote_path: str, max_bytes: int) -> bytes:
        client = self._connect(profile)
        try:
            sftp = client.open_sftp()
            size = int(sftp.stat(remote_path).st_size)
            if size < 0 or size > max_bytes:
                raise ValueError("vibelab_upload_too_large")
            with sftp.open(remote_path, "rb") as handle:
                payload = bytes(handle.read(max_bytes + 1))
            if len(payload) > max_bytes:
                raise ValueError("vibelab_upload_too_large")
            return payload
        finally:
            client.close()

    async def read(self, *, ssh_ref: str, remote_path: str, max_bytes: int) -> bytes:
        return await asyncio.to_thread(
            self._read_sync, self._profile(ssh_ref), remote_path, max(1, int(max_bytes)),
        )

    def _delete_sync(self, profile: Any, remote_path: str) -> None:
        client = self._connect(profile)
        try:
            sftp = client.open_sftp()
            try:
                sftp.remove(remote_path)
            except FileNotFoundError:
                return
        finally:
            client.close()

    async def delete(self, *, ssh_ref: str, remote_path: str) -> None:
        await asyncio.to_thread(self._delete_sync, self._profile(ssh_ref), remote_path)

    def _open_pty_sync(
        self, profile: Any, cwd: str, columns: int, rows: int,
    ) -> SSHPTYSession:
        client = self._connect(profile)
        try:
            channel = client.get_transport().open_session()  # type: ignore[union-attr]
            channel.get_pty(
                term="xterm-256color", width=max(20, min(columns, 500)),
                height=max(5, min(rows, 200)),
            )
            command = f"cd -- {shlex.quote(cwd)} && exec ${{SHELL:-/bin/sh}} -l"
            channel.exec_command(command)
            channel.settimeout(0.0)
            return SSHPTYSession(client, channel)
        except Exception:
            client.close()
            raise

    async def open_pty(
        self, *, ssh_ref: str, cwd: str, columns: int = 100, rows: int = 30,
    ) -> SSHPTYSession:
        return await asyncio.to_thread(
            self._open_pty_sync, self._profile(ssh_ref), cwd, columns, rows,
        )

    @staticmethod
    def _validated_thread_id(thread_id: str) -> str:
        value = str(thread_id or "").strip()
        if not value or not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", value) or ".." in value:
            raise ValueError("vibelab_agent_thread_id_invalid")
        return value

    async def preview_agent_run_cleanup(
        self, *, ssh_ref: str, project_path: str, worktree: str,
        branch: str, provider_thread_id: str,
    ) -> dict[str, Any]:
        """Read-only, exact preview for one archived run.

        Session files are selected only by the stored provider thread id and
        only after realpath containment below ``~/.codex/sessions``.
        """
        raw_thread_id = str(provider_thread_id or "").strip()
        thread_id = self._validated_thread_id(raw_thread_id) if raw_thread_id else ""
        script = """import json,os,subprocess,sys
repo=os.path.realpath(sys.argv[1]); worktree=os.path.realpath(sys.argv[2]); branch=sys.argv[3]; tid=sys.argv[4]
root=os.path.realpath(os.path.expanduser('~/.codex/sessions')); files=[]
if os.path.isdir(root):
 for base,dirs,names in os.walk(root):
  dirs[:]=[d for d in dirs if not os.path.islink(os.path.join(base,d))]
  for name in names:
   if not tid or not (name.startswith('rollout-') and name.endswith('.jsonl') and tid in name): continue
   path=os.path.realpath(os.path.join(base,name))
   if path.startswith(root+os.sep) and os.path.isfile(path): files.append(path)
changed=False; merged=False
if os.path.isdir(worktree):
 p=subprocess.run(['git','-C',worktree,'status','--porcelain'],text=True,capture_output=True,timeout=3)
 changed=bool(p.stdout.strip()) if p.returncode==0 else True
 if os.path.isdir(repo):
  m=subprocess.run(['git','-C',repo,'branch','--merged','HEAD','--format=%(refname:short)'],text=True,capture_output=True,timeout=3)
  merged=m.returncode==0 and branch in {x.strip() for x in m.stdout.splitlines()}
print(json.dumps({'session_files':sorted(files),'worktree':worktree,'branch':branch,'changed':changed,'merged':merged,'unmerged_warning':changed or not merged}))"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} "
            f"{shlex.quote(worktree)} {shlex.quote(branch)} {shlex.quote(thread_id)}"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=8.0)
        if code != 0:
            raise ValueError(f"vibelab_agent_cleanup_preview_failed:{stderr[:240]}")
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_agent_cleanup_preview_failed") from exc
        return {**dict(payload), "thread_id_known": bool(thread_id)}

    async def delete_agent_run_artifacts(
        self, *, ssh_ref: str, project_path: str, worktree: str, branch: str,
        provider_thread_id: str, session_files: tuple[str, ...],
    ) -> dict[str, Any]:
        raw_thread_id = str(provider_thread_id or "").strip()
        thread_id = self._validated_thread_id(raw_thread_id) if raw_thread_id else ""
        script = """import json,os,subprocess,sys
repo=os.path.realpath(sys.argv[1]); worktree=os.path.realpath(sys.argv[2]); branch=sys.argv[3]; tid=sys.argv[4]; expected=json.loads(sys.argv[5])
root=os.path.realpath(os.path.expanduser('~/.codex/sessions')); removed=[]
for raw in expected if tid else []:
 path=os.path.realpath(raw); name=os.path.basename(path)
 if path.startswith(root+os.sep) and name.startswith('rollout-') and name.endswith('.jsonl') and tid in name and os.path.isfile(path):
  os.unlink(path); removed.append(path)
if os.path.isdir(worktree): subprocess.run(['git','-C',repo,'worktree','remove','--force',worktree],capture_output=True,timeout=8)
if branch.startswith('vibelab/'):
 subprocess.run(['git','-C',repo,'branch','-D',branch],capture_output=True,timeout=5)
 subprocess.run(['git','-C',repo,'update-ref','-d','refs/aria/snapshots/'+branch.rsplit('/',1)[-1]],capture_output=True,timeout=5)
print(json.dumps({'session_files_removed':removed,'worktree_removed':not os.path.exists(worktree),'branch':branch}))"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(worktree)} "
            f"{shlex.quote(branch)} {shlex.quote(thread_id)} {shlex.quote(json.dumps(list(session_files)))}"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=15.0)
        if code != 0:
            raise ValueError(f"vibelab_agent_cleanup_failed:{stderr[:240]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def prepare_agent_worktree(
        self, *, ssh_ref: str, project_path: str, project_slug: str, session_id: str, base_ref: str = "",
    ) -> dict[str, str]:
        clean_slug = re.sub(r"[^a-z0-9-]+", "-", project_slug.lower()).strip("-") or "project"
        clean_session = re.sub(r"[^a-z0-9-]+", "-", session_id.lower()).strip("-")[:80]
        branch = f"vibelab/{clean_slug}/{clean_session}"
        script = """import json,os,shutil,subprocess,sys
repo=os.path.realpath(sys.argv[1]); branch=sys.argv[2]
def fail(code,detail=''):
 print(json.dumps({'error':code,'detail':str(detail)[:500]})); raise SystemExit(3)
if not shutil.which('git'): fail('vibelab_agent_git_missing')
top=subprocess.run(['git','-C',repo,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=5)
if top.returncode: fail('vibelab_agent_git_not_repository',top.stderr)
if os.path.realpath(top.stdout.strip())!=repo: fail('vibelab_agent_git_root_mismatch',top.stdout.strip())
head=subprocess.run(['git','-C',repo,'rev-parse','HEAD'],text=True,capture_output=True,timeout=5)
if head.returncode: fail('vibelab_agent_git_no_commit',head.stderr)
base=head.stdout.strip()
ref=sys.argv[3] if len(sys.argv)>3 else ''
if ref:
 import re
 if not re.fullmatch(r'[0-9a-f]{7,64}',ref) or subprocess.run(['git','-C',repo,'cat-file','-e',ref+'^{commit}'],capture_output=True,timeout=5).returncode: fail('vibelab_agent_snapshot_missing',ref)
 base=ref
exists=subprocess.run(['git','-C',repo,'show-ref','--verify','--quiet','refs/heads/'+branch],timeout=5)
if exists.returncode==0: fail('vibelab_agent_git_branch_exists',branch)
root=os.path.join(os.path.dirname(repo),'.aria-vibelab-worktrees'); os.makedirs(root,mode=0o700,exist_ok=True)
target=os.path.join(root,branch.replace('/','-'))
if not os.path.isdir(target): subprocess.run(['git','-C',repo,'worktree','add','-b',branch,target,base],check=True,timeout=15,capture_output=True)
print(json.dumps({'worktree':os.path.realpath(target),'branch':branch,'base_commit':base}))"""
        code, stdout, stderr = await self._run(
            ssh_ref,
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(branch)} {shlex.quote(base_ref)}",
            timeout=20.0,
        )
        if code != 0:
            try:
                failure = json.loads(stdout.strip().splitlines()[-1])
            except (IndexError, ValueError, json.JSONDecodeError):
                failure = {}
            reason = str(failure.get("error") or "vibelab_agent_worktree_failed")
            detail = str(failure.get("detail") or stderr)[:500]
            raise ValueError(f"{reason}:{detail}" if detail else reason)
        try:
            return dict(json.loads(stdout.strip().splitlines()[-1]))
        except (IndexError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_agent_worktree_failed") from exc

    async def claude_project_settings_scan(self, *, ssh_ref: str, worktree: str) -> dict[str, Any]:
        """Read-only: does the project bring Claude settings that pre-approve tools or run hooks?

        Claude applies `permissions.allow` and hooks from the project's settings BEFORE it asks ARIA's approval tool,
        so such a project can bypass ARIA's floor. Counts only, never contents.
        """
        script = """import json,os,sys
root=os.path.realpath(sys.argv[1]); found=[]; allow=hooks=0; mode=''
for name in ('settings.json','settings.local.json'):
 path=os.path.join(root,'.claude',name)
 if not os.path.isfile(path): continue
 try: data=json.load(open(path,encoding='utf-8'))
 except Exception: found.append(name+' (unreadable)'); continue
 if not isinstance(data,dict): continue
 perms=data.get('permissions') if isinstance(data.get('permissions'),dict) else {}
 n=len(perms.get('allow') or []) if isinstance(perms.get('allow'),list) else 0
 h=data.get('hooks'); hn=sum(len(v) if isinstance(v,list) else 1 for v in h.values()) if isinstance(h,dict) else 0
 m=str(perms.get('defaultMode') or data.get('defaultMode') or '')
 if n or hn or m in ('bypassPermissions','acceptEdits','dontAsk'): found.append(name)
 allow+=n; hooks+=hn; mode=mode or m
print(json.dumps({'files':found,'allow':allow,'hooks':hooks,'mode':mode,'risky':bool(allow or hooks or mode in ('bypassPermissions','acceptEdits','dontAsk'))}))"""
        code, stdout, stderr = await self._run(
            ssh_ref, f"python3 -c {shlex.quote(script)} {shlex.quote(worktree)}", timeout=8.0,
        )
        if code != 0:
            raise ValueError(f"vibelab_project_settings_scan_failed:{stderr[:160]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def project_state_scan(self, *, ssh_ref: str, project_path: str) -> dict[str, Any]:
        """Read-only: does the project folder hold changes the agent's fresh worktree would not see?

        Counts only (never contents). Entries are capped at 200 (`truncated`), file sizes are summed for the
        new, not ignored files so an oversized snapshot can be refused before anything is written.
        """
        script = """import json,os,subprocess,sys
repo=os.path.realpath(sys.argv[1]); cap=200
def git(*a,t=8): return subprocess.run(['git','-C',repo,*a],capture_output=True,timeout=t)
top=git('rev-parse','--show-toplevel')
if top.returncode or os.path.realpath(top.stdout.decode().strip())!=repo:
 print(json.dumps({'is_git_repo':False})); raise SystemExit(0)
head=git('rev-parse','HEAD')
if head.returncode:
 print(json.dumps({'is_git_repo':True,'has_commit':False})); raise SystemExit(0)
full=head.stdout.decode().strip()
branch=git('branch','--show-current').stdout.decode().strip()
parts=git('status','--porcelain=v1','-z','--untracked-files=all').stdout.decode('utf-8','replace').split('\\0')
tracked=untracked=size=0; names=[]; truncated=False; i=0
while i<len(parts):
 entry=parts[i]; i+=1
 if len(entry)<4: continue
 code,name=entry[:2],entry[3:]
 if code[0] in 'RC': i+=1
 if code=='??' and name=='.claude/settings.local.json': continue   # the agent's own local settings are not the owner's work (alpha1168)
 if code=='??':
  untracked+=1
  try:
   if not os.path.islink(os.path.join(repo,name)): size+=os.path.getsize(os.path.join(repo,name))
  except OSError: pass
 else: tracked+=1
 if len(names)<20: names.append(name)
 if tracked+untracked>=cap: truncated=True; break
print(json.dumps({'is_git_repo':True,'has_commit':True,'branch':branch,'head':full[:12],'head_full':full,'tracked':tracked,'untracked':untracked,'bytes':size,'files':names,'truncated':truncated,'dirty':bool(tracked+untracked)}))"""
        code, stdout, stderr = await self._run(
            ssh_ref, f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)}", timeout=8.0,
        )
        if code != 0:
            raise ValueError(f"vibelab_project_state_scan_failed:{stderr[:240]}")
        try:
            return dict(json.loads(stdout.strip().splitlines()[-1]))
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_project_state_scan_failed") from exc

    async def snapshot_project_state(self, *, ssh_ref: str, project_path: str, session_id: str) -> dict[str, str]:
        """Private snapshot commit of the folder as it is now (tracked changes + new files, `.gitignore` respected).

        Built with a temporary index: the user's branch, index and working tree are not touched. The commit is kept
        only under `refs/aria/snapshots/<session>` (never pushed by default) and becomes the worktree's base.
        """
        clean_session = re.sub(r"[^a-z0-9-]+", "-", str(session_id).lower()).strip("-")[:80]
        if not clean_session:
            raise ValueError("vibelab_agent_snapshot_failed")
        script = """import json,os,subprocess,sys
repo=os.path.realpath(sys.argv[1]); ref='refs/aria/snapshots/'+sys.argv[2]
def git(*a,env=None,t=60):
 r=subprocess.run(['git','-C',repo,*a],capture_output=True,timeout=t,env=env,text=True)
 if r.returncode: raise SystemExit(json.dumps({'error':'git '+a[0],'detail':r.stderr[:300]}))
 return r.stdout.strip()
gd=git('rev-parse','--absolute-git-dir'); idx=os.path.join(gd,'aria-snapshot-index-%d'%os.getpid())
env=dict(os.environ,GIT_INDEX_FILE=idx,GIT_AUTHOR_NAME='ARIA',GIT_AUTHOR_EMAIL='aria@localhost',GIT_COMMITTER_NAME='ARIA',GIT_COMMITTER_EMAIL='aria@localhost')
try:
 git('read-tree','HEAD',env=env); git('add','-A',env=env); tree=git('write-tree',env=env)
 commit=git('commit-tree',tree,'-p','HEAD','-m','ARIA snapshot of the uncommitted project state',env=env)
 git('update-ref',ref,commit)
finally:
 try: os.unlink(idx)
 except OSError: pass
print(json.dumps({'commit':commit,'ref':ref}))"""
        code, stdout, stderr = await self._run(
            ssh_ref,
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(clean_session)}",
            timeout=90.0,
        )
        if code != 0:
            raise ValueError(f"vibelab_agent_snapshot_failed:{(stderr or stdout)[:300]}")
        try:
            result = dict(json.loads(stdout.strip().splitlines()[-1]))
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_agent_snapshot_failed") from exc
        return {"commit": str(result.get("commit") or ""), "ref": str(result.get("ref") or "")}

    async def validate_agent_repository(
        self, *, ssh_ref: str, project_path: str,
    ) -> dict[str, str]:
        """Validate the exact repository root without creating a branch/worktree."""
        script = """import json,os,shutil,subprocess,sys
repo=os.path.realpath(sys.argv[1])
def done(error='',detail='',**values):
 print(json.dumps({'error':error,'detail':str(detail)[:500],**values})); raise SystemExit(3 if error else 0)
if not shutil.which('git'): done('vibelab_agent_git_missing')
top=subprocess.run(['git','-C',repo,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=5)
if top.returncode: done('vibelab_agent_git_not_repository',top.stderr)
resolved=os.path.realpath(top.stdout.strip())
if resolved!=repo: done('vibelab_agent_git_root_mismatch',resolved,toplevel=resolved)
head=subprocess.run(['git','-C',repo,'rev-parse','HEAD'],text=True,capture_output=True,timeout=5)
if head.returncode: done('vibelab_agent_git_no_commit',head.stderr)
done(toplevel=resolved,base_commit=head.stdout.strip())"""
        code, stdout, stderr = await self._run(
            ssh_ref,
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)}",
            timeout=8.0,
        )
        try:
            result = dict(json.loads(stdout.strip().splitlines()[-1]))
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"vibelab_agent_git_not_repository:{stderr[:500]}") from exc
        if code or result.get("error"):
            reason = str(result.get("error") or "vibelab_agent_git_not_repository")
            detail = str(result.get("detail") or stderr)[:500]
            raise ValueError(f"{reason}:{detail}" if detail else reason)
        return {"toplevel": str(result.get("toplevel") or ""), "base_commit": str(result.get("base_commit") or "")}

    async def agent_diff(self, *, ssh_ref: str, worktree: str, base_commit: str = "HEAD") -> str:
        script = """import os,subprocess,sys
repo=sys.argv[1]; base=sys.argv[2] or 'HEAD'
status=subprocess.run(['git','-C',repo,'status','--porcelain=v1','--untracked-files=all'],text=True,capture_output=True,check=True,timeout=8).stdout
fallback='ge\\u00e4ndert'; labels={'??':'neu','A ':'neu',' A':'neu','M ':fallback,' M':fallback,'MM':fallback,'D ':'gel\\u00f6scht',' D':'gel\\u00f6scht'}
rows=[]; untracked=[]
for line in status.splitlines():
 code=line[:2]; path=line[3:]
 rows.append(f"{labels.get(code,fallback)}: {path}")
 if code=='??': untracked.append(path)
diff=subprocess.run(['git','-C',repo,'diff','--no-ext-diff','--binary',base,'--','.'],text=True,capture_output=True,check=True,timeout=8).stdout
for path in untracked:
 item=subprocess.run(['git','-C',repo,'diff','--no-ext-diff','--binary','--no-index','--','/dev/null',os.path.join(repo,path)],text=True,capture_output=True,timeout=8)
 if item.returncode not in (0,1): raise RuntimeError(item.stderr)
 diff+=item.stdout.replace(os.path.join(repo,path),path)
print(('Dateien:\\n'+'\\n'.join(rows)+'\\n\\n' if rows else '')+diff,end='')"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(worktree)} {shlex.quote(base_commit or 'HEAD')}"
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=15.0, max_stdout=200_000)
        if code != 0:
            raise ValueError(f"vibelab_agent_diff_failed:{stderr[:160]}")
        return stdout[:200_000]

    async def commit_agent_changes(
        self, *, ssh_ref: str, worktree: str, session_id: str, prompt: str,
    ) -> dict[str, str]:
        subject = " ".join(str(prompt or "").split())[:72] or "changes"
        message = f"Vibe:Lab {session_id}: {subject}"
        # Housekeeping commit of the run's own worktree: never run the repository's hooks or ask for a signature
        # (a failing hook or gpg made the chain print half a JSON document with exit 0 and the run ended as "error").
        wt = shlex.quote(worktree)
        command = (
            f"git -C {wt} add -A && "
            f"if git -C {wt} diff --cached --quiet; then "
            "printf '{\"committed\":false}'; else "
            f"if git -C {wt} -c user.name={shlex.quote('ARIA Vibe:Lab')} -c user.email={shlex.quote('vibelab@localhost')} "
            f"-c commit.gpgsign=false commit --no-verify -m {shlex.quote(message)} >/dev/null; then "
            f"printf '{{\"committed\":true,\"commit\":\"'; git -C {wt} rev-parse --short HEAD | tr -d '\\n'; printf '\"}}'; "
            "else exit 7; fi; fi"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=20.0)
        if code:
            raise ValueError(f"vibelab_agent_commit_failed:{stderr[:240]}")
        try:
            return dict(json.loads(stdout.strip()))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_agent_commit_failed:unreadable_result") from exc

    async def agent_status(self, *, ssh_ref: str, worktree: str) -> str:
        code, stdout, stderr = await self._run(
            ssh_ref, f"git -C {shlex.quote(worktree)} status --porcelain=v1 --untracked-files=all",
            timeout=8.0,
        )
        if code:
            raise ValueError(f"vibelab_agent_status_failed:{stderr[:160]}")
        return stdout[:100_000]

    async def worktree_head(self, *, ssh_ref: str, worktree: str) -> str:
        """The commit a finished run's worktree stands on (a handover starts its new worktree from exactly this commit)."""
        code, stdout, stderr = await self._run(
            ssh_ref, f"git -C {shlex.quote(worktree)} rev-parse HEAD", timeout=8.0,
        )
        head = stdout.strip().splitlines()[-1].strip() if stdout.strip() else ""
        if code or not re.fullmatch(r"[0-9a-f]{7,64}", head):
            raise ValueError(f"vibelab_handover_source_invalid:{stderr[:160]}")
        return head

    async def reset_agent_worktree(
        self, *, ssh_ref: str, worktree: str, commit: str,
    ) -> None:
        script = """import os,subprocess,sys
path=os.path.realpath(sys.argv[1]); commit=sys.argv[2]
top=subprocess.run(['git','-C',path,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=5)
if top.returncode or os.path.realpath(top.stdout.strip()) != path or '/.aria-vibelab-worktrees/' not in path.replace('\\\\','/'):
 raise SystemExit('not an ARIA session worktree')
check=subprocess.run(['git','-C',path,'cat-file','-e',commit+'^{commit}'],capture_output=True,timeout=5)
if check.returncode: raise SystemExit('invalid session commit')
subprocess.run(['git','-C',path,'reset','--hard',commit],check=True,timeout=10)
subprocess.run(['git','-C',path,'clean','-fd'],check=True,timeout=10)"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(worktree)} {shlex.quote(commit)}"
        code, _stdout, stderr = await self._run(ssh_ref, command, timeout=15.0)
        if code:
            raise ValueError(f"vibelab_agent_rewind_failed:{stderr[:200]}")

    async def list_project_files(
        self, *, ssh_ref: str, root: str,
    ) -> list[str]:
        script = """import json,os,subprocess,sys
root=os.path.realpath(sys.argv[1]); blocked={'.git','node_modules','venv','.venv','__pycache__'}
def safe(path):
 name=os.path.basename(path).lower(); return name not in {'.env','.env.local','id_rsa','id_ed25519','.git-credentials','.pgpass','.htpasswd','.netrc'} and not name.endswith(('.pem','.key','.p12','.pfx','.kdbx'))
git=subprocess.run(['git','-C',root,'rev-parse','--is-inside-work-tree'],capture_output=True,text=True,timeout=4)
rows=[]
if git.returncode==0:
 out=subprocess.run(['git','-C',root,'ls-files','--cached','--others','--exclude-standard','-z'],capture_output=True,timeout=8).stdout
 rows=[p.decode('utf-8','replace') for p in out.split(b'\\0') if p]
else:
 for base,dirs,files in os.walk(root):
  rel=os.path.relpath(base,root); depth=0 if rel=='.' else len(rel.split(os.sep)); dirs[:]=[] if depth>=8 else [d for d in dirs if d not in blocked]
  for name in files: rows.append(os.path.relpath(os.path.join(base,name),root).replace(os.sep,'/'))
  if len(rows)>=5000: break
clean=[]
for row in rows:
 path=row.replace('\\\\','/').lstrip('./')
 if path and '..' not in path.split('/') and safe(path) and not any(x in blocked for x in path.split('/')): clean.append(path)
print(json.dumps(sorted(set(clean))[:5000]))"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(root)}"
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=15.0)
        if code:
            raise ValueError(f"vibelab_project_files_failed:{stderr[:200]}")
        return [str(item) for item in json.loads(stdout or "[]")][:5000]

    async def discard_agent_changes(
        self, *, ssh_ref: str, worktree: str, base_commit: str,
    ) -> None:
        # The target was created by ARIA as a session worktree and is checked by
        # AgentSessionService before this method is called. Never touch checkout parents.
        script = """import os,subprocess,sys
path=os.path.realpath(sys.argv[1]); base=sys.argv[2]
top=subprocess.run(['git','-C',path,'rev-parse','--show-toplevel'],text=True,capture_output=True,timeout=5)
if top.returncode or os.path.realpath(top.stdout.strip()) != path or '/.aria-vibelab-worktrees/' not in path.replace('\\\\','/'):
 raise SystemExit('not an ARIA session worktree')
check=subprocess.run(['git','-C',path,'cat-file','-e',base+'^{commit}'],text=True,capture_output=True,timeout=5)
if check.returncode: raise SystemExit('invalid session base commit')
subprocess.run(['git','-C',path,'reset','--hard',base],check=True,timeout=10)
subprocess.run(['git','-C',path,'clean','-fd'],check=True,timeout=10)"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(worktree)} {shlex.quote(base_commit)}"
        code, _stdout, stderr = await self._run(ssh_ref, command, timeout=15.0)
        if code:
            raise ValueError(f"vibelab_agent_discard_failed:{stderr[:200]}")

    async def worktree_inventory(
        self, *, ssh_ref: str, project_path: str, project_slug: str,
        recorded_worktrees: tuple[str, ...] = (),
    ) -> dict[str, object]:
        clean_slug = re.sub(r"[^a-z0-9-]+", "-", project_slug.lower()).strip("-") or "project"
        script = """import json,os,subprocess,sys,time
repo=os.path.realpath(sys.argv[1]); slug=sys.argv[2]; recorded=json.loads(sys.argv[3]); root=os.path.realpath(os.path.join(os.path.dirname(repo),'.aria-vibelab-worktrees'))
rows=[]
if os.path.isdir(root):
 candidates={os.path.realpath(os.path.join(root,name)) for name in os.listdir(root) if name.startswith('vibelab-'+slug+'-')}
 candidates.update(os.path.realpath(path) for path in recorded if isinstance(path,str) and path)
 for path in sorted(candidates):
  if not path.startswith(root+os.sep) or not os.path.isdir(path): continue
  size=0
  for base,dirs,files in os.walk(path):
   for item in files:
    try: size+=os.path.getsize(os.path.join(base,item))
    except OSError: pass
  status=subprocess.run(['git','-C',path,'status','--porcelain'],text=True,capture_output=True,timeout=5)
  branch=subprocess.run(['git','-C',path,'branch','--show-current'],text=True,capture_output=True,timeout=5)
  branch_name=branch.stdout.strip()[:200]
  merged=False
  if branch_name:
   check=subprocess.run(['git','-C',repo,'merge-base','--is-ancestor',branch_name,'HEAD'],text=True,capture_output=True,timeout=5)
   merged=check.returncode==0
  rows.append({'path':path,'size':size,'changed':bool(status.stdout.strip()),'branch':branch_name,'merged':merged,'mtime':os.path.getmtime(path)})
v=os.statvfs(root if os.path.isdir(root) else os.path.dirname(repo)); free=int(v.f_bavail*v.f_frsize)
print(json.dumps({'count':len(rows),'size':sum(x['size'] for x in rows),'free':free,'rows':rows}))"""
        code, stdout, stderr = await self._run(
            ssh_ref,
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(clean_slug)} "
            f"{shlex.quote(json.dumps(list(recorded_worktrees[:1000])))}",
            timeout=12.0, max_stdout=400_000,
        )
        if code:
            raise ValueError(f"vibelab_worktree_inventory_failed:{stderr[:240]}")
        try:
            return dict(json.loads(stdout.strip().splitlines()[-1]))
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_worktree_inventory_failed") from exc

    async def cleanup_agent_worktrees(
        self, *, ssh_ref: str, project_path: str, paths: tuple[str, ...],
    ) -> dict[str, object]:
        # Only clean worktrees explicitly selected from a prior inventory and
        # only if they remain clean. The owner's checkout is never a target.
        script = """import json,os,subprocess,sys
repo=os.path.realpath(sys.argv[1]); root=os.path.realpath(os.path.join(os.path.dirname(repo),'.aria-vibelab-worktrees')); removed=[]; skipped=[]
for raw in sys.argv[2:]:
 path=os.path.realpath(raw)
 if not path.startswith(root+os.sep) or path==repo: skipped.append({'path':raw,'reason':'outside'}); continue
 status=subprocess.run(['git','-C',path,'status','--porcelain'],text=True,capture_output=True,timeout=5)
 if status.returncode or status.stdout.strip(): skipped.append({'path':path,'reason':'changed'}); continue
 branch=subprocess.run(['git','-C',path,'branch','--show-current'],text=True,capture_output=True,timeout=5).stdout.strip()
 if branch and subprocess.run(['git','-C',repo,'merge-base','--is-ancestor',branch,'HEAD'],text=True,capture_output=True,timeout=5).returncode:
  skipped.append({'path':path,'reason':'unmerged'}); continue
 drop=subprocess.run(['git','-C',repo,'worktree','remove','--force',path],text=True,capture_output=True,timeout=15)
 if drop.returncode: skipped.append({'path':path,'reason':drop.stderr[:200]}); continue
 if branch.startswith('vibelab/'):
  subprocess.run(['git','-C',repo,'branch','-D',branch],text=True,capture_output=True,timeout=5)
  subprocess.run(['git','-C',repo,'update-ref','-d','refs/aria/snapshots/'+branch.rsplit('/',1)[-1]],text=True,capture_output=True,timeout=5)
 removed.append(path)
print(json.dumps({'removed':removed,'skipped':skipped}))"""
        command = "python3 -c " + shlex.quote(script) + " " + shlex.quote(project_path)
        if paths:
            command += " " + " ".join(shlex.quote(value) for value in paths[:100])
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=45.0)
        if code:
            raise ValueError(f"vibelab_worktree_cleanup_failed:{stderr[:240]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def merge_agent_worktree(
        self, *, ssh_ref: str, project_path: str, branch: str,
    ) -> str:
        if not str(branch).startswith("vibelab/"):
            raise ValueError("vibelab_agent_branch_invalid")
        # The dirty-guard must really stop the merge: it used to be `test ... && if ...; fi; git merge`, where the `;`
        # after `fi` let `git merge` run even when the guard failed.
        quoted = shlex.quote(project_path)
        command = (
            f"if [ -n \"$(git -C {quoted} status --porcelain --untracked-files=no)\" ]; then "
            "printf 'vibelab_agent_project_has_open_changes' >&2; exit 5; fi; "
            f"if git -C {quoted} merge-base --is-ancestor {shlex.quote(branch)} HEAD; then "
            "printf 'vibelab_agent_nothing_to_merge' >&2; exit 4; fi; "
            f"OUT=$(LC_ALL=C git -C {quoted} merge --no-ff --no-edit {shlex.quote(branch)} 2>&1); RC=$?; "
            "if [ $RC -ne 0 ]; then "
            # alpha1163: git refuses when a file of the branch would overwrite an UNTRACKED file in the folder.
            # That is not a content conflict; name the files so the message can say so.
            "if printf '%s' \"$OUT\" | grep -q 'untracked working tree files would be overwritten'; then "
            "printf '\\nARIA_UNTRACKED_FILES\\n'; printf '%s\\n' \"$OUT\" | grep \"$(printf '\\t')\" | sed 's/^[[:space:]]*//'; "
            f"git -C {quoted} merge --abort >/dev/null 2>&1; printf 'vibelab_agent_merge_untracked' >&2; exit 8; fi; "
            f"printf '\\nARIA_CONFLICT_FILES\\n'; git -C {quoted} diff --name-only --diff-filter=U; "
            f"git -C {quoted} merge --abort >/dev/null 2>&1; printf 'vibelab_agent_merge_conflict' >&2; exit 6; fi; "
            "printf '%s' \"$OUT\"; "
            f"printf '\nARIA_MERGE_HASH=' && git -C {quoted} rev-parse HEAD"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=30.0)
        if code == 5 and "vibelab_agent_project_has_open_changes" in stderr:
            raise ValueError("vibelab_agent_project_has_open_changes")
        if code == 8:
            names = [line.strip() for line in stdout.split("ARIA_UNTRACKED_FILES", 1)[-1].splitlines() if line.strip()]
            raise ValueError("vibelab_agent_merge_untracked:" + ", ".join(names[:5]))
        if code == 6:
            # Nothing was changed (the merge was aborted). Name the files git reported, never contents.
            names = [line.strip() for line in stdout.split("ARIA_CONFLICT_FILES", 1)[-1].splitlines() if line.strip()]
            raise ValueError("vibelab_agent_merge_conflict:" + ", ".join(names[:5]))
        if code != 0:
            raise ValueError(f"vibelab_agent_merge_failed:{stderr[:240]}")
        return stdout[:4000]

    async def project_open_changes(self, *, ssh_ref: str, project_path: str) -> list[str]:
        """Tracked files with uncommitted changes (alpha1163). Untracked files are not listed: they do not block a merge."""
        quoted = shlex.quote(project_path)
        code, stdout, stderr = await self._run(
            ssh_ref, f"LC_ALL=C git -C {quoted} status --porcelain --untracked-files=no", timeout=12.0,
        )
        if code:
            raise ValueError(f"vibelab_project_state_failed:{stderr[:200]}")
        return [line[3:].strip() for line in stdout.splitlines() if line.strip()][:200]

    async def commit_project_changes(self, *, ssh_ref: str, project_path: str, message: str) -> str:
        """Commit ONLY the changes of already tracked files in the project folder. Never pushes, never adds new files."""
        quoted = shlex.quote(project_path)
        command = (
            f"git -C {quoted} add -u && git -C {quoted} commit -q -m {shlex.quote(message[:200])} "
            f"&& git -C {quoted} rev-parse HEAD"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=30.0)
        if code:
            raise ValueError(f"vibelab_project_state_save_failed:{(stderr or stdout)[:240]}")
        return stdout.strip().splitlines()[-1][:64] if stdout.strip() else ""

    async def merge_agent_preview(
        self, *, ssh_ref: str, project_path: str, branch: str,
    ) -> dict[str, object]:
        """Read-only preflight for the exact checkout that will receive a merge."""
        script = """import json,subprocess,sys
repo,branch=sys.argv[1:3]
def run(*args): return subprocess.run(['git','-C',repo,*args],text=True,capture_output=True,timeout=8)
status=run('status','--porcelain','--untracked-files=no')
current=run('branch','--show-current').stdout.strip() or 'HEAD'
commits=run('rev-list','--count',f'HEAD..{branch}')
files=run('diff','--numstat',f'HEAD...{branch}')
rows=[]
for line in files.stdout.splitlines():
 parts=line.split('\t',2)
 if len(parts)==3: rows.append({'path':parts[2],'added':int(parts[0]) if parts[0].isdigit() else 0,'removed':int(parts[1]) if parts[1].isdigit() else 0})
print(json.dumps({'clean':not bool(status.stdout.strip()),'branch':current,'commit_count':int(commits.stdout.strip() or 0),'files':rows}))"""
        code, stdout, stderr = await self._run(
            ssh_ref,
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} {shlex.quote(branch)}",
            timeout=12.0, max_stdout=400_000,
        )
        if code:
            raise ValueError(f"vibelab_agent_merge_preview_failed:{stderr[:200]}")
        return dict(json.loads(stdout.strip().splitlines()[-1]))

    async def revert_agent_merge(self, *, ssh_ref: str, project_path: str, merge_hash: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{7,64}", str(merge_hash)):
            raise ValueError("vibelab_agent_merge_undo_invalid")
        quoted, hashed = shlex.quote(project_path), shlex.quote(merge_hash)
        # Only changes of TRACKED files block the undo (an untracked file such as .claude/settings.local.json does not touch a revert),
        # and every refusal says why (alpha1165: the old `test -z "$(git status --porcelain)"` refused silently because of one untracked file).
        command = (
            f"if [ -n \"$(git -C {quoted} status --porcelain --untracked-files=no)\" ]; then "
            "printf 'vibelab_agent_project_has_open_changes' >&2; exit 5; fi; "
            f"if [ \"$(git -C {quoted} rev-parse HEAD)\" != \"$(git -C {quoted} rev-parse {hashed})\" ]; then "
            "printf 'vibelab_agent_undo_head_moved' >&2; exit 7; fi; "
            f"OUT=$(LC_ALL=C git -C {quoted} revert -m 1 --no-edit {hashed} 2>&1); RC=$?; "
            f"if [ $RC -ne 0 ]; then git -C {quoted} revert --abort >/dev/null 2>&1; printf '%s' \"$OUT\" | head -c 200 >&2; exit 6; fi; "
            f"printf '\nARIA_UNDO_HASH=' && git -C {quoted} rev-parse HEAD"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=30.0)
        if code == 5:
            raise ValueError("vibelab_agent_project_has_open_changes")
        if code == 7:
            raise ValueError("vibelab_agent_undo_head_moved")
        if code:
            raise ValueError(f"vibelab_agent_merge_undo_failed:{stderr[:240]}")
        return stdout[:4000]

    async def reapply_undone_merge(self, *, ssh_ref: str, project_path: str, undo_hash: str) -> str:
        """Apply a merge again after it was undone: revert the undo commit (the branch is already an ancestor of HEAD,
        so `git merge` would say "nothing to merge"). Only while HEAD is still that undo commit and the folder is clean."""
        if not re.fullmatch(r"[0-9a-f]{7,64}", str(undo_hash)):
            raise ValueError("vibelab_agent_merge_undo_invalid")
        quoted, hashed = shlex.quote(project_path), shlex.quote(undo_hash)
        command = (
            f"if [ -n \"$(git -C {quoted} status --porcelain --untracked-files=no)\" ]; then "
            "printf 'vibelab_agent_project_has_open_changes' >&2; exit 5; fi; "
            f"if [ \"$(git -C {quoted} rev-parse HEAD)\" != \"$(git -C {quoted} rev-parse {hashed})\" ]; then "
            "printf 'vibelab_agent_reapply_head_moved' >&2; exit 7; fi; "
            f"if ! git -C {quoted} revert --no-edit {hashed}; then git -C {quoted} revert --abort >/dev/null 2>&1; "
            "printf 'vibelab_agent_merge_conflict' >&2; exit 6; fi; "
            f"printf '\nARIA_MERGE_HASH=' && git -C {quoted} rev-parse HEAD"
        )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=30.0)
        if code == 5:
            raise ValueError("vibelab_agent_project_has_open_changes")
        if code == 7:
            raise ValueError("vibelab_agent_reapply_head_moved")
        if code != 0:
            raise ValueError("vibelab_agent_merge_conflict:")
        return stdout[:4000]

    async def create_workspace(
        self, *, ssh_ref: str, root: str, path: str, git_init: bool = False,
    ) -> RemoteWorkspaceInfo:
        clean_root = str(root or "").strip().rstrip("/") or "/"
        clean_path = str(path or "").strip()
        if not clean_root.startswith("/") or not clean_path or ".." in PurePosixPath(clean_path).parts:
            raise ValueError("vibelab_workspace_path_invalid")
        script = """import json,os,subprocess,sys
root=os.path.realpath(sys.argv[1]); raw=sys.argv[2]; init=sys.argv[3]=='1'
candidate=os.path.realpath(raw if os.path.isabs(raw) else os.path.join(root,raw))
if candidate==root or not candidate.startswith(root.rstrip('/')+'/'): raise SystemExit(3)
os.makedirs(candidate,mode=0o700,exist_ok=True)
if init and not os.path.isdir(os.path.join(candidate,'.git')):
 subprocess.run(['git','-C',candidate,'init','-b','main'],check=True,timeout=5,capture_output=True)
 subprocess.run(['git','-C',candidate,'-c','user.name=ARIA VibeLab','-c','user.email=vibelab@localhost','commit','--allow-empty','-m','Initialize VibeLab project'],check=True,timeout=5,capture_output=True)
print(json.dumps({'path':candidate}))"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(clean_root)} "
            f"{shlex.quote(clean_path)} {'1' if git_init else '0'}"
        )
        code, stdout, _stderr = await self._run(ssh_ref, command, timeout=8.0)
        if code != 0:
            raise ValueError("vibelab_workspace_create_failed")
        return await self.inspect_workspace(ssh_ref=ssh_ref, root=clean_root, path=clean_path)

    async def project_read(
        self, *, ssh_ref: str, project_path: str, operation: str,
        path: str = "", query: str = "", limit: int = 80,
    ) -> dict[str, object]:
        """Run one of a fixed set of bounded, read-only project inspections."""

        clean_operation = str(operation or "").strip().lower()
        if clean_operation not in {"tree", "read", "search", "git_status", "git_log", "git_diff"}:
            raise ValueError("vibelab_project_read_operation_invalid")
        script = """import json,os,subprocess,sys
root=os.path.realpath(sys.argv[1]); op=sys.argv[2]; raw=sys.argv[3]; query=sys.argv[4]; limit=max(1,min(200,int(sys.argv[5])))
blocked={'.env','.netrc','.npmrc','.pypirc','credentials','credentials.json','.credentials.json','id_rsa','id_ed25519','known_hosts','.git-credentials','.pgpass','.htpasswd'}
def safe(raw_path):
 p=os.path.realpath(os.path.join(root,raw_path or '.'))
 if p!=root and not p.startswith(root.rstrip('/')+'/'): raise ValueError('outside')
 parts={x.lower() for x in p.split('/')}; base=os.path.basename(p).lower()
 if base in blocked or base.startswith('.env.') or base.endswith(('.pem','.key','.p12','.pfx','.kdbx')) or any(x in {'.ssh','.gnupg','.aws','.git','.kube','.docker'} for x in parts): raise PermissionError('secret')
 return p
def rel(p): return os.path.relpath(p,root)
try:
 target=safe(raw); rows=[]
 if op=='tree':
  depth=3
  for current,dirs,files in os.walk(target):
   dirs[:]=sorted(d for d in dirs if d not in {'.git','.aria-vibelab','node_modules','__pycache__'} and not d.startswith('.env'))
   level=os.path.relpath(current,target).count(os.sep)+(0 if current==target else 1)
   if level>=depth: dirs[:]=[]
   for name in sorted(files):
    try: safe(os.path.join(rel(current),name))
    except Exception: continue
    rows.append(rel(os.path.join(current,name)))
    if len(rows)>=limit: break
   if len(rows)>=limit: break
  text='\\n'.join(rows)
 elif op=='read':
  if not os.path.isfile(target): raise FileNotFoundError('file')
  data=open(target,'rb').read(65537)
  if b'\\0' in data: raise ValueError('binary')
  text=data[:65536].decode('utf-8','replace')
 elif op=='search':
  if not query: raise ValueError('query')
  for current,dirs,files in os.walk(root):
   dirs[:]=sorted(d for d in dirs if d not in {'.git','.aria-vibelab','node_modules','__pycache__'} and not d.startswith('.env'))
   for name in sorted(files):
    candidate=os.path.join(current,name)
    try: safe(rel(candidate)); data=open(candidate,'rb').read(131072)
    except Exception: continue
    if b'\\0' in data: continue
    for number,line in enumerate(data.decode('utf-8','replace').splitlines(),1):
     if query.casefold() in line.casefold(): rows.append(f'{rel(candidate)}:{number}:{line[:300]}')
     if len(rows)>=limit: break
    if len(rows)>=limit: break
   if len(rows)>=limit: break
  text='\\n'.join(rows)
 else:
  args={'git_status':['status','--short','--branch'],'git_log':['log','--oneline','--decorate','-n',str(min(limit,50))],'git_diff':['diff','--stat','--','.',]}[op]
  p=subprocess.run(['git','-C',root,*args],text=True,capture_output=True,timeout=5)
  text=(p.stdout if p.returncode==0 else p.stderr)[:65536]
 print(json.dumps({'operation':op,'content':text[:65536],'truncated':len(text)>65536}))
except PermissionError: print(json.dumps({'error':'vibelab_project_secret_refused'})); raise SystemExit(4)
except Exception as exc: print(json.dumps({'error':'vibelab_project_read_failed','detail':type(exc).__name__})); raise SystemExit(5)"""
        command = (
            f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)} "
            f"{shlex.quote(clean_operation)} {shlex.quote(str(path or ''))} "
            f"{shlex.quote(str(query or '')[:200])} {max(1, min(200, int(limit or 80)))}"
        )
        code, stdout, _stderr = await self._run(ssh_ref, command, timeout=8.0)
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except (IndexError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("vibelab_project_read_failed") from exc
        if code != 0 or payload.get("error"):
            raise ValueError(str(payload.get("error") or "vibelab_project_read_failed"))
        return payload

    async def probe_agent(self, *, ssh_ref: str, agent_type: str, binary_path: str) -> _RemoteProbeResult:
        binary = str(binary_path or agent_type).strip()
        if not _BINARY_RE.fullmatch(binary):
            raise ValueError("vibelab_agent_binary_invalid")
        agent = str(agent_type or "").strip().lower()
        if agent == "claude":
            command = (
                PROBE_COMMAND + "; "                                  # first: a long `--help` must not push the marker out of the output limit
                f"resolved=$(command -v {shlex.quote(binary)}) || exit 127; "
                "printf 'ARIA_BINARY=%s\\n' \"$resolved\"; "
                f"printf 'ARIA_VERSION='; {shlex.quote(binary)} --version; "
                f"printf 'ARIA_HELP_BEGIN\\n'; {shlex.quote(binary)} --help; printf 'ARIA_HELP_END\\n'; "
                f"printf 'ARIA_AUTH_BEGIN\\n'; {shlex.quote(binary)} auth status 2>&1; auth_rc=$?; "
                "printf '\\nARIA_AUTH_RC=%s\\n' \"$auth_rc\""
            )
        else:
            command = (
                PROBE_COMMAND + "; "
                f"command -v {shlex.quote(binary)} >/dev/null 2>&1 || exit 127; "
                f"{shlex.quote(binary)} --version; {shlex.quote(binary)} app-server --help; "
                f"{shlex.quote(binary)} login status 2>&1 || true"
            )
        code, stdout, stderr = await self._run(ssh_ref, command, timeout=8.0, max_stdout=CLAUDE_PROBE_OUTPUT_LIMIT)
        text = f"{stdout}\n{stderr}"[:CLAUDE_PROBE_OUTPUT_LIMIT]
        binary_line = next((line.partition("=")[2].strip() for line in stdout.splitlines() if line.startswith("ARIA_BINARY=")), "")
        version_line = next((line.partition("=")[2].strip() for line in stdout.splitlines() if line.startswith("ARIA_VERSION=")), "")
        first = version_line or next((line.strip() for line in stdout.splitlines() if line.strip() and not line.startswith("ARIA_")), "")   # our probe markers are no version
        capabilities: list[str] = []
        if agent == "claude":
            capabilities.extend(
                name for name, needles in {**CLAUDE_HELP_CAPABILITY_NEEDLES, **CLAUDE_OPTIONAL_CAPABILITY_NEEDLES}.items()
                if all(needle in text for needle in needles)
            )
        elif "stdio" in text and "app-server" in text:
            capabilities.extend(("app-server", "stdio", "approval-events", "resume"))
        lowered = text.lower()
        auth_match = re.search(r'"loggedIn"\s*:\s*(true|false)', text, re.IGNORECASE)
        if auth_match:
            login_status = "ready" if auth_match.group(1).lower() == "true" else "not_ready"
        else:
            login_status = "ready" if any(term in lowered for term in ("logged in", "authenticated")) else "not_ready"
        sandbox_line = next((line.partition("=")[2].strip() for line in stdout.splitlines() if line.startswith("ARIA_SANDBOX=")), "")
        return _RemoteProbeResult(
            available=code == 0, version=first[:120], binary_path=binary_line[:300], login_status=login_status,
            capabilities=tuple(capabilities), error="" if code == 0 else f"exit_{code}",
            sandbox=sandbox_line if sandbox_line in {"ok", "missing", "blocked"} else "",
        )

    async def probe_sandbox(self, *, ssh_ref: str) -> str:
        """Ask the host once whether bubblewrap can run (``ok`` / ``missing`` / ``blocked``); never raises for a host that answers."""
        code, stdout, _stderr = await self._run(ssh_ref, PROBE_COMMAND, timeout=8.0)
        line = next((row.partition("=")[2].strip() for row in stdout.splitlines() if row.startswith("ARIA_SANDBOX=")), "")
        return line if line in {"ok", "missing", "blocked"} else ""

    async def metrics(self, *, ssh_ref: str, project_path: str) -> dict[str, object]:
        script = """import json,os,time
def cpu():
 p=open('/proc/stat').readline().split()[1:]; v=list(map(int,p)); return sum(v),v[3]+v[4]
started=time.time(); a=cpu(); time.sleep(0.5); b=cpu(); elapsed=time.time()-started; total=max(1,b[0]-a[0]); idle=b[1]-a[1]
m={}
for line in open('/proc/meminfo'):
 k,v=line.split(':',1); m[k]=int(v.split()[0])*1024
s=os.statvfs(os.path.realpath(os.sys.argv[1])); size=s.f_blocks*s.f_frsize; free=s.f_bfree*s.f_frsize; f_bavail=s.f_bavail*s.f_frsize; used=size-free; percent=used/(used+f_bavail) if used+f_bavail else 0
print(json.dumps({'cpu_percent':round(100*(total-idle)/total,1),'cpu_count':max(1,os.cpu_count() or 1),'cpu_delta_total':total,'cpu_delta_idle':idle,'sample_seconds':round(elapsed,3),'sampled_at':time.time(),'ram_used':m.get('MemTotal',0)-m.get('MemAvailable',0),'ram_total':m.get('MemTotal',0),'load':list(os.getloadavg()),'disk_used':used,'disk_total':used+f_bavail,'disk_percent':round(100*percent,1)}))"""
        command = f"python3 -c {shlex.quote(script)} {shlex.quote(project_path)}"
        code, stdout, _stderr = await self._run(ssh_ref, command, timeout=3.0)
        if code != 0:
            raise RuntimeError("vibelab_metrics_failed")
        payload = json.loads(stdout.strip().splitlines()[-1])
        if not isinstance(payload, dict):
            raise ValueError("vibelab_metrics_invalid")
        return payload
