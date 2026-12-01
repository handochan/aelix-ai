"""An open aelix session for the install e2e jobs (#934): the upgrade has to work
while one runs, and the session has to keep working after it.

    python e2e-session.py start <state dir>   start `aelix --mode rpc` from the launcher
                                              on PATH, detached, and wait for its answer
    python e2e-session.py ask <state dir>     one more request; exit 1 without an answer
    python e2e-session.py where <state dir>   the executable path of the session's
                                              processes (Windows: the launcher's
                                              descendants; POSIX: the interpreter in argv)
    python e2e-session.py stop <state dir>    close its stdin, wait, then kill

RPC mode, with stdin held open, is the holder: it needs no credentials, it loads the
same compiled extension modules as the TUI (the files that kept #934's deletion from
finishing on Windows), and each request makes it import and run more of aelix. A
detached `serve` process owns the session's pipes, so the session outlives the CI
step that started it; later steps talk to it through files in <state dir>.

Standard library only; run with the runner's own python, never aelix's.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

WINDOWS = os.name == "nt"
#: Requests that need no model and no credentials, each answered by every aelix
#: release with an RPC mode (v0.1.0-beta.2 included).
REQUESTS = ("get_state", "get_available_models", "get_commands")


def _wait(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return predicate()


def _answers(state: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    path = state / "out.jsonl"
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("type") == "response" and isinstance(msg.get("id"), str):
            out[msg["id"]] = msg
    return out


def serve(state: Path) -> int:
    launcher = shutil.which("aelix")
    if launcher is None:
        (state / "exit").write_text("no aelix on PATH\n", encoding="utf-8")
        return 1
    with open(state / "err.log", "wb") as err:
        proc = subprocess.Popen(
            [launcher, "--mode", "rpc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err
        )
        (state / "aelix.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        (state / "launcher").write_text(launcher + "\n", encoding="utf-8")

        def pump() -> None:
            assert proc.stdout is not None
            with open(state / "out.jsonl", "ab") as out:
                for raw in proc.stdout:
                    out.write(raw)
                    out.flush()

        threading.Thread(target=pump, daemon=True).start()
        inbox = state / "requests"
        assert proc.stdin is not None
        while proc.poll() is None:
            if (state / "stop").exists():
                proc.stdin.close()
                try:
                    proc.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                break
            for req in sorted(inbox.glob("*.json")):
                proc.stdin.write(req.read_bytes().rstrip(b"\r\n") + b"\n")
                proc.stdin.flush()
                req.rename(req.with_suffix(".sent"))
            time.sleep(0.2)
        code = proc.wait()
    (state / "exit").write_text(f"{code}\n", encoding="utf-8")
    return 0


def ask(state: Path, *, seconds: float = 90) -> int:
    inbox = state / "requests"
    sent = len(list(inbox.glob("*.sent"))) + len(list(inbox.glob("*.json")))
    ids = []
    for n, kind in enumerate(REQUESTS):
        rid = f"r{sent + n}-{kind}"
        ids.append(rid)
        tmp = inbox / f"{rid}.part"
        tmp.write_text(json.dumps({"id": rid, "type": kind}), encoding="utf-8")
        tmp.rename(inbox / f"{sent + n:04d}.json")
    if not _wait(lambda: all(i in _answers(state) for i in ids) or (state / "exit").exists(), seconds):
        print(f"no answer to {ids} within {seconds:.0f} s; stderr tail:\n{_tail(state)}")
        return 1
    got = _answers(state)
    for rid in ids:
        msg = got.get(rid)
        if msg is None or msg.get("success") is not True:
            print(f"{rid}: {json.dumps(msg)[:400] if msg else 'no answer (the session ended)'}\n{_tail(state)}")
            return 1
        print(f"{rid}: answered, success")
    return 0


def _tail(state: Path) -> str:
    path = state / "err.log"
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    return "\n".join(text.splitlines()[-20:])


def start(state: Path) -> int:
    state.mkdir(parents=True, exist_ok=True)
    (state / "requests").mkdir(exist_ok=True)
    args = [sys.executable, "-I", str(Path(__file__).resolve()), "serve", str(state)]
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if WINDOWS:
        detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:  # out of the step's job object, where the runner allows it
            subprocess.Popen(args, creationflags=detached | 0x01000000, **kwargs)  # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            subprocess.Popen(args, creationflags=detached, **kwargs)
    else:
        subprocess.Popen(args, start_new_session=True, **kwargs)
    if not _wait(lambda: (state / "aelix.pid").exists() or (state / "exit").exists(), 60):
        print("the session did not start within 60 s")
        return 1
    print(f"session launcher: {(state / 'launcher').read_text(encoding='utf-8').strip()}")
    print(f"session pid: {(state / 'aelix.pid').read_text(encoding='utf-8').strip()}")
    return ask(state, seconds=180)


def where(state: Path) -> int:
    pid = int((state / "aelix.pid").read_text(encoding="utf-8"))
    if WINDOWS:
        # The uv launcher starts the environment's python.exe, which starts the base
        # interpreter: every descendant, with the image it runs.
        script = (
            "$all = @(Get-CimInstance Win32_Process); $todo = @(" + str(pid) + "); "
            "while ($todo.Count -gt 0) { $p = $todo[0]; $todo = @($todo | Select-Object -Skip 1); "
            "foreach ($c in @($all | Where-Object { $_.ParentProcessId -eq $p })) { "
            "Write-Output $c.ExecutablePath; $todo += $c.ProcessId } }"
        )
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        ).stdout
    else:
        out = subprocess.run(
            ["ps", "-ww", "-o", "args=", "-p", str(pid)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        ).stdout.split(" ")[0]
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if not lines:
        print(f"no process found for session pid {pid}")
        return 1
    for line in lines:
        print(line)
    return 0


def stop(state: Path) -> int:
    (state / "stop").write_text("", encoding="utf-8")
    if not _wait(lambda: (state / "exit").exists(), 90):
        print("the session did not stop within 90 s")
        return 1
    print(f"session exited: {(state / 'exit').read_text(encoding='utf-8').strip()}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("start", "serve", "ask", "where", "stop"):
        print(__doc__)
        return 2
    state = Path(argv[2])
    return {"start": start, "serve": serve, "ask": ask, "where": where, "stop": stop}[argv[1]](state)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
