# Reviewing Camp Atlas

## Beta 17 file review

On December 22, 2026, Nexus Mods quarantined the unsigned Windows installer for review. The [Nexus Files tab](https://www.nexusmods.com/baldursgate3/mods/28033?tab=files) shows the current download status. Nexus has not identified which check triggered the quarantine.

The [VirusTotal report for the original file](https://www.virustotal.com/gui/file/496d9248cac39343a1a2a91e7dcec9032b095e48e9434ce76398f0efd799f7ff) has changed since submission.

| Scan observed | Detections | Engines reporting a detection |
| --- | --- | --- |
| December 22, 2026 | 2 of 69 | SecureAge and Symantec |
| December 24, 2026 at 13:31 UTC | 4 of 70 | CrowdStrike Falcon, Palo Alto Networks, SecureAge and Symantec |
| December 26, 2026 at 06:19 UTC | 3 of 68 | CrowdStrike Falcon, Palo Alto Networks and SecureAge |
| December 30, 2026 at 04:37 UTC | 2 of 67 | CrowdStrike Falcon and SecureAge |
| December 31, 2026 at 05:14 UTC | 2 of 69 | CrowdStrike Falcon and SecureAge |
| December 31, 2026 at 13:59 UTC | 1 of 62 | CrowdStrike Falcon |

All scans cover the same installer. The number of engines varies by scan. In the 13:59 UTC report, SecureAge, Palo Alto Networks and Symantec each returned **Undetected**. CrowdStrike Falcon still flagged the file. Nexus Mods reviews the download separately.

The [source and build instructions](BUILDING.md#reviewing-the-windows-setup-program) cover the application package, desktop launcher and setup program. You can inspect the original upload without running it.

The original upload was 675,328 bytes. Its SHA-256 is `496d9248cac39343a1a2a91e7dcec9032b095e48e9434ce76398f0efd799f7ff`. A matching hash establishes which file you have. It does not establish safety. Leave antivirus and Windows protections enabled.

## What setup does

1. The [Windows front end](companion/installer/Setup.cs) runs as the current user. It checks the game and profile, verifies and unpacks the embedded application ZIP, and starts [Windows PowerShell](companion/beta/Run-CampAtlas.ps1) for preparation. If no execution policy is defined at any scope, setup and map launch set RemoteSigned for that process only.
2. [Tool preparation](companion/beta/Prepare-Tools.ps1) uses local prerequisites where supported. Missing packages are retrieved over HTTPS. These are the inputs the stock Windows setup can request, including alternatives and optional downloads.
3. [Game integration](companion/beta/install_game.py) checks the exporter and the existing Script Extender loader. It backs up affected game settings, adds the exporter PAK and updates the Public profile’s mod order. A matching mod manager order may be updated as well. It preserves a different order. An unknown loader stops setup.
4. If the loader is missing, setup checks Norbyte’s archive and the contained DWrite.dll separately. Writing that DLL to a protected game folder can require a Windows permission prompt. The updater has its own update behavior when BG3 starts. A pinned updater does not pin future updates.
5. The [campaign importer](companion/saved) reads local saves. The [artwork tools](companion/assets) and [atlas builder](companion/atlas) read game files. The standard locations are `%LOCALAPPDATA%\Programs\Camp Atlas` for the launcher and versions, and `%LOCALAPPDATA%\CampAtlas` for tools, prepared data, settings, backups and setup logs. Setup also creates Start menu shortcuts.

## Publisher downloads

| Component | Why it is used | Check |
| --- | --- | --- |
| [Python 3.13.17](https://www.python.org/downloads/release/python-31317/) and [Pillow 13.0.0](https://pypi.org/project/pillow/13.0.0/) | Serve the local viewer and process art | SHA-256 for the embedded runtime and wheel. The alternative pip path uses [pinned wheels](companion/beta/requirements-x64.txt). |
| [LSLib 1.20.4](https://github.com/Norbyte/lslib/releases/tag/v1.20.4) | Read BG3 data | [18 file hashes](companion/beta/lslib-1.20.4-sha256.json), plus the archive digest for whole downloads. |
| [.NET 10.0.15](https://dotnet.microsoft.com/en-us/download/dotnet/10.0) | Run the game data helper | [Bundle, cabinet and member hashes](companion/beta/dotnet-10.0.15-files.json). The ZIP fallback has its own SHA-512. |
| [BG3 Script Extender updater v33](https://github.com/Norbyte/bg3se/releases/tag/v33) | Load the exporter in BG3 | [ZIP and DLL SHA-256 values](companion/beta/install_game.py). Supported existing loaders are retained. |
| [Microsoft Visual C++ v14 x64](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) | Native tooling on PCs missing the runtime | SHA-256 and Microsoft Authenticode signature. The Microsoft installer has its own prompts. |

The [LSLib reader](companion/beta/download_lslib.py) and [.NET loader](companion/beta/DotNet-Runtime.ps1) can request ranges from publisher files to reduce transfer size. The application checks the required contents before using them. No runtime downloads or game files are bundled with this source tree.

## Sharing a screen

A local viewer uses the loopback interface. Using an attached monitor does not require a network listener. The optional [sharing launcher](companion/Start-Tablet.ps1) checks the chosen adapter, network and Windows firewall scope. Starting sharing can require permission for a scoped firewall rule. Previously enabled sharing can resume on a matching network.

The default shared screen uses **unencrypted local HTTP**. Other reachable devices can view the shared campaign. Use it only on a trusted network. To review requests, turn off **Let devices join without approval** in the PC settings. The direct link and QR code can still admit a device without a prompt. Treat them like access credentials. Choose **Stop sharing** when finished.

Camp Atlas has no usage analytics. Shared screens receive character details and map data directly from the PC. A viewer can see information about other party members. Do not expose the viewer to the internet or post a QR code publicly.

## Reporting a concern

For a security or privacy concern, send a private message to [the author on Nexus Mods](https://www.nexusmods.com/baldursgate3/users/269463466). Include the version, the behavior you observed and the smallest steps needed to reproduce it. For a scan warning, include the file hash and a link to the report. Omit credentials, game saves, device addresses and personal logs.
