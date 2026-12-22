[CmdletBinding()]
param(
    [int] $WaitForGamePid,
    [long] $ExpectedStartUtcTicks,
    [string] $ExpectedGameExecutable,
    [string] $Receipt,
    [string] $BackupRoot
)
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -eq 'Desktop') { $env:PSModulePath = Join-Path $PSHOME 'Modules' }
$supportedPriorHashes = @(
    '0A97F8DCFFC26CA7102BC52C3E1A1402A95E238D48779EB39AC3941CBCE7B67D'
    '36EFCCCC3D1E863B510F990C4547882ACEB2847496711467F73A6D620B03C7F6'
    'F96095483AE4767B1096DCE815BC1C412153488C90A2FB26788571C32C16DE6C'
    'B2D4AFE0B9F5D36287DF4E432A9C657001FBFF56A8EFF811C0685F62381F76F5'
    '0A71D276DD45C205924D3C8F7F51F45CFD1E9BFA731540DE3D9538B0C59BF0CE'
    '9423EBEF26BA7844161409A48B522EB4D6CFF9A2DA15D58B172D39C53A157E9A'
    '59740E5FD40D473C33889551F2B3581973D2B50E24F16B71B0FA91CBB2872FF4'
    'EB48489A2BF0E9AB14E9552A87006806066386A1B2DD45F49C78C6975909C572'
)
$releaseHash = '2EBA8A70636850D36DC4E32DFB079DD50050C20403A3D660A2DE6B86C7DB4A1C'
$source = Join-Path $PSScriptRoot 'BG3CompanionExporter.pak'
$target = Join-Path $env:LOCALAPPDATA "Larian Studios\Baldur's Gate 3\Mods\BG3CompanionExporter.pak"
$backup = $null
$owner = $null
$ownsUpdate = $false
$priorHash = $null
$observedHash = $null
$gameStartUtc = $null
$gameExecutable = $null

function Publish-File([string] $Pending, [string] $Destination) {
    if ([IO.File]::Exists($Destination)) {
        [IO.File]::Replace($Pending, $Destination, [NullString]::Value)
    } else {
        [IO.File]::Move($Pending, $Destination)
    }
}

function Publish-State([string] $State, [string] $Reason) {
    $result = [ordered]@{
        state = $State
        timeUtc = [DateTime]::UtcNow.ToString('o')
        watcherPid = $PID
        gamePid = $WaitForGamePid
        gameStartUtc = $gameStartUtc
        gameStartUtcTicks = $ExpectedStartUtcTicks
        gameExecutable = $gameExecutable
        source = $source
        installedPackage = $target
        previousHash = $priorHash
        releaseHash = $releaseHash
        observedInstalledHash = $observedHash
        backup = $backup
        reason = $Reason
    }
    if ($Receipt) {
        $receiptFile = [IO.Path]::GetFullPath($Receipt)
        $pending = $receiptFile + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
        [IO.File]::WriteAllText($pending, ($result | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
        Publish-File $pending $receiptFile
    }
    Write-Output $State
}

function Assert-Closed {
    if (@(Get-Process -Name bg3,bg3_dx11,BG3ModManager -ErrorAction SilentlyContinue).Count) {
        throw 'Update deferred. Close BG3 and BG3 Mod Manager normally before installing the package.'
    }
}

try {
    $targetKey = [Text.Encoding]::UTF8.GetBytes([IO.Path]::GetFullPath($target).ToUpperInvariant())
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $targetIdentity = [BitConverter]::ToString($sha.ComputeHash($targetKey)).Replace('-', '') }
    finally { $sha.Dispose() }
    $owner = [Threading.Mutex]::new($false, "Local\CampAtlasExporter-$targetIdentity")
    try {
        $ownsUpdate = $owner.WaitOne(0)
    } catch [Threading.AbandonedMutexException] {
        $ownsUpdate = $true
    }
    if (-not $ownsUpdate) { throw 'An exporter update already owns this package.' }
    if ((Get-FileHash -LiteralPath $source).Hash -ne $releaseHash) { throw 'Unexpected release package.' }
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'No prior exporter found. Use the Mod Manager installation instructions.' }
    $observedHash = (Get-FileHash -LiteralPath $target).Hash
    if ($observedHash -eq $releaseHash) { Publish-State 'already-installed'; exit 0 }
    if ($observedHash -notin $supportedPriorHashes) { throw 'Another exporter build is installed. It needs a manual comparison.' }
    $priorHash = $observedHash
    if ($WaitForGamePid) {
        if ($ExpectedStartUtcTicks -le 0 -or -not $ExpectedGameExecutable) {
            throw 'The game start time and executable are required when waiting for a game process.'
        }
        $gameStartUtc = [DateTime]::new($ExpectedStartUtcTicks, [DateTimeKind]::Utc).ToString('o')
        $gameExecutable = [IO.Path]::GetFullPath($ExpectedGameExecutable)
        $proc = Get-Process -Id $WaitForGamePid -ErrorAction SilentlyContinue
        if ($proc) {
            if ($proc.ProcessName -notin @('bg3','bg3_dx11') -or
                $proc.StartTime.ToUniversalTime().Ticks -ne $ExpectedStartUtcTicks -or
                $proc.Path -ne $gameExecutable) {
                throw 'The running game instance differs from the one selected for this update.'
            }
            Publish-State 'waiting-for-normal-game-exit'
            $proc.WaitForExit()
        }
    }
    Assert-Closed
    if ((Get-FileHash -LiteralPath $target).Hash -ne $priorHash -or (Get-FileHash -LiteralPath $source).Hash -ne $releaseHash) {
        throw 'The package changed while waiting.'
    }
    $repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    if (!$BackupRoot) { $BackupRoot = Join-Path $repo 'backups' }
    $dir = Join-Path ([IO.Path]::GetFullPath($BackupRoot)) ('camp-atlas-exporter-' + [guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($dir)
    $backup = Join-Path $dir 'BG3CompanionExporter.pak'
    [IO.File]::Copy($target, $backup, $false)
    if ((Get-FileHash -LiteralPath $backup).Hash -ne $priorHash) { throw 'Backup verification failed.' }
    $temporary = Join-Path ([IO.Path]::GetDirectoryName($target)) ('.camp-atlas-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::Copy($source, $temporary, $false)
        if ((Get-FileHash -LiteralPath $temporary).Hash -ne $releaseHash) { throw 'Package staging verification failed.' }
        Assert-Closed
        if ((Get-FileHash -LiteralPath $target).Hash -ne $priorHash) { throw 'The active package was changed by another writer.' }
        Publish-File $temporary $target
        $observedHash = (Get-FileHash -LiteralPath $target).Hash
        if ($observedHash -ne $releaseHash) {
            Assert-Closed
            [IO.File]::Copy($backup, $temporary, $false)
            Publish-File $temporary $target
            $observedHash = (Get-FileHash -LiteralPath $target).Hash
            if ($observedHash -ne $priorHash) { throw 'Install and rollback readback failed. The verified backup remains available.' }
            throw 'Install readback failed. The previous exporter was restored.'
        }
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
    Publish-State 'installed-and-verified'
} catch {
    if ($ownsUpdate) { Publish-State 'deferred-or-failed' $_.Exception.Message }
    Write-Error $_ -ErrorAction Continue
    exit 1
} finally {
    if ($ownsUpdate) { $owner.ReleaseMutex() }
    if ($owner) { $owner.Dispose() }
}
