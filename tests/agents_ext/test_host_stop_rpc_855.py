"""#855's third check: a real ``--mode rpc`` parent, ``children/stop`` on its background agent, the next notice.

The shape of ``tests/rpc/test_cancelled_delegation_reopen_800.py``: a scripted chat-completions
server, a real parent whose model spawns one background agent, a real delegated child that says what
it found and runs ``bash sleep 30``. While the child is in that tool the host sends
``children/stop``, then ``children/notices``, and the server keeps the parent's request that carries
the notice: what the model reads.

Fails on b0e5f241: the end frame says "stopped by the session (stop, /new, /resume, /fork or quit)"
and the notice "stopped by the user (/jobs)".

POSIX only, as the file it follows: the parent's and the child's pipes and the child's process group
are POSIX here.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.env_sandbox import child_env
from tests.rpc.test_cancelled_delegation_reopen_800 import _FOUND, _call, _launch, _say, _Server

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="real child pipes are POSIX here")

HOST = "stopped by the RPC host (children/stop)"
OTHERS = ("stopped by the user (/jobs)", "stopped by the session (stop, /new, /resume, /fork or quit)")


class _Spawning(_Server):
    """The parent spawns one background agent, then only talks; its requests are kept."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[dict[str, Any]] = []

    def answer(self, body: dict[str, Any]) -> list[Any]:
        names = [tool.get("function", {}).get("name") for tool in body.get("tools") or []]
        if "agent" not in names:
            return super().answer(body)
        self.requests.append(body)
        if len(self.requests) == 1:
            return _call("agent", {"action": "spawn", "profile": "general-purpose", "task": "TASK ALPHA"}, "p1")
        return _say("PARENT WAITS")


def _control(request_id: str, method: str, **params: Any) -> dict[str, Any]:
    return {"type": "aelix_control", "id": request_id, "method": method, "params": params}


async def test_a_hosts_stop_reads_the_same_in_the_end_frame_and_at_the_next_notice(tmp_path: Path) -> None:
    home, agent_dir, cwd = tmp_path / "home", tmp_path / "home" / "agent", tmp_path / "repo"
    for directory in (home / ".config", agent_dir, cwd):
        directory.mkdir(parents=True, exist_ok=True)
    with _Spawning() as server:
        (agent_dir / "models.json").write_text(
            json.dumps({"providers": {"mockp": {
                "baseUrl": server.url, "apiKey": "MOCK_KEY", "api": "openai-completions",
                "models": [{"id": "mockm", "reasoning": False, "input": ["text"],
                            "cost": {"input": 1.0, "output": 2.0, "cacheRead": 0, "cacheWrite": 0},
                            "contextWindow": 100000, "maxTokens": 4096}]}}}),
            encoding="utf-8",
        )
        env = child_env(
            home,
            XDG_CONFIG_HOME=str(home / ".config"),
            AELIX_CODING_AGENT_DIR=str(agent_dir),
            PI_OFFLINE="1",
            MOCK_KEY="not-a-real-key",
            PYTHONUNBUFFERED="1",
        )
        argv = ["--mode", "rpc", "--model", "mockm", "--provider", "mockp", "--agents", "--permission-mode", "yolo"]
        rpc = await _launch(argv, cwd, env)
        try:
            await rpc.call({"type": "prompt", "id": "p1", "message": "delegate it in the background"})
            began = time.monotonic()
            while server.child < 1:
                assert time.monotonic() - began < 90, "the child made no request"
                assert rpc.proc.returncode is None, rpc.stderr.decode("utf-8", "replace")[-2000:]
                await asyncio.sleep(0.05)
            await rpc.wait_for(lambda o: o.get("type") == "agent_end", 60, "the end of the spawning turn")
            found = await rpc.wait_for(
                lambda o: o.get("type") == "aelix_child" and o["event"] == "text" and _FOUND in str(o["data"]),
                60, "the child's own words",
            )
            stopped = await rpc.call(_control("c1", "children/stop", id=found["data"]["id"]))
            assert stopped["success"], stopped
            end = await rpc.wait_for(
                lambda o: o.get("type") == "aelix_child" and o["event"] == "state" and o["data"].get("end"),
                60, "the child's end frame",
            )
            await rpc.wait_for(lambda o: o.get("type") == "aelix_notice", 60, "aelix_notice")
            before = len(server.requests)
            placed = await rpc.call(_control("c2", "children/notices"), timeout=90)
            assert placed["success"] and placed["data"]["started"], placed
        finally:
            await rpc.close()

    assert (end["data"]["end"], end["data"]["outcome"]) == ("stopped", "aborted")
    assert end["data"]["reason"] == HOST
    assert len(server.requests) == before + 1, "one notice turn, one request"
    notice = json.dumps(server.requests[-1]["messages"][-1], ensure_ascii=False)
    assert f"The delegated agent did not finish: {HOST}" in notice and _FOUND in notice
    assert not [other for other in OTHERS if other in notice]
