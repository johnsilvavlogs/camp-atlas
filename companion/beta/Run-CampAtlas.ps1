[CmdletBinding()]
param(
    [ValidateSet('Install','Setup','Play','Share','Check')][string]$Mode = 'Play',
    [string]$GameData, [string]$DataDirectory, [string]$Save, [string]$ReadyFile,
    [string]$PythonPath, [string]$LSLibPath, [string]$PowerShellPath, [string]$Wheelhouse,
    [string[]]$Region, [switch]$AllMaps, [switch]$Offline,
    [switch]$CurrentGame, [switch]$SavedCampaign, [switch]$NoOpen,
    [ValidateRange(1,65535)][int]$Port = 48743,
    [switch]$AutoPort
)
$ErrorActionPreference = 'Stop'
if ($Mode -eq 'Install') {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
}
# Each launcher and its child processes use the interpreter and libraries selected for this app.
$env:PYTHONHOME = $null
$env:PYTHONPATH = $null
$env:PYTHONNOUSERSITE = '1'
# A Windows PowerShell launcher started in a PowerShell 7 terminal can inherit
# incompatible modules. Only this launch process needs the system module set.
if ($PSVersionTable.PSEdition -eq 'Desktop') {
    $env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
}
$app = Split-Path -Parent $PSScriptRoot
$userDir = if ($env:CAMP_ATLAS_CONFIG_DIR) { [IO.Path]::GetFullPath($env:CAMP_ATLAS_CONFIG_DIR) } else {
    Join-Path $env:LOCALAPPDATA 'CampAtlas'
}
$settingsFile = Join-Path $userDir 'beta-settings.json'

