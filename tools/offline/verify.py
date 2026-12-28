"""Exercise the controller and MCP in clean, modded and reopened single-player worlds."""

import json
import math
import secrets
import subprocess as sp
import sys

from agent import GAME, PACK, ROOT, SESSIONS, digest, environment, invoke, start, stop

ITEM = "agent_probe:glowing_amethyst"


def offline_rejection(text):
    # Startup can reject an option before the language pack has been loaded.
    return any(
        s in text.lower()
        for s in ("horizon.developer_offline.single_player", "single-player only")
    )


def check(ok, detail):
    if not ok:
        raise RuntimeError(str(detail))


def mcp_inventory(label):
    requests = [
        (
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "offline-probe", "version": "1.0"},
            },
        ),
        ("notifications/initialized", {}),
        ("tools/list", {}),
        ("tools/call", {"name": "inventory", "arguments": {}}),
    ]
    messages = []
    for i, (method, params) in enumerate(requests, 1):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            msg["id"] = i
        messages.append(json.dumps(msg))
    proc = sp.run(
        [sys.executable, "-B", ROOT / "agent.py", "--session", label, "mcp"],
        input="\n".join(messages) + "\n",
        text=True,
        check=False,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    check(proc.returncode == 0, proc.stderr)
    replies = {v.get("id"): v for v in map(json.loads, proc.stdout.splitlines())}
    check(1 in replies and "result" in replies[1], "No MCP initialize reply")
    names = {t["name"] for t in replies[3]["result"]["tools"]}
    check({"state", "inventory", "block"}.issubset(names), "Missing game tools")
    result = replies[4]["result"]
    check(not result.get("isError"), result)
    counts = json.loads(result["content"][0]["text"])["counts"]
    return {"tools": len(names), "count": counts.get(ITEM, 0)}


def check_world(call, wasm):
    state = call("state")
    pos = [math.floor(x) for x in state["player"]["position"]]
    pos[1] += 3
    before = call("block", *pos)["block"]
    check(before != ITEM, "Expected a fresh test world")
    call("give", ITEM, 3)
    call("setblock", *pos, ITEM)
    call("wait", 10)
    result = {
        "position": pos,
        "before": before,
        "block": call("block", *pos)["block"],
        "light": call("light", *pos, *pos)["block"],
        "count": call("inventory")["counts"].get(ITEM),
    }
    check(
        result["block"] == ITEM
        and str(result["light"]) == "7"
        and result["count"] == 3,
        result,
    )
    if wasm:
        replies = []
        for target in [f"{pos[0] // 16} {pos[2] // 16}", "off"]:
            call("chat", "view " + target)
            wanted = "view centre " + target
            call("wait-for", "chat", wanted, "--timeout", "20")
            replies.append(wanted)
        result["wasm_chat"] = replies
    return result


def run(wasm):
    ident = secrets.token_hex(5)
    label = "probe-" + ident
    modded = SESSIONS / ("session-" + label)
    clean = SESSIONS / ("session-clean-" + ident)
    work = SESSIONS / ("package-" + ident)
    work.mkdir(parents=True)
    env = environment(work)
    report = {
        "test": ident,
        "game_sha256": digest(GAME),
        "wasm": bool(wasm),
        "results": {},
    }
    results = report["results"]
    progress = work / "result.json"

    def save(step, data):
        results[step] = data
        progress.write_text(json.dumps(report, indent=2) + "\n")
        print(step, json.dumps(data), file=sys.stderr, flush=True)

    def pack(cwd, *words):
        p = sp.run(
            [PACK, "horizon-mod", *words],
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            check=False,
            capture_output=True,
            timeout=90,
        )
        check(p.returncode == 0, p.stderr or p.stdout)

    pack(work, "new", "agent_probe")
    src = work / "agent_probe"
    pack(src, "build")
    mod = src / "target/horizon-mod/agent_probe.hmod"
    mods = [mod, wasm] if wasm else [mod]
    save("packages", {p.name: digest(p) for p in mods})
    for case, args in [
        ("multiplayer", ["--server", "127.0.0.1:1"]),
        ("session", ["--session-stdin"]),
    ]:
        refusal = sp.run(
            [GAME, "--developer-single-player", "--headless", *args],
            env=env,
            cwd=work,
            stdin=sp.DEVNULL,
            text=True,
            encoding="utf-8",
            check=False,
            capture_output=True,
            timeout=30,
        )
        message = (refusal.stderr + refusal.stdout).strip()
        check(
            refusal.returncode == 2 and offline_rejection(message),
            (refusal.returncode, message[-500:]),
        )
        save(case, {"status": refusal.returncode, "error": message})
    start(clean, [])
    try:
        negative = invoke(clean, "give", ITEM, 3, expect_error=True)
        check("unknown item" in str(negative["error"]).lower(), negative)
        save("without_mod", negative["error"])
        denied = invoke(clean, "lan", "open", 0, expect_error=True)
        check(offline_rejection(str(denied["error"])), denied)
        save("lan", denied["error"])
    finally:
        stop(clean)
    start(modded, mods)
    try:
        world = check_world(lambda *words: invoke(modded, *words), wasm)
        save("in_world", world)
        mcp = mcp_inventory(label)
        save("mcp", mcp)
        check(mcp["count"] == 3, mcp)
    finally:
        stop(modded)
    start(modded, mods)
    try:
        actual = invoke(modded, "block", *world["position"])["block"]
        count = invoke(modded, "inventory")["counts"].get(ITEM)
        save("reopened", {"block": actual, "count": count})
        check(actual == ITEM and count == 3, "Mod state changed after saving")
    finally:
        stop(modded)
    save("complete", True)
    return {
        "passed": True,
        "report": str(progress),
        "session": label,
        "mod": str(mod),
        "wasm": bool(wasm),
    }
