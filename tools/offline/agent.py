"""Run a Horizon mod in a private offline Windows test world. Python 3.11+."""

import argparse
import ctypes as C
import hashlib
import json
import os
import re
import subprocess as sp
import sys
from ctypes import wintypes as W
from pathlib import Path

if sys.platform != "win32" or sys.version_info < (3, 11):
    sys.exit("The offline agent tools need Windows and Python 3.11 or newer.")

import msvcrt

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", REPO / "target"))
BIN = Path(os.environ.get("HORIZON_OFFLINE_BIN", TARGET / "debug")).resolve()
GAME = BIN / "horizon-client.exe"
CTL = BIN / "horizon-ctl.exe"
PACK = BIN / "cargo-horizon-mod.exe"
RES = Path(
    os.environ.get("HORIZON_OFFLINE_RESOURCES", REPO / ".local/horizon-client/26.4.1")
).resolve()
SESSIONS = Path(
    os.environ.get(
        "HORIZON_OFFLINE_HOME", Path(os.environ["LOCALAPPDATA"]) / "HorizonOffline"
    )
).resolve()
WASM_STD = BIN / "horizon-wasm-std.wasm"


def preflight():
    for exe in (GAME, CTL, PACK):
        if not exe.is_file():
            raise RuntimeError(
                f"Missing {exe}. Build the three tools or set HORIZON_OFFLINE_BIN. See README.md."
            )
    manifest = RES / "horizon-resources.json"
    if (
        not manifest.is_file()
        or json.loads(manifest.read_bytes()).get("minecraft") != "26.4.1"
    ):
        raise RuntimeError(
            f"Expected prepared Minecraft 26.4.1 files in {RES}. See HORIZON_OFFLINE_RESOURCES in README.md."
        )
    if SESSIONS.is_relative_to(RES):
        raise RuntimeError(
            "Choose HORIZON_OFFLINE_HOME outside the prepared resources."
        )


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def environment(home):
    env = {
        k: os.environ[k]
        for k in (
            "SystemRoot",
            "WINDIR",
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramData",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
            "COMSPEC",
            "SYSTEMDRIVE",
        )
        if k in os.environ
    }
    win = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str, (BIN, win / "System32", win)))
    for name, sub in {
        "HORIZON_HOME": "game",
        "HORIZON_LAUNCHER_HOME": "launcher",
        "XDG_DATA_HOME": "data",
        "XDG_CONFIG_HOME": "config",
        "USERPROFILE": "profile",
        "APPDATA": "profile/AppData/Roaming",
        "LOCALAPPDATA": "profile/AppData/Local",
        "TEMP": "tmp",
        "TMP": "tmp",
    }.items():
        path = home / sub
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env.update(
        HORIZON_LAUNCHER_NO_SELF_UPDATE="1",
        HORIZON_NO_AUDIO="1",
        HORIZON_COSMETICS="0",
        HORIZON_NO_DISCORD="1",
        HORIZON_TELEMETRY_URL="off",
        HORIZON_TEST_LOOPBACK="1",
        HORIZON_WORKER_THREADS="2",
        HORIZON_JOB_THREADS="2",
        HORIZON_FAR_THREADS="1",
        RAYON_NUM_THREADS="2",
        CARGO_NET_OFFLINE="true",
    )
    return env


def invoke(home, *words, expect_error=False, timeout=75):
    cmd = [CTL, "--socket", home / "control.json", *map(str, words)]
    r = sp.run(
        cmd,
        cwd=home,
        env=environment(home),
        stdin=sp.DEVNULL,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        creationflags=sp.CREATE_NO_WINDOW | sp.BELOW_NORMAL_PRIORITY_CLASS,
    )
    if (words[0] in ("logs", "help") or "--help" in words) and not r.returncode:
        return {"text": r.stdout}
    try:
        data = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(
            r.stderr.strip() or r.stdout[:500] or f"Controller exited {r.returncode}"
        )
    if expect_error:
        if not r.returncode or not data.get("error"):
            raise RuntimeError(f"{words[0]} unexpectedly succeeded")
    elif r.returncode:
        raise RuntimeError(str(data))
    return data


def wait_exit(pid, timeout=120000):
    k = C.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.OpenProcess.restype = W.HANDLE
    k.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    k.WaitForSingleObject.restype = W.DWORD
    k.GetExitCodeProcess.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
    k.CloseHandle.argtypes = [W.HANDLE]
    h = k.OpenProcess(0x101000, False, pid)
    if not h:
        if C.get_last_error() == 87:  # process already exited
            return
        raise C.WinError(C.get_last_error())
    try:
        if k.WaitForSingleObject(h, timeout) != 0:
            if not timeout:
                raise RuntimeError(
                    "Session already running. Use ctl state or stop first."
                )
            raise RuntimeError(f"Save is still closing (PID {pid}). Do not reopen yet.")
        code = W.DWORD()
        if not k.GetExitCodeProcess(h, C.byref(code)) or code.value:
            raise RuntimeError(f"Game exited with status {code.value}")
    finally:
        k.CloseHandle(h)


