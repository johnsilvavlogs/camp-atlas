# Verifying Beta 17

The original release is `0.1.0-beta.17`, Nexus mod **28033**, file **139444**. This is a source snapshot. No game installation, save, GitHub account or Camp Atlas installation is needed for the checks below.

## 1. Check the source

From the repository root, with Python 3.13 or a compatible interpreter, run

```powershell
python -B scripts/verify_release.py
```

This compares the 101 release inputs with [the manifest](release/beta-17.json). Text CRLF and LF are treated alike. The manifest covers the shipped application, installer and build inputs. It excludes test fixtures, contributor documentation and the verification scripts themselves. The manifest is published by the project. You can compare the installer digest independently with the [report linked by Nexus](https://www.virustotal.com/gui/file/496d9248cac39343a1a2a91e7dcec9032b095e48e9434ce76398f0efd799f7ff).

If you already have the original installer, pass its path to the same script. The verifier reads the EXE as data. It checks the original size and hash first, then the embedded ZIP and the 81 files in its manifest. It never launches the installer.

```powershell
python -B scripts/verify_release.py --installer "C:\path\to\CampAtlasSetup-0.1.0-beta.17.exe"
```

| Artifact | Expected SHA-256 |
| --- | --- |
| Original unsigned EXE | `496d9248cac39343a1a2a91e7dcec9032b095e48e9434ce76398f0efd799f7ff` |
| Application ZIP | `f9c6824d50070044fadbf4fa5b632843029e68bea3b7ee0da5ef1443cb6b13e9` |
| Game data helper | `e4a2fb12d9360e1c57b1a430cc4af0e3e4410fe4fff9fc3e960eccebacbcdf81` |
| Exporter PAK | `2eba8a70636850d36dc4e32dfb079dd50050c20403a3d660a2de6b86c7db4a1c` |

## 2. Reproduce the application package

The reference build uses Windows x64, CPython 3.13.14 with zlib 1.3.1, the [.NET 10.0.303 SDK](https://dotnet.microsoft.com/en-us/download/dotnet/10.0) and [LSLib 1.20.4](https://github.com/Norbyte/lslib/releases/tag/v1.20.4). Extract the official ExportTool archive and point the command at its `Packed\Tools` directory. Use a clean checkout with the specified SDK active. Review code before building it.

```powershell
dotnet --version
python -B scripts/rebuild_payload.py --lslib "C:\path\to\Packed\Tools" --prepare-tests
```

The [rebuild script](scripts/rebuild_payload.py) checks all 18 required LSLib files, builds the native helper from C#, packs the nine exporter source files with Divine and invokes the original [application packager](companion/beta/build_bundle.py). It compares the regenerated DLL, PAK, ZIP and every packaged file with the release. It operates in a temporary directory. The optional `--prepare-tests` keeps the verified DLL and PAK at the two ignored paths used by the tests. It refuses to replace different files.

### Reviewing the Windows setup program

The ZIP contains the app. The Windows setup program also has its own code and a separate desktop launcher. A ZIP comparison alone does not check either one.

For a static review, start with the [installer entry point](companion/installer/Setup.cs), [setup prompts](companion/installer/SetupWindow.cs), [desktop launcher](companion/installer/DesktopLauncher.cs) and [map startup](companion/installer/MapLaunch.cs). The [build script](companion/installer/build.py) shows the compiler arguments, both manifests and the three embedded resources. [Setup behavior and network access](SECURITY.md) lists the game changes and publisher downloads.

**Optional full build for reviewers.** The final build step runs the newly compiled EXE with `/verify`. It checks the packaged files and launcher header and exits before installation. This still executes code. For a read-only inspection of a submitted file, use step 1 instead. Use an isolated Windows development environment for the full build and leave Windows protections enabled.

Start from the [Beta 17 tag](https://github.com/johnsilvavlogs/camp-atlas/tree/v0.1.0-beta.17). Complete step 2 with `--prepare-tests` so the helper DLL and exporter PAK are available. Windows PowerShell and the x64 .NET Framework compiler are required in addition to the .NET SDK. From the checkout root, run the following in PowerShell.

```powershell
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw 'Missing .NET Framework x64 compiler.' }
$out = Join-Path $PWD 'build\CampAtlasSetup-0.1.0-beta.17.exe'
if (Test-Path -LiteralPath $out) { throw 'Use a clean checkout with an empty build folder.' }
python -B companion/installer/build.py --version 0.1.0-beta.17 --output $out
if ($LASTEXITCODE) { throw 'Setup build or verification failed.' }
Get-FileHash -LiteralPath $out -Algorithm SHA256
```

The reference application ZIP is 534,218 bytes. Compare it with the hash in step 1. The outer EXE also includes compiler timestamps and generated identifiers, so its whole-file digest can vary between builds. Use `--installer` only for the original upload. A local build is separate from the file Nexus is reviewing.

## 3. Run the tests

Run these from the repository root after `--prepare-tests`. The Python suites use Pillow. The JavaScript tests use Node.js 24’s built-in test runner. The PowerShell tests substitute fixtures for network responses and the Visual C++ installer. Use a Windows development environment where running the checked-in scripts is permitted.

```powershell
foreach ($suite in 'scripts', 'companion', 'companion/assets', 'companion/atlas', 'companion/beta', 'companion/saved') {
    python -B -m unittest discover -s $suite
    if ($LASTEXITCODE) { throw "Failed in $suite" }
}
node --test (Get-ChildItem companion -File -Filter 'test_*.mjs').FullName
powershell.exe -NoProfile -NonInteractive -File companion/beta/test_dotnet_runtime_transport.ps1
powershell.exe -NoProfile -NonInteractive -File companion/beta/test_visual_cpp_runtime.ps1
```

The full .NET extraction test is optional. To include it, put the original Microsoft .NET 10.0.15 x64 runtime EXE and ZIP in a disposable directory and set `CAMP_ATLAS_DOTNET_TEST_ARTIFACTS` to that directory. The test extracts both forms, checks the resulting files and verifies rejection of altered data. It leaves test output in that directory.

### In-game exporter

The [Lua scenarios](companion/game/tests) use simulated game state. Each runs in a new Lua 5.4 process. Set the interpreter path if your command is called something other than `lua`.

```powershell
$src = 'companion/game/source/Mods/BG3CompanionExporter/ScriptExtender/Lua'
$cases = [ordered]@{
    directory_lease = @("$src/SnapshotFreshness.lua")
    exporter_schedule = @("$src/BootstrapServer.lua")
    large_spellbook = @("$src/PartyDetails.lua")
    party_stat_metadata = @($src)
    player_focus = @("$src/BootstrapServer.lua", "$src/SnapshotFreshness.lua")
    power_saver = @("$src/BootstrapServer.lua", "$src/SnapshotFreshness.lua")
    repertoire_freshness = @("$src/Repertoire.lua")
    snapshot_freshness = @("$src/SnapshotFreshness.lua")
    waypoints = @("$src/Waypoints.lua")
}
foreach ($case in $cases.Keys) {
    $inputs = $cases[$case]
    lua "companion/game/tests/$case.lua" @inputs
    if ($LASTEXITCODE) { throw "Failed in $case" }
}
```

A successful check verifies a specific comparison or test case. It cannot replace an independent code review, antivirus assessment or in-game acceptance test.