try {
    $settings = $null
    if (Test-Path -LiteralPath $settingsFile -PathType Leaf) {
        $settings = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($settings.version -ne 1) { throw 'Unknown local settings version. Choose a new data folder with Setup Camp Atlas.cmd.' }
    }
    if ($Mode -in 'Install','Setup','Check') {
        if ($Mode -eq 'Install') {
            $profileFile = Join-Path $env:LOCALAPPDATA "Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\modsettings.lsx"
            if (!(Test-Path -LiteralPath $profileFile -PathType Leaf)) {
                throw "Start Baldur's Gate 3 once and reach its main menu. Quit normally and retry setup so Camp Atlas can use the profile created by the game."
            }
            if (Get-Process -Name bg3,bg3_dx11,BG3ModManager -ErrorAction SilentlyContinue) {
                $order = [xml]([IO.File]::ReadAllText($profileFile))
                $active = @($order.SelectNodes("//node[@id='ModuleShortDesc']/attribute[@id='UUID']") |
                    Where-Object { $_.GetAttribute('value') -eq '8740760b-3d14-41cb-ac9d-e39827312168' })
                if (!$active.Count) { throw 'Close BG3 and save and close BG3 Mod Manager before activating the exporter. Then retry setup.' }
            }
        }
        if (!$DataDirectory) { $DataDirectory = if ($settings) { $settings.dataDir } else { $userDir } }
        $DataDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDirectory)
        $toolArgs = @{ ToolsDirectory = (Join-Path $DataDirectory 'tools'); Offline = $Offline.IsPresent; CheckOnly = ($Mode -eq 'Check') }
        if ($Mode -eq 'Install') {
            $toolArgs.ManagedRuntimes = $true
            # Complete any pending migration before import. Each finished runtime has its own receipt.
            $toolArgs.OptimizeExistingRuntimeStorage = $true
        }
        elseif ($settings.dotnetRoot -and (Test-Path -LiteralPath $settings.dotnetRoot -PathType Container)) {
            $env:DOTNET_ROOT_X64 = $settings.dotnetRoot
            $env:DOTNET_ROOT = $settings.dotnetRoot
        }
        if ($PythonPath) { $toolArgs.PythonPath = $PythonPath }
        elseif ($Mode -ne 'Install' -and $settings -and (Test-Path -LiteralPath $settings.python -PathType Leaf)) { $toolArgs.PythonPath = $settings.python }
        if ($LSLibPath) { $toolArgs.LSLibPath = $LSLibPath }
        elseif ($Mode -ne 'Install' -and $settings -and (Test-Path -LiteralPath $settings.lslib -PathType Container)) { $toolArgs.LSLibPath = $settings.lslib }
        if ($Wheelhouse) { $toolArgs.Wheelhouse = $Wheelhouse }
        Write-Host 'Checking Windows game tools...'
        $output = & (Join-Path $PSScriptRoot 'Prepare-Tools.ps1') @toolArgs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $tools = ($output -join [Environment]::NewLine) | ConvertFrom-Json
        $env:DOTNET_ROLL_FORWARD = $tools.rollForward
        $prepare = @('-B','-Xutf8',(Join-Path $PSScriptRoot 'setup.py'),'--settings',$settingsFile,'--data-dir',$DataDirectory,
            '--lslib',$tools.lslib,'--divine',$tools.divine)
        if ($tools.dotnetRoot) {
            $env:DOTNET_ROOT_X64 = $tools.dotnetRoot
            $env:DOTNET_ROOT = $tools.dotnetRoot
            $prepare += @('--dotnet-root',$tools.dotnetRoot)
        }
        if (!$GameData -and $settings.gameData -and
            (Test-Path -LiteralPath (Join-Path $settings.gameData 'Gustav.pak') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $settings.gameData 'VirtualTextures.pak') -PathType Leaf)) {
            $GameData = $settings.gameData
        }
        if ($GameData) { $prepare += @('--game-data',$GameData) }
        if ($Save) { $prepare += @('--save',$Save) }
        foreach ($area in $Region) { $prepare += @('--region',$area) }
        if ($AllMaps) { $prepare += '--all-maps' }
        if ($Mode -eq 'Check') { $prepare += '--check' }
        if ($Mode -eq 'Install') { $prepare += '--install-game' }
        if ($Offline) { $prepare += '--offline' }
        $env:PYTHONUTF8 = '1'
        & $tools.python @prepare
        exit $LASTEXITCODE
    }

    if (!$settings) { throw 'Run Setup Camp Atlas.cmd first. It prepares your own game and save.' }
    if (!(Test-Path -LiteralPath $settings.python -PathType Leaf)) { throw 'The configured Python installation moved. Run Setup Camp Atlas.cmd again.' }
    if ($CurrentGame -and $SavedCampaign) { throw 'Choose either CurrentGame or SavedCampaign.' }
    $env:CAMP_ATLAS_DATA_DIR = $settings.dataDir
    $env:CAMP_ATLAS_ASSETS = $settings.assetDir
    $env:CAMP_ATLAS_ATLAS = Join-Path $settings.dataDir 'atlas'
    $env:CAMP_ATLAS_GAME_DATA = $settings.gameData
    $env:CAMP_ATLAS_LSLIB = $settings.lslib
    $env:DOTNET_ROLL_FORWARD = $settings.rollForward
    if ($settings.dotnetRoot) {
        $env:DOTNET_ROOT_X64 = $settings.dotnetRoot
        $env:DOTNET_ROOT = $settings.dotnetRoot
    }
    $env:PYTHONUTF8 = '1'
    $named = $settings.campaign -and !$CurrentGame -and ($SavedCampaign -or !$settings.currentGameFirst)
    if ($named) {
        $env:CAMP_ATLAS_PROFILES = $settings.profiles
        $env:CAMP_ATLAS_SNAPSHOT = $settings.snapshot
        $env:CAMP_ATLAS_ACTIVE_CAMPAIGN = $settings.campaign
        if (!(Test-Path -LiteralPath $settings.snapshot -PathType Leaf) -or !(Test-Path -LiteralPath $settings.profiles -PathType Leaf)) {
            throw 'The selected campaign cache is missing. Run Setup Camp Atlas.cmd to prepare it again.'
        }
    } else {
        $env:CAMP_ATLAS_PROFILES = $null
        $env:CAMP_ATLAS_ACTIVE_CAMPAIGN = $null
        $env:CAMP_ATLAS_SNAPSHOT = Join-Path $settings.dataDir 'current-game\snapshot.json'
    }
    if ($Mode -eq 'Share') {
        $env:CAMP_ATLAS_CONFIG_DIR = $userDir
        $share = @{ PythonPath = $settings.python; Background = $true; OpenAdmin = $true }
        if ($named) { $share.Campaign = $settings.campaign }
        & (Join-Path $app 'Start-Tablet.ps1') @share
        $result = $LASTEXITCODE
        if ($result -in 1, 2 -and !$env:CAMP_ATLAS_NONINTERACTIVE) {
            Add-Type -AssemblyName System.Windows.Forms
            [Windows.Forms.MessageBox]::Show('Open Camp Atlas and select Screens to check your network and start sharing.', 'Camp Atlas') | Out-Null
        }
        exit $result
    } else {
        $serve = @('-B','-Xutf8',(Join-Path $app 'server.py'),'--view','atlas','--port',$Port)
        if ($AutoPort -or !$PSBoundParameters.ContainsKey('Port')) {
            $env:CAMP_ATLAS_CONFIG_DIR = $userDir
            $serve += '--auto-port'
        }
        if ($ReadyFile) { $serve += @('--ready-file',$ReadyFile) }
        if (!$NoOpen) { $serve += '--open' }
        if ($named) { $serve += @('--campaign',$settings.campaign) }
        & $settings.python @serve
    }
    exit $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine("Camp Atlas: $($_.Exception.Message)")
    exit 1
}
