# Optional Windows performance check

Measure how Camp Atlas affects frame pacing on the game PC. Python 3.10 or newer compares two local captures and prints aggregate numbers. For frame capture, use the standalone `PresentMon-2.3.1-x64.exe` with the options below. File size measurement needs only Python. [Official PresentMon console release and options](https://github.com/GameTechDev/PresentMon/blob/v2.3.1/README-ConsoleApplication.md)

## Capture the same gameplay twice

1. Use a disposable test save that loads in both conditions. For full Camp Atlas overhead, capture with the exporter disabled in the test load order and Atlas closed, then with the exporter enabled and one Atlas viewer showing **Live**. For a build comparison, run both builds with the same exporter and viewer configuration except for the build being tested. Record which comparison you made. Leave your regular campaign save untouched.
2. Use the same PC, save, renderer, display mode, resolution, graphics settings, frame cap, background apps, and route. Disable driver or game frame generation in both runs. Warm up after each load, then start from the same spot and repeat the same gameplay for 30 seconds. Keep BG3 in focus throughout each recording.
3. In PowerShell in the Camp Atlas folder, set the executable path and choose two unused output filenames. Run the first command under the baseline condition. Return focus to BG3 within the eight-second delay. When the recording ends, repeat under the candidate condition using the second command. For Vulkan, change `$game` to `bg3.exe` in both runs.

```powershell
$presentMon = 'C:\path\to\PresentMon-2.3.1-x64.exe'
$game = 'bg3_dx11.exe'
$captureOptions = @('--process_name', $game, '--v1_metrics', '--no_track_input', '--no_track_gpu', '--no_console_stats', '--delay', '8', '--timed', '30', '--terminate_after_timed')
& $presentMon @captureOptions --output_file baseline.csv
# Run this after changing to the candidate condition.
& $presentMon @captureOptions --output_file candidate.csv
python .\companion\beta\measure.py frames --baseline baseline.csv --candidate candidate.csv --seconds 30
```

Keep the CSVs as recorded, with display tracking and dropped presents included. Rerun any capture that reports event loss, ends early, includes a loading screen or alt-tab, or fails validation. Repeat the pair in the opposite order to see whether the result is larger than run-to-run variation.

The check uses the BG3 swap chain with at least 95% of that process’s presents and checks that its display mode stayed consistent across runs. Present timestamps must match the reported intervals. Captures need at least 120 intervals and must agree with the requested duration and each other to within one second or 5%, whichever is greater. PresentMon can group Vulkan presents under a zero swap-chain address, which limits how confidently one stream can be identified if more than one surface is active. [PresentMon performance data source](https://github.com/GameTechDev/PresentMon/blob/v2.3.1/PresentMon/CsvOutput.cpp)

## Read the numbers

- `mean_ms` and `p50_ms` describe typical time between game presents. `p95_ms` and `p99_ms` capture slower frames and help show stutter. Lower values are better. The deltas are candidate minus baseline. `presents_per_second` is the observed rate of game presents.
- `display_drops` counts presents recorded by the tool that did not reach the screen. Those rows still contribute to the present interval statistics. Missing CSV rows are checked separately. CSV data alone cannot prove that Windows captured every event or that the test routes and settings matched.
- A GPU limit, frame cap, or vertical sync can hide changes in CPU cost. To test impact on CPU-limited play, repeat the matched pair in a scene separately verified to be CPU-limited. Frame results measure present timing in the tested scene. A 100× reduction in one operation would require timing that operation directly.

## Compare exporter writes during play

Run `writes` for the same duration and route in both the legacy and compact configurations. Let the game and the Atlas live view warm up before each observation. From PowerShell in the Camp Atlas folder, use a new report name for each run. `--pid` is optional. With it, enter the PID of the already running BG3 process from Task Manager’s **Details** tab. Omit `--output` to print the report.

```powershell
$bg3ProcessId = Read-Host 'Enter the BG3 process ID'
python .\companion\beta\measure.py writes --seconds 30 --pid $bg3ProcessId --output compact-writes.json
```

- `exporter_total` combines observed full snapshots and compact receipts. Compare `observed_bytes_per_second` across runs. `host_lease` covers the server’s capability lease and `host_reseed` covers its requests to rewrite a full snapshot. Host writes have separate counts.
- The sampler uses metadata from the five full files below, the three `*.freshness.json` receipts, and up to four host files. It samples approximately every 50 ms and counts a changed, nonempty file after two consecutive samples agree on its size, modification time, and file identity. It adds the full length of each observed publication, including replacements. Existing files at the start serve as the baseline. `max_sample_gap_ms`, `metadata_errors`, and `unconfirmed_file_changes` help judge the observation. `observer_cpu_seconds` shows how much CPU time the sampler used.
- Publication counts and rates are estimates. Multiple writes between samples can appear as one. A stalled partial write can appear stable. A large sample gap makes missed writes more likely. The reported lengths describe the payloads, with disk allocation and physical device traffic outside this measurement.
- The optional `bg3_process` section reports the Windows process-wide write bytes, write operations, and CPU seconds that accumulated during the window. These counters cover the entire game process, including unrelated work. They have no attribution to individual files or to the exporter. [Windows process I/O counters](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getprocessiocounters) · [Windows process CPU counters](https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)

## Check the exporter’s output size

With Atlas live, run this on the host from the Camp Atlas folder. Use `--export-dir` only if the five exporter outputs are in a non-default folder.

```powershell
python .\companion\beta\measure.py footprint
```

`logical_bytes` adds the current file lengths of `state.json`, `details.json`, `relations.json`, `repertoire.json`, and `inventory-ui.json` at the time each is checked. `present_files` shows how many exist. Missing files, leftover files from older sessions, and a write in progress can affect comparisons. This is a metadata snapshot of the file lengths at that moment.

The tool prints numeric summaries locally. Share only the summary and test conditions you choose to disclose. Keep raw CSVs and exporter files on your PC.

## What changed in Beta 13

Visible maps check for movement up to four times a second. The browser moves the camera and party markers between confirmed positions. The exporter still samples at the same rate. Hidden pages pause polling. A saved map checks less often and resumes when the browser becomes visible again.

A Windows Chrome replay used the same eight-member party, native map and eight seconds of movement per view at 1440 × 900. The counts below are from one paired run.

| Observation | Beta 12 | Beta 13 |
| --- | ---: | ---: |
| Full-screen map status replies | 18 | 32 |
| Standard map status replies | 17 | 32 |
| Standard map layout passes | 34 | 31 |
| Standard map document changes | 539 | 282 |
| Character sheet document changes | 258 | 36 |

The full-screen map required zero layout passes during movement in both versions. Neither run had a browser animation callback gap over 40 ms. A separate four-screen replay with four sheets open used 49 JSON encodes instead of 88 and 42 gzip compressions instead of 76. Unchanged checks can return an empty response. These replays measure browser and server behavior with previously captured frames. They do not measure BG3 frame rate.

During a test update that moved unchanged preparation tools to a new version folder, rebuilding the Nautiloid and base artwork took 28.85 seconds on Beta 12. Reusing verified output took 0.64 seconds on Beta 13. All 224 files had matching hashes. A first installation or a change to the inputs still needs to prepare the files.

## Windows beta reference run

On a Ryzen 9 7950X system with a Radeon RX 6700 XT, BG3 ran at 1920 × 1080 in Vulkan with a 34 FPS limit. Both launches loaded a copy of the same eight-character save, with the same camera, party positions, other mods, and graphics settings. The off launch used an inert exporter with the same mod identity. The on launch used the beta exporter and one local browser displaying the native map.

| Stationary gameplay, two 30-second captures per condition | Companion off | Beta map live |
| --- | --- | --- |
| Game frames presented per second | 34.00, 34.00 | 34.00, 34.00 |
| 95th-percentile frame interval | 30.18, 30.22 ms | 30.14, 30.20 ms |
| 99th-percentile frame interval | 30.87, 31.50 ms | 30.96, 31.24 ms |
| Reported display drops | 0, 0 | 0, 0 |

A separate pair of 30-second observations compared full and compact exports in the same running, stationary game. The exporter published approximately 442 kB/s with full snapshots and 1.06 kB/s with compact updates. Windows measured about 458 kB/s and 4.07 kB/s of writes for the entire game process, respectively. The file sampler left one change unconfirmed in the full-snapshot window. A controlled ten-minute replay, including initial full snapshots, periodic checkpoints, lease renewals, and two repair requests, wrote 442.84 MB and 2.80 MB respectively. A mixed replay with movement, inventory and spell changes wrote 35.78 MB and 3.75 MB.

These measurements describe the tested workloads. Uncapped frame rate, combat, other hardware, and physical storage writes can differ.