def stop(home):
    marker = home / "pid"
    pid = int(marker.read_text())
    invoke(home, "quit")
    wait_exit(pid)
    marker.unlink(missing_ok=True)
    return {"stopped": pid, "home": str(home)}


def start(home, mods):
    # Two agents can reach the same label before either game has written its endpoint.
    home.mkdir(parents=True, exist_ok=True)
    with (home / "startup.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("Another agent is starting this session.") from error
        return launch(home, mods)


def launch(home, mods):
    marker = home / "pid"
    if marker.exists():
        wait_exit(int(marker.read_text()), 0)
        marker.unlink()
    manifest = []
    for mod in mods:
        if mod.suffix.lower() != ".hmod" or not mod.is_file():
            raise ValueError(f"Expected a local .hmod archive, got {mod}")
        checked = sp.run(
            [PACK, "horizon-mod", "check", mod, "--json"],
            cwd=home,
            env=environment(home),
            check=False,
            capture_output=True,
            timeout=60,
            text=True,
            encoding="utf-8",
        )
        if checked.returncode:
            raise ValueError(
                f"Rejected {mod.name} — {checked.stderr or checked.stdout}"
            )
        report = json.loads(checked.stdout)["report"]
        if report["kind"] != "mod":
            raise ValueError(
                f"{mod.name} is a {report['kind']} package. Expected a content or Wasm mod."
            )
        if report.get("wasm") and not WASM_STD.is_file():
            raise RuntimeError(
                f"Missing {WASM_STD}. Build wasm-std as described in tools/offline/README.md."
            )
        manifest.append(report["sha256"])
    recorded = home / "packages.json"
    if recorded.exists():
        if json.loads(recorded.read_text()) != manifest:
            raise RuntimeError(
                "Mod list changed. Pick a new --session label to isolate the save."
            )
    else:
        with recorded.open("x") as out:
            json.dump(manifest, out)
    info = invoke(
        home, "launch", "--game", GAME, *game_args(home, RES, mods), timeout=330
    )
    marker.write_text(str(info["pid"]))
    try:
        invoke(home, "wait-ready", 240, timeout=255)
    except (Exception, KeyboardInterrupt):
        stop(home)
        raise
    return {
        "ready": True,
        "pid": info["pid"],
        "home": str(home),
        "log": info["log"],
        "mods": [str(p) for p in mods],
    }


def game_args(home, resources, mods):
    flags = [
        "--developer-single-player",
        "--headless",
        "--no-experimental-warning",
        "--name",
        "AgentLab",
        "--world",
        "Lab",
        "--creative",
        "--seed",
        "5",
        "--render-distance",
        "2",
        "--resources",
        resources,
        "--home",
        home / "game",
        "--game-dir",
        home / "game",
    ]
    for mod in mods:
        flags.extend(["--dev-mod", mod])
    return flags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--session", default="lab", help="isolated save label (default lab)"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start", help="start or resume a world").add_argument(
        "--mod", action="append", type=Path, default=[], help="local .hmod, repeatable"
    )
    sub.add_parser("ctl", help="send a game command").add_argument(
        "words", nargs=argparse.REMAINDER
    )
    sub.add_parser("mcp", help="attach a stdio MCP client to a running session")
    sub.add_parser("stop", help="quit and wait for the save")
    test = sub.add_parser(
        "verify", help="run the clean, modded and reopened world checks"
    )
    test.add_argument(
        "--wasm",
        type=Path,
        metavar="HMOD",
        help="also exercise the view-center-mod fixture",
    )
    test.add_argument(
        "--appcontainer",
        action="store_true",
        help="run a separate zero-capability Windows network isolation test",
    )
    ns = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", ns.session):
        parser.error("Use 1 to 48 letters, digits, underscores or hyphens.")
    home = SESSIONS / ("session-" + ns.session)
    if ns.cmd in ("verify", "start"):
        preflight()
    if ns.cmd == "verify":
        wasm = ns.wasm.resolve(strict=True) if ns.wasm else None
        if wasm and not WASM_STD.is_file():
            raise RuntimeError(
                f"Build the WebAssembly standard library at {WASM_STD} first."
            )
        if ns.appcontainer:
            from isolated import run
        else:
            from verify import run
        result = run(wasm)
    elif ns.cmd == "start":
        result = start(home, [m.resolve(strict=True) for m in ns.mod])
    elif not (home / "pid").is_file():
        parser.error("Start this session first.")
    elif ns.cmd == "mcp":
        invoke(home, "hello")
        return sp.call(
            [CTL, "--socket", home / "control.json", "mcp"],
            cwd=home,
            env=environment(home),
        )
    elif ns.cmd == "stop":
        result = stop(home)
    else:
        if (
            not ns.words
            or ns.words[0].startswith("-")
            or ns.words[0] in ("launch", "quit", "mcp", "script")
        ):
            parser.error("Use start, stop, mcp or ctl followed by a game command.")
        result = invoke(home, *ns.words, timeout=330)
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
