# Test Horizon mods offline on Windows

Use this toolkit with **trusted local Horizon `.hmod` packages**. It runs the actual
game in [developer single-player mode](../../docs/api/launch-reference.md), with a
creative world, seed 5 and no display or GPU. It needs no account token, launcher
session or external server during testing. It does use a local controller.

Run the PowerShell examples from the repository root. If you already have the
three executables from this fork and prepared 26.4.1 files, [point the agent at
them](#use-existing-files) and skip straight to [verify](#verify-the-setup).

## Prepare once

Before disconnecting, install Python 3.11 or newer (`python` on PATH), Rust with
the Windows MSVC build tools and Windows SDK, and JDK 25. Set `JAVA_HOME` to
the JDK directory if other Java versions are installed. Start Minecraft Java
Edition **26.4.1** once with your own installation to populate the client,
libraries and assets. Have your own matching server JAR ready for the first
import. The [resource preparation guide](../../docs/native-client.md#run-from-a-checkout)
covers other installation layouts.

Build with the Rust version in [tools/ci/rust-version](../ci/rust-version).
This example assumes Cargo's default `target` directory.

```powershell
$rust = (Get-Content .\tools\ci\rust-version -Raw).Trim()
rustup toolchain install $rust --profile minimal --no-self-update
if ($LASTEXITCODE -ne 0) { throw 'Rust toolchain setup failed' }
cargo "+$rust" build --locked --no-default-features -p horizon-game -p horizon-ctl -p cargo-horizon-mod
if ($LASTEXITCODE -ne 0) { throw 'Agent build failed' }
cargo "+$rust" build --locked -p horizon-prepare
if ($LASTEXITCODE -ne 0) { throw 'Resource preparer build failed' }
```

Set `$minecraft` to the installation containing `versions\26.4.1`, `libraries`
and `assets`. Adjust `$serverJar` to your 26.4.1 server download. Keep the
private resources in the ignored `.local` directory.

```powershell
$bin = (Resolve-Path .\target\debug).Path
$resources = Join-Path $PWD '.local\horizon-client\26.4.1'
$minecraft = (Resolve-Path "$env:APPDATA\.minecraft" -ErrorAction Stop).Path
$serverJar = (Resolve-Path "$HOME\Downloads\server.jar" -ErrorAction Stop).Path
```

In the same shell, run **one** of the two imports below. For the offline
agent checks, [headless mod testing](#headless-mod-testing) is enough.

### Full resource import

Use this for a complete launcher installation. A successful import includes
sounds, languages, fonts, built-in packs and title artwork. The game data can
finish exporting before the launcher assets are copied, so check both exit codes.

```powershell
& "$bin\horizon-prepare.exe" --prepare --complete --root "$PWD" --minecraft-dir $minecraft --server-jar $serverJar --output $resources
if ($LASTEXITCODE -ne 0) { throw 'Resource preparation failed' }
& "$bin\horizon-prepare.exe" --check --root "$PWD" --output $resources
if ($LASTEXITCODE -ne 0) { throw 'Resources are incomplete' }
```

If you see `Missing asset object`, check that `$minecraft` points to the launcher
installation you used to play 26.4.1. Let the launcher finish installing the
version's assets, then rerun the full import. Keep the original asset index and
checksums intact.

### Headless mod testing

For gameplay tests that don't need the launcher media, you can import the
game data directly. This still requires your own matching game files, libraries
and asset index. The preparer checks the JARs and runs the Java exporters.
It can report missing optional assets. Stop on an import error.

```powershell
& "$bin\horizon-prepare.exe" --prepare --root "$PWD" --minecraft-dir $minecraft --server-jar $serverJar --output $resources
if ($LASTEXITCODE -ne 0) { throw 'Game data import failed' }
```

A passing headless test doesn't certify a complete resource set. Use the
full import and `--check` above before testing audio or visuals.

### After either import

Run [verify the setup](#verify-the-setup) to test a mod in the game.
With the same toolchain and dependencies cached, you can rebuild offline with
`cargo "+$rust" build --locked --offline --no-default-features -p horizon-game -p horizon-ctl -p cargo-horizon-mod`.
The agent uses the compiled programs directly. Prepare [Wasm support](#optional-wasm-test)
before disconnecting if needed.

## Use existing files

The defaults work after the build above. To reuse other paths, set these
variables **in every shell and MCP client** that will access the session. Use
absolute paths. Change the example directories to your own.

```powershell
$env:HORIZON_OFFLINE_BIN = 'C:\Horizon\bin'
$env:HORIZON_OFFLINE_RESOURCES = 'C:\Horizon\resources\26.4.1'
$env:HORIZON_OFFLINE_HOME = 'C:\Horizon\private-tests'
```

| Variable | Default | Contents |
| --- | --- | --- |
| `HORIZON_OFFLINE_BIN` | `target\debug`, or `debug` under `CARGO_TARGET_DIR` | `horizon-client.exe`, `horizon-ctl.exe` and `cargo-horizon-mod.exe` from this fork |
| `HORIZON_OFFLINE_RESOURCES` | `.local\horizon-client\26.4.1` | Prepared folder containing `horizon-resources.json` and the extracted resources |
| `HORIZON_OFFLINE_HOME` | `%LOCALAPPDATA%\HorizonOffline` | Private writable directory for test saves, packages, logs and reports, outside the resources |

Use a folder only your Windows account can access. Keep `control.json` private.
It contains the local control token. Never commit sessions, logs, game files or
prepared assets.

## Verify the setup

```powershell
$agent = '.\tools\offline\agent.cmd'
$check = & $agent verify | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$check.passed) { throw 'Offline checks failed' }
$report = Get-Content -Raw -LiteralPath $check.report | ConvertFrom-Json
$report.results
```

Each run creates fresh labels. Progress goes to stderr. On success, stdout
contains one JSON object with `passed`, `report`, `session`, `mod` and `wasm`.
Check the process exit code before consuming the result. A failed check exits
nonzero. The normal run leaves its generated sample and worlds in the private
directory for inspection.

| Result | Expected observation |
| --- | --- |
| `multiplayer`, `session`, `lan` | Server and session-input options exit with status 2. The running game refuses LAN hosting. |
| `without_mod` | Giving `agent_probe:glowing_amethyst` fails in the clean world. |
| `in_world` | The generated mod provides the block, its block light measures 7 and inventory holds 3 items. |
| `mcp` | Tool discovery succeeds and the MCP inventory call reads 3 items. |
| `reopened` | The saved block and all 3 items survive a clean shutdown and reload. |

## Test your own package

Change the path and label below. Repeat `--mod` for dependencies. For a known
working example, use `$mod = $check.mod` from the normal check above. Omit
`--mod` entirely for an unmodded control world with a **different** label.

```powershell
$agent = '.\tools\offline\agent.cmd'
$mod = (Resolve-Path '.\my-mod\target\horizon-mod\my_mod.hmod' -ErrorAction Stop).Path
$session = 'my-mod-v1'
& $agent --session $session start --mod $mod
if ($LASTEXITCODE -ne 0) { throw 'Mod check or game launch failed' }
try {
    & $agent --session $session ctl state
    if ($LASTEXITCODE -ne 0) { throw 'Could not read game state' }
    & $agent --session $session ctl wait 10
    if ($LASTEXITCODE -ne 0) { throw 'Game did not advance' }
    & $agent --session $session ctl inventory
    if ($LASTEXITCODE -ne 0) { throw 'Could not read inventory' }
    & $agent --session $session ctl logs --lines 80
    if ($LASTEXITCODE -ne 0) { throw 'Could not read game logs' }
} finally {
    & $agent --session $session stop
    if ($LASTEXITCODE -ne 0) { throw 'Check the game log before reopening this session' }
}
```

`start` checks each archive and waits for the player to spawn. Use the
[controller commands](../../docs/horizon-ctl-commands.md) to test behavior your
mod actually changes. For a block, try `ctl give namespace:block_id 3`, then
read `ctl inventory`. For a hook, try `ctl chat "your command"` and
`ctl wait-for chat "expected reply" --timeout 20`. Compare the result to the
control world. Starting successfully alone doesn't prove a hook ran.

- Put `--session` before the command. Use 1–48 letters, digits, underscores or
  hyphens. The default is `lab`. Give each agent a different label.
- Reopen a stopped session with the same ordered list of package hashes. Use a
  new label after rebuilding or changing mods. Never open a save in two games.
- Use `stop` to quit and wait for the save. If closing times out, check the PID
  and log reported by `start` before retrying. Leave live session files alone.
- A missing program, version mismatch or rejected package fails before launch.
  Check the configured directories and [inspect the archive](#inspect-an-archive).
  This workflow targets content and Wasm mods. Rendering, audio, native mods
  and multiplayer require other tests.

## Inspect an archive

Use the packager beside the game. This works even when its directory is outside
`PATH`. The example checks the generated sample. Replace `$check.mod` with your
own `.hmod` path to check another archive.

```powershell
$bin = if ($env:HORIZON_OFFLINE_BIN) { $env:HORIZON_OFFLINE_BIN }
       elseif ($env:CARGO_TARGET_DIR) { Join-Path $env:CARGO_TARGET_DIR 'debug' }
       else { Join-Path $PWD 'target\debug' }
$pack = Join-Path $bin 'cargo-horizon-mod.exe'
$mod = $check.mod
& $pack horizon-mod check $mod --json
if ($LASTEXITCODE -ne 0) { throw 'Archive check failed' }
```

## Connect an MCP agent

Start a session first, for example `& $agent --session lab start --mod $check.mod`.
Leave it running. Configure your client's stdio server with your absolute path to
`agent.py` and the same label. Use the same environment overrides as PowerShell.

```json
{
  "mcpServers": {
    "horizon-offline": {
      "command": "python",
      "args": ["-B", "C:\\src\\horizon-offline\\tools\\offline\\agent.py", "--session", "lab", "mcp"]
    }
  }
}
```

Have the client list tools, call `state`, then call `inventory` or `block`.
The bridge speaks JSON-RPC over stdio. For clients that take a command line,
`.\tools\offline\agent.cmd --session lab mcp` starts the same bridge. Disconnect
the client and run `& $agent --session lab stop` when finished. See
[agent control](../../docs/agent-control.md) for the underlying protocol.

## Optional Wasm test

`verify --wasm` expects the [view-center fixture](../../tests/view-center-mod).
For any other Wasm mod use `start --mod`. Both need `horizon-wasm-std.wasm`
beside the game. The packager can install missing toolchain components and
fetch dependencies at build time, so do this preparation while connected.

If you already have `view_center_fixture.hmod` and the matching Wasm standard
library, set `$fixture` to that archive's absolute path and skip to the test.
Otherwise, use the same PowerShell session as [Inspect an archive](#inspect-an-archive)
for `$bin` and `$pack`. Keep the fixture under the checkout's `target` directory
so its relative dependency on the mod API resolves correctly. The first build
can take several minutes.

Install the pinned toolchain and components once. Skip this step if they are
already installed.

```powershell
$rust = (Get-Content .\tools\ci\rust-version -Raw).Trim()
rustup toolchain install $rust --profile minimal --component rust-src --target wasm32-unknown-unknown --no-self-update
if ($LASTEXITCODE -ne 0) { throw 'Wasm toolchain setup failed' }
```

Build the fixture. With the dependencies cached you can set
`$env:CARGO_NET_OFFLINE = 'true'` in this shell before building.

```powershell
$std = Join-Path $bin 'horizon-wasm-std.wasm'
if (!(Test-Path -LiteralPath $std -PathType Leaf)) {
    & $pack wasm-std $std
    if ($LASTEXITCODE -ne 0) { throw 'Wasm standard library build failed' }
}
New-Item -ItemType Directory -Force .\target | Out-Null
$work = Join-Path $PWD ('target\view-center-' + [guid]::NewGuid().ToString('N'))
Copy-Item -Recurse .\tests\view-center-mod $work -ErrorAction Stop
Push-Location $work -ErrorAction Stop
try {
    & $pack horizon-mod build --wasm
    if ($LASTEXITCODE -ne 0) { throw 'Wasm fixture build failed' }
} finally {
    Pop-Location
}
$fixture = Join-Path $work 'target\horizon-mod\view_center_fixture.hmod'
```

Run the test offline.

```powershell
.\tools\offline\agent.cmd verify --wasm $fixture
if ($LASTEXITCODE -ne 0) { throw 'Wasm verification failed' }
```

The test sends two chat commands and waits for the fixture to report the
current chunk coordinates and then `view centre off`.

## Check network isolation separately

Regular `start` and `verify` use offline game settings. They do **not** sandbox
the process. To run the sample with Windows network restrictions, use a local
NTFS test directory with room for a temporary copy of the binaries and resources.

```powershell
.\tools\offline\agent.cmd verify --appcontainer
if ($LASTEXITCODE -ne 0) { throw 'Network isolation check failed' }
```

To include the optional Wasm fixture in the same isolation check, use this command.

```powershell
.\tools\offline\agent.cmd verify --appcontainer --wasm $fixture
if ($LASTEXITCODE -ne 0) { throw 'Wasm isolation check failed' }
```

This creates a temporary Windows AppContainer, checks its process tokens for
zero capabilities and tests that a connection to a listener on the host is
blocked. The packager, game and controller run inside the same container. A pass
reports `capabilities: 0`, `outside_loopback_connect` of `timeout` or `10013`, the
in-world results, LAN refusal and `game_exit: 0`. This mode returns the report
directly on stdout and removes its scratch copy and temporary profile. It makes
no firewall changes. Run normal `verify` as well for MCP and save/reload coverage.
