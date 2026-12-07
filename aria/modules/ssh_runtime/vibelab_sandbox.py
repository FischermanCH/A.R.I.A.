"""Sandbox for Vibe:Lab agents at autonomy L3 (alpha1151): the agent process runs inside ``bubblewrap`` on the SSH host.

The launcher is a small stdlib-only Python program that runs ON THE HOST (ARIA already needs ``python3`` there for its workspace
scripts). It builds the ``bwrap`` argument list from what really exists on that host and then replaces itself with ``bwrap``
(``os.execvp``), so the process id ARIA records stays the agent's process id and the exit code is the agent's own.

What the agent can do inside:
* read the whole file system (tools, compilers, the project's checkout), but NOT write it;
* write the run's worktree, the git admin directory of THIS worktree plus the shared object store (so ``git add`` works; refs and
  config of the main repository stay read-only), a private temp directory, ``~/.claude`` / ``~/.codex`` (its own state, so
  ``--resume`` and the login keep working), ``~/.cache``, ``~/.npm`` and the per-agent "additional writable paths";
* use the network (the provider API needs it);
* NOT see ``~/.ssh``, ``~/.gnupg``, cloud/registry credentials and the ssh-agent socket directory.

``$HOME`` inside is a private writable directory: Claude Code rewrites ``~/.claude.json`` by writing a temp file and renaming it, which
cannot work on a read-only home. The file is seeded as a private copy; the original is never touched.
"""

from __future__ import annotations

import json
import shlex
from typing import Iterable

HIDDEN_HOME_ENTRIES = (
    ".ssh", ".gnupg", ".aws", ".config/gcloud", ".kube", ".docker", ".azure", ".config/gh",
    ".netrc", ".git-credentials", ".pypirc", ".npmrc",
)
# Per-agent-type state directories that stay writable (mapped into the private home).
STATE_DIRS = (".claude", ".codex", ".cache", ".npm")
SEEDED_FILES = (".claude.json", ".gitconfig")

PROBE_COMMAND = (
    "if ! command -v bwrap >/dev/null 2>&1; then printf 'ARIA_SANDBOX=missing\\n'; "
    "elif bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid --die-with-parent true >/dev/null 2>&1; then printf 'ARIA_SANDBOX=ok\\n'; "
    "else printf 'ARIA_SANDBOX=blocked\\n'; fi"
)

LAUNCHER = r'''import json, os, sys, tempfile
wt = os.path.realpath(sys.argv[1]); extra = json.loads(sys.argv[3]); cmd = sys.argv[6:]
hidden, state, seeded = json.loads(os.environ.pop("ARIA_SANDBOX_CFG"))
real_home = os.path.realpath(os.environ.get("HOME") or os.path.expanduser("~"))
def inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")
rw = [wt]
gitfile = os.path.join(wt, ".git")
if os.path.isfile(gitfile):
    try:
        gitdir = open(gitfile).read().strip().split("gitdir:", 1)[1].strip()
        gitdir = os.path.realpath(gitdir if os.path.isabs(gitdir) else os.path.join(wt, gitdir))
        common = gitdir
        cfile = os.path.join(gitdir, "commondir")
        if os.path.isfile(cfile):
            common = os.path.realpath(os.path.join(gitdir, open(cfile).read().strip()))
        rw += [gitdir, os.path.join(common, "objects")]
    except Exception as exc:
        sys.stderr.write("ARIA_SANDBOX_GIT_SKIP=%s\n" % exc)
extras = []
for item in extra:
    path = os.path.realpath(item)
    if os.path.exists(path):
        extras.append(path)
    else:
        sys.stderr.write("ARIA_SANDBOX_SKIP=%s\n" % item)
needed = rw + extras
base = next((b for b in ("/tmp", "/var/tmp") if os.path.isdir(b) and not any(inside(p, b) for p in needed)), "")
args = ["bwrap", "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
        "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
if os.path.isdir("/run/user"):
    args += ["--tmpfs", "/run/user"]
new_home = None
if base:
    args += ["--tmpfs", base]
    new_home = base + "/aria-agent-home"
for rel in hidden:
    path = os.path.join(real_home, rel)
    if os.path.isdir(path):
        args += ["--tmpfs", path]
    elif os.path.isfile(path):
        args += ["--ro-bind", "/dev/null", path]
keep = []
for path in rw + extras:
    args += ["--bind", path, path]
if new_home:
    for rel in state:
        src = os.path.join(real_home, rel)
        if os.path.isdir(src):
            args += ["--bind", src, os.path.join(new_home, rel)]
    for rel in seeded:
        src = os.path.join(real_home, rel)
        if os.path.isfile(src):
            handle = tempfile.TemporaryFile()
            handle.write(open(src, "rb").read()); handle.flush(); handle.seek(0)
            os.set_inheritable(handle.fileno(), True)
            keep.append(handle)
            args += ["--file", str(handle.fileno()), os.path.join(new_home, rel)]
    args += ["--setenv", "HOME", new_home]
args += ["--unsetenv", "SSH_AUTH_SOCK", "--chdir", wt, "--"] + cmd
os.execvp("bwrap", args)
'''


def sandbox_command(*, worktree: str, inner: str, extra_rw: Iterable[str] = ()) -> str:
    """Shell text that replaces ``exec <inner>`` by the same program inside the sandbox.

    ``inner`` is the already shell-quoted program line (without a leading ``exec``)."""
    tokens = shlex.split(inner)
    extra = [str(path) for path in extra_rw if str(path).strip()]
    config = json.dumps([list(HIDDEN_HOME_ENTRIES), list(STATE_DIRS), list(SEEDED_FILES)])
    quoted = " ".join(shlex.quote(token) for token in tokens)
    return (
        f"ARIA_SANDBOX_CFG={shlex.quote(config)} exec python3 -c {shlex.quote(LAUNCHER)} {shlex.quote(worktree)} sandbox "
        f"{shlex.quote(json.dumps(extra))} - -- {quoted}"
    )
