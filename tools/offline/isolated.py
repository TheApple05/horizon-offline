"""An independent offline check. The game and the controller share one AppContainer."""

import json
import os
import shutil
import socket
import subprocess as sp
import tempfile
import time
from pathlib import Path

import agent
from appcontainer import SYS, B, D, Offline, P, S, check, func
from verify import check_world, offline_rejection


def start_game(box, env, home, game, flags):
    # The controller's usual launch opens NUL, denied here. Give the game private files.
    endpoint = home / "control.json"
    with (
        (home / "empty").open("xb+") as entry,
        (home / "client.out").open("xb") as out,
        (home / "client.err").open("xb") as err,
    ):
        pid = box.start(
            [game, *flags, "--control-socket", endpoint], env, [entry, out, err]
        )
    watch = func("kernel32", "FindFirstChangeNotificationW", P, S, B, D)(
        str(home), False, 0x11
    )
    check(watch != P(-1).value)
    wait = func("kernel32", "WaitForMultipleObjects", D, D, P, B, D)
    events = (P * 2)(box.children[pid], watch)
    deadline = time.monotonic() + 300
    try:
        while not endpoint.exists() or not endpoint.stat().st_size:
            which = wait(
                2, events, False, max(1, int((deadline - time.monotonic()) * 1000))
            )
            if which == 0:
                raise RuntimeError(
                    f"Game exited before opening the endpoint (status {box.finish(pid, 0)})"
                )
            if which != 1 or time.monotonic() > deadline:
                raise TimeoutError("No game control endpoint")
            check(func("kernel32", "FindNextChangeNotification", B, P)(watch))
    finally:
        func("kernel32", "FindCloseChangeNotification", B, P)(watch)
    return pid


def outside_probe(box, env):
    """A live host listener should be unreachable even though in-container IPC works."""
    with socket.socket() as outside:
        outside.bind(("127.0.0.1", 0))
        outside.listen(1)
        outside.settimeout(0.3)
        port = outside.getsockname()[1]
        code = (
            "$ErrorActionPreference='Stop';$c=[Net.Sockets.TcpClient]::new();"
            f"try{{$f=$c.ConnectAsync('127.0.0.1',{port});"
            "if($f.Wait(2000)){[Console]::WriteLine('connected')}else{[Console]::WriteLine('timeout')}}"
            "catch{[Console]::WriteLine($_.Exception.GetBaseException().NativeErrorCode)}"
            "finally{$c.Dispose()}"
        )
        shell = SYS / "WindowsPowerShell/v1.0/powershell.exe"
        reply = box.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", code], env, timeout=15
        )
        try:
            conn, _ = outside.accept()
        except TimeoutError:
            if reply.stdout.strip() in ("10013", "timeout"):
                return reply.stdout.strip()
            raise RuntimeError("Host listener probe was inconclusive")
        conn.close()
        raise RuntimeError(
            "The isolated client reached a listener outside the AppContainer"
        )


def exercise(box, wasm):
    folder = box.folder
    home = folder / "proof"
    binary = folder / "bin"
    binary.mkdir()
    files = [agent.GAME, agent.CTL, agent.PACK]
    if wasm:
        files.append(agent.WASM_STD)
    for path in files:
        shutil.copyfile(path, binary / path.name)
    resources = folder / "resources"
    copy = sp.run(
        [
            SYS / "robocopy.exe",
            agent.RES,
            resources,
            "/E",
            "/COPY:DAT",
            "/XJ",
            "/R:0",
            "/W:0",
            "/NFL",
            "/NDL",
            "/NP",
            "/NJH",
            "/NJS",
        ],
        creationflags=sp.CREATE_NO_WINDOW,
        check=False,
        capture_output=True,
    )
    if copy.returncode >= 8:
        raise RuntimeError(
            f"Could not copy the prepared resources (robocopy {copy.returncode})"
        )
    env = agent.environment(home)
    env["PATH"] = os.pathsep.join(map(str, (binary, SYS)))
    report = {
        "environment": "Windows AppContainer",
        "capabilities": 0,
        "artifacts": {p.name: agent.digest(binary / p.name) for p in files},
        "outside_loopback_connect": outside_probe(box, env),
    }

    pack = [binary / agent.PACK.name, "horizon-mod"]
    box.run([*pack, "new", "agent_probe"], env)
    project = folder / "agent_probe"
    box.run([*pack, "build"], env, cwd=project)
    mod = project / "target/horizon-mod/agent_probe.hmod"
    mods = [mod]
    if wasm:
        mods.append(folder / "fixture.hmod")
        shutil.copyfile(wasm, mods[-1])
    report["packages"] = {}
    for path in mods:
        checked = box.run([*pack, "check", path, "--json"], env)
        package = json.loads(checked.stdout)["report"]
        report["packages"][package["id"]] = package["sha256"]
    if "agent_probe" not in report["packages"]:
        raise RuntimeError("The content probe was not packaged")

    ctl = [binary / agent.CTL.name, "--socket", home / "control.json"]

    def call(*words, timeout=75):
        reply = box.run([*ctl, *words], env, timeout=timeout, check=False)
        if reply.returncode:
            raise RuntimeError(f"Controller {words[0]} failed ({reply.returncode})")
        return json.loads(reply.stdout)

    pid = start_game(
        box, env, home, binary / agent.GAME.name, agent.game_args(home, resources, mods)
    )
    try:
        call("wait-ready", 240, timeout=270)
        report["in_world"] = check_world(call, wasm)
        denied = box.run([*ctl, "lan", "open", "0"], env, check=False)
        if not denied.returncode or not offline_rejection(denied.stdout):
            raise RuntimeError("Expected the offline LAN refusal")
        report["lan"] = json.loads(denied.stdout)["error"]
    finally:
        if not box.exited(pid):
            call("quit")
        report["game_exit"] = box.finish(pid, 120)
    if report["game_exit"]:
        raise RuntimeError("Game did not shut down cleanly")
    return report


def run(wasm):
    agent.SESSIONS.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="isolation-", dir=agent.SESSIONS) as temp,
        Offline(Path(temp)) as box,
    ):
        report = exercise(box, wasm)
    return {"passed": True, **report}
