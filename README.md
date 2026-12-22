# <img src="companion/web/camp-atlas.png" alt="" width="42" align="center"> Camp Atlas

**A second screen for Baldur’s Gate 3 on Windows.** Keep the game on your monitor or TV and follow your party from a browser on a phone, tablet or another monitor.

I built this because we play split-screen on the TV. Every time one of us went through a door or down a floor, we’d end up asking “Where did you go?” With Camp Atlas, each of us can keep a map open and follow our own side of the party.

[See the screenshots](https://www.nexusmods.com/baldursgate3/mods/28033?tab=images) · [Check the Nexus file status](https://www.nexusmods.com/baldursgate3/mods/28033?tab=files) · [Review the installer](SECURITY.md) · [Verify the source](BUILDING.md)

## While you play

| What you want to know | Where to look |
| --- | --- |
| Where did my companion go? | Select their portrait to find them, even on another supported floor. Use **Follow** to return to your player. |
| Who needs healing? | **Party** (`P`) shows hit points, camp members and summons grouped under their owners. |
| Which objective is at this pin? | **Legend** (`J`) lists nearby landmarks, discovered waypoints and the objectives sharing a marker. Fast travel stays in the game. |
| Who’s carrying that ring? | **Inventory** (`I`) lets you switch characters, search bags and inspect item effects. |
| What can I cast? | **Spellbook** (`K`) separates prepared spells from other choices when the game provides that information. |

You can tap the same controls on a touchscreen. Each screen keeps its own selection. In split-screen, choose **Party → Choose your player** on each device.

## What runs where

The Windows PC reads the map art from your own BG3 installation. A small in-game exporter sends position and party updates to local files. The viewer combines them with information from a matching save and serves the result to your browser. Quest objectives and some exploration details depend on that saved snapshot. Unsupported interiors and modded items can have gaps.

- **Another monitor on the same PC** — Choose **Screens → Open another window**. Leave network sharing off.
- **A phone or tablet** — On a trusted network, choose **Screens → Start sharing** on the PC. Scan the QR code or open the displayed address and tap **Connect**. No mobile app or Camp Atlas account is required.

Normal sharing uses unencrypted HTTP. By default, anyone who can reach the shared address can join. You can require approval in Settings. A private link or QR code grants direct access, so keep it private. **Stop sharing** closes network access. [Read about network access and local data](SECURITY.md#sharing-a-screen).

## Beta 17

This repository contains the source for version **0.1.0-beta.17**. There are no installers here. The original unsigned Windows installer is under review on Nexus Mods. Check the [Files tab](https://www.nexusmods.com/baldursgate3/mods/28033?tab=files) for the current decision.

Installing changes your BG3 mod order and can add Script Extender. Back up your saves and mod order first. Once installed, the companion is read-only during play. [Player guide](companion/beta/READ%20ME.txt) · [Setup and verification details](SECURITY.md)

## For reviewers and contributors

Start with [the source and build checks](BUILDING.md). You can verify the recorded files with Python alone. Rebuilding the application package requires Windows build tools, with no need to install BG3 or load a save.

| Component | Entry point |
| --- | --- |
| Windows setup and launcher | [Setup.cs](companion/installer/Setup.cs) · [MapLaunch.cs](companion/installer/MapLaunch.cs) |
| Prerequisites and game changes | [Prepare-Tools.ps1](companion/beta/Prepare-Tools.ps1) · [install_game.py](companion/beta/install_game.py) |
| In-game exporter | [BootstrapServer.lua](companion/game/source/Mods/BG3CompanionExporter/ScriptExtender/Lua/BootstrapServer.lua) |
| Map, equipment and party data | [atlas](companion/atlas) · [assets](companion/assets) · [server.py](companion/server.py) |
| Browser interface and screen access | [web](companion/web) · [screen_control.py](companion/screen_control.py) · [tablet.py](companion/tablet.py) |

For a bug report, include the app version, browser, area and whether the screen said **Live**, **Last seen** or **Saved game**. Keep save files, network addresses, QR codes and pairing links out of public issues.

[MIT license](LICENSE) · [Credits and third-party notices](THIRD_PARTY.md)
