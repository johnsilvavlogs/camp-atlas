[CmdletBinding()]
param(
    [string] $PythonPath,
    [string] $LSLibPath,
    [string] $PowerShellPath, # Accepted for launchers from earlier beta versions.
    [string] $ToolsDirectory,
    [string] $Wheelhouse,
    [switch] $ManagedRuntimes,
    [switch] $OptimizeExistingRuntimeStorage,
    [switch] $Offline,
    [switch] $CheckOnly
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($PSVersionTable.PSEdition -eq 'Desktop') {
    # A CMD launched from PowerShell 7 can pass its module path to Windows PowerShell.
    $env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
}
$packageRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'DotNet-Runtime.ps1')
. (Join-Path $PSScriptRoot 'Compact-ToolFiles.ps1')
if (!$ToolsDirectory) { $ToolsDirectory = Join-Path $packageRoot '.camp-atlas-tools' }
$toolsRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ToolsDirectory)
$programFiles64 = if ($env:ProgramW6432) { $env:ProgramW6432 } else { $env:ProgramFiles }
$lslibRelease = 'https://github.com/Norbyte/lslib/releases/tag/v1.20.4'
$lslibZip = 'https://github.com/Norbyte/lslib/releases/download/v1.20.4/ExportTool-v1.20.4.zip'
$lslibHash = '5e02368fb8acafda9b45acba37a3f3bf507fc3d65a083a159abbeab06337190e'
# The embeddable runtime and x64 Pillow wheel are pinned to their publisher metadata.
$legacyPythonRuntime = 'python-3.13.17'
$pythonRuntime = 'python-3.13.17-embed'
$pythonZip = 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip'
$pythonHash = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
$pillowWheel = 'pillow-13.0.0-cp313-cp313-win_amd64.whl'
$pillowUrl = "https://files.pythonhosted.org/packages/d7/ed/1b16fb66a37e1b9e41370b93b2c614c7da761a5b2a41dc333f7af4639962/$pillowWheel"
$pillowHash = '9dda0788a9932776a75d8bcc020076edc308ce2508b51f6739a45e3158b3fc42'
# Microsoft publishes the SHA-512 in its .NET 10 release metadata.
$dotnetRuntime = 'dotnet-10.0.15'
$dotnetZip = 'https://builds.dotnet.microsoft.com/dotnet/Runtime/10.0.15/dotnet-runtime-10.0.15-win-x64.zip'
$dotnetHash = '06f0bedd59ae4ac722ada805a6d6bbf605bcdc790c71f59b7003878072902b5cde5dec8c40c0baa81192660d4748e9d79afdbdcb0c0ea9d6b821d0a044c4c6dd'

function Invoke-Child($exePath, [string[]] $arguments) {
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    $output = & $exePath @arguments 2>&1
    $code = $LASTEXITCODE
    $lines = $output | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { [string] $_ }
    } | Where-Object { ![string]::IsNullOrWhiteSpace($_) }
    [pscustomobject] @{ code = $code; output = ($lines -join "`n") }
}

function Get-ApplicationPaths($name) {
    Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty Path
}

function Get-Python([string] $path) {
    if ($path -like "$env:LOCALAPPDATA\Microsoft\WindowsApps\*") {
        throw 'Use the installed x64 python.exe path. Windows app aliases can open the Store or install a runtime.'
    }
    $probe = @'
import importlib.util, io, json, ssl, sys, sysconfig
if sys.platform != 'win32' or sysconfig.get_platform() != 'win-amd64' or sys.version_info < (3, 10):
    raise SystemExit('Expected Windows x64 Python 3.10 or later')
try:
    import PIL
    from PIL import Image
    image = Image.new('RGB', (2, 2), (12, 34, 56)).resize((1, 1), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, 'WEBP', lossless=True)
    assert Image.open(output).tobytes() == bytes((12, 34, 56))
    ssl.create_default_context()
    pillow = PIL.__version__
    error = ''
except Exception as exc:
    error = str(exc) or type(exc).__name__
    pillow = ''
can_install = (sys.implementation.name == 'cpython' and sys.version_info < (3, 16)
               and all(importlib.util.find_spec(module) for module in ('venv', 'ensurepip')))
print(json.dumps(dict(executable=sys.executable, base=sys._base_executable, error=error,
                      canInstall=can_install, version=list(sys.version_info[:3]), pillow=pillow)))
'@
    $result = Invoke-Child $path @('-I', '-B', '-c', $probe)
    if ($result.code -ne 0) { throw "$path could not run x64 Python 3.10 or later. $($result.output)" }
    $result.output | ConvertFrom-Json
}

function Find-Python {
    $compact = @(Get-RuntimeDirectories $pythonRuntime | ForEach-Object { Join-Path $_ 'python.exe' })
    $legacyRoots = @(Get-RuntimeDirectories $legacyPythonRuntime)
    $legacy = @($legacyRoots | ForEach-Object { Join-Path $_ 'python.exe' })
    $requested = if ($PythonPath) { $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PythonPath) }
    $requestedCompact = $requested -and $requested -in $compact
    $privateOnly = ($ManagedRuntimes -and !$PythonPath) -or $requestedCompact
    if ($requestedCompact) { $compact = @($requested) + $compact }
    $venvs = Get-ChildItem -LiteralPath $toolsRoot -Directory -Filter 'venv-*' -ErrorAction SilentlyContinue
    if ($privateOnly) {
        # Read the base path before launching a venv. Legacy setups may have used system Python.
        $venvs = $venvs | Where-Object {
            $config = Join-Path $_.FullName 'pyvenv.cfg'
            $contents = Get-Content -LiteralPath $config -Encoding UTF8 -Raw -ErrorAction SilentlyContinue
            $contents -match '(?m)^home = ([^\r\n]+)' -and $Matches[1] -in $legacyRoots
        }
    }
    $managed = @($venvs | ForEach-Object { Join-Path $_.FullName 'Scripts\python.exe' })
    $base = $null
    if ($PythonPath -and !$requestedCompact) {
        $path = (Get-Item -LiteralPath $requested).FullName
        $python = Get-Python $path
        if (!$python.error) { return $python }
        # A previous preparation may already have built a virtual environment for this interpreter.
        $base = $python
        $candidates = $managed
    } elseif ($privateOnly) {
        $candidates = $compact + $managed + $legacy
    } else {
        $candidates = $compact + $managed + @(Get-ApplicationPaths 'python.exe') + $legacy
        foreach ($registry in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore')) {
            $candidates += @(Get-ChildItem -LiteralPath $registry -ErrorAction SilentlyContinue |
                ForEach-Object {
                    $install = Get-Item -LiteralPath "$($_.PSPath)\InstallPath" -ErrorAction SilentlyContinue
                    if ($install) {
                        $exe = $install.GetValue('ExecutablePath')
                        if ($exe) { $exe } elseif ($install.GetValue('')) { Join-Path ($install.GetValue('')) 'python.exe' }
                    }
                })
        }
        if ($env:LOCALAPPDATA) {
            $candidates += @(Get-Item -Path "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe", `
                "$env:LOCALAPPDATA\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue |
                Select-Object -ExpandProperty FullName)
        }
    }

    foreach ($path in ($candidates | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        try { $python = Get-Python $path } catch { continue }
        if ($path -in $compact) {
            if (Test-CompactPython $python) { return $python }
            continue
        }
        if ($privateOnly -and $python.base -notin $legacy) { continue }
        if (!$python.error -and (!$base -or !$PythonPath -or $python.base -eq $base.base)) { return $python }
        if (!$base -and $python.canInstall) { $base = $python }
    }
    if ($base -and (!$privateOnly -or $Wheelhouse)) { return $base }
    if ($CheckOnly -or $Offline) {
        if ($privateOnly) { throw 'Camp Atlas could not find its private Python runtime. Run setup with internet access to prepare it.' }
        throw 'No compatible Windows x64 Python is available. Run Setup Camp Atlas.cmd with internet access to prepare a private copy, or use -PythonPath for an existing compatible installation.'
    }
    Install-CompactPython
}

function Test-CompactPython($python) {
    !$python.error -and ($python.version -join '.') -eq '3.13.17' -and $python.pillow -eq '13.0.0'
}

function New-ToolDirectory($prefix) {
    [void] [IO.Directory]::CreateDirectory($toolsRoot)
    # Keep room for deeply nested wheel files on Windows systems with legacy path limits.
    $name = "$prefix-$([Guid]::NewGuid().ToString('N').Substring(0, 16))"
    [IO.Directory]::CreateDirectory((Join-Path $toolsRoot $name)).FullName
}

function Get-ExtendedPath($absolute) {
    if ($absolute.StartsWith('\\?\')) { return $absolute }
    if ($absolute.StartsWith('\\')) { return '\\?\UNC\' + $absolute.Substring(2) }
    '\\?\' + $absolute
}

function Remove-ToolStage($path) {
    $absolute = [IO.Path]::GetFullPath($path)
    $expectedParent = [IO.DirectoryInfo]::new($toolsRoot).FullName.TrimEnd('\', '/')
    if ([IO.Directory]::GetParent($absolute).FullName.TrimEnd('\', '/') -eq $expectedParent -and
        [IO.Path]::GetFileName($absolute) -match '^(stage|venv)-[0-9a-f]{16}$' -and [IO.Directory]::Exists($absolute)) {
        try { [IO.Directory]::Delete((Get-ExtendedPath $absolute), $true) } catch {
            [Console]::Error.WriteLine("Camp Atlas could not remove its temporary folder '$absolute'. $($_.Exception.Message)")
        }
    }
}

function Get-VerifiedArchive {
    param($name, $url, $digest, $downloadPath, $localArchive = '', $algorithm = 'SHA256')
    if ($localArchive) { $archive = $localArchive }
    else {
        if ($Offline) { throw "Camp Atlas is offline and cannot download $name." }
        $archive = $downloadPath
        [Console]::Error.WriteLine("Downloading $name from its publisher...")
        $tls = [Net.ServicePointManager]::SecurityProtocol
        try {
            [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 300 -OutFile $archive
        } finally {
            [Net.ServicePointManager]::SecurityProtocol = $tls
        }
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm $algorithm).Hash -ne $digest) {
        throw "$algorithm does not match the publisher's pinned $name archive. Get a fresh copy from $url."
    }
    if (!$localArchive) {
        [Console]::Error.WriteLine("$name download verified ($([IO.FileInfo]::new($archive).Length) bytes).")
    }
    $archive
}

function Test-AtlasCppRuntime {
    # The native x64 LSLib bridge imports both of these. Check the 64-bit
    # system directory even if a portable command used 32-bit PowerShell.
    $system = if ([Environment]::Is64BitProcess) { [Environment]::SystemDirectory }
              else { Join-Path $env:SystemRoot 'Sysnative' }
    foreach ($name in @('msvcp140.dll','vcruntime140.dll')) {
        if (![IO.File]::Exists((Join-Path $system $name))) { return $false }
    }
    return $true
}

function Confirm-AtlasCppRuntime {
    if (Test-AtlasCppRuntime) { return }
    $guide = 'The BG3 map reader needs Microsoft Visual C++ v14 (x64). Install it from https://aka.ms/vc14/vc_redist.x64.exe and retry setup.'
    if ($Offline -or $CheckOnly -or !$ManagedRuntimes -or $env:CAMP_ATLAS_SETUP_INTERACTIVE -ne '1') {
        throw $guide
    }
    # Download from Microsoft only on machines missing the runtime. Microsoft
    # displays its own license and any required Windows permission prompt.
    $digest = '7ACA0477C32519E54D888102ECF02495C8C05F83D61858A73BF75958DDC29835'
    $url = "https://download.visualstudio.microsoft.com/download/pr/abe25094-a33b-4d5d-8ada-f9e2e1bdd7a0/$digest/VC_redist.x64.exe"
    $stage = New-ToolDirectory 'stage'
    try {
        try {
            $file = Get-VerifiedArchive 'Microsoft Visual C++ v14 (x64)' $url $digest (Join-Path $stage 'VC_redist.x64.exe')
        } catch { throw "Could not verify the Microsoft download. $guide" }
        $lock = [IO.File]::OpenRead($file)
        try {
            $signature = Get-AuthenticodeSignature -LiteralPath $file
            if ((Get-FileHash -InputStream $lock -Algorithm SHA256).Hash -ne $digest -or
                $signature.Status -ne 'Valid' -or
                $signature.SignerCertificate.Subject -notmatch '(?:^|,\s*)CN=Microsoft Corporation(?:,|$)') {
                throw "The Microsoft installer could not be verified. $guide"
            }
            [Console]::Error.WriteLine('Finish Microsoft Visual C++ setup in the window that opens. Camp Atlas will continue automatically.')
            $process = Start-Process -FilePath $file -ArgumentList '/install','/norestart' -PassThru -Wait
        } finally { $lock.Dispose() }
        if ($process.ExitCode -in 3010,1641) {
            throw 'Microsoft Visual C++ needs Windows to restart. Restart when convenient, then open Camp Atlas Setup again.'
        }
        if ($process.ExitCode -notin 0,1638 -or !(Test-AtlasCppRuntime)) {
            throw "Microsoft Visual C++ setup did not finish. $guide"
        }
    } finally { Remove-ToolStage $stage }
}

function Expand-PublisherZip($archive, $target) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $prefix = [IO.Path]::GetFullPath($target).TrimEnd('\') + '\'
    $zip = [IO.Compression.ZipFile]::OpenRead((Get-ExtendedPath $archive))
    try {
        foreach ($entry in $zip.Entries) {
            # The Windows extended path prefix requires backslashes in ZIP member names.
            $member = $entry.FullName.Replace('/', '\')
            $path = [IO.Path]::GetFullPath([IO.Path]::Combine($prefix, $member))
            if ($member.Contains(':') -or !$path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
                throw "Unsafe publisher archive member '$member'."
            }
            if ($member.EndsWith('\')) {
                [void] [IO.Directory]::CreateDirectory((Get-ExtendedPath $path))
            } else {
                [void] [IO.Directory]::CreateDirectory((Get-ExtendedPath ([IO.Path]::GetDirectoryName($path))))
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Get-ExtendedPath $path))
            }
        }
    } finally {
        $zip.Dispose()
    }
}

function Install-CompactPython {
    $stage = New-ToolDirectory 'stage'
    $parallel = $null
    $tls = [Net.ServicePointManager]::SecurityProtocol
    try {
        $cached = if ($Wheelhouse) { Get-Item -LiteralPath $Wheelhouse }
        if ($cached -and !$cached.PSIsContainer) { throw '-Wheelhouse must point to a folder of wheels.' }
        $wheelArchive = Join-Path $stage $pillowWheel
        if (!$cached -and !$Offline) {
            # The pinned wheel does not require Python. Finish fetching it while unpacking Python.
            # Both runspaces share this TLS setting until the downloads are finished.
            [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
            $parallel = [PowerShell]::Create()
            [void] $parallel.AddScript({
                param($verifyArchive, $name, $url, $digest, $destination)
                $ErrorActionPreference = 'Stop'
                $ProgressPreference = 'SilentlyContinue'
                & ([scriptblock]::Create($verifyArchive)) $name $url $digest $destination
            }).AddArgument(${function:Get-VerifiedArchive}.ToString()).AddArgument($pillowWheel).
                AddArgument($pillowUrl).AddArgument($pillowHash).AddArgument($wheelArchive)
            $pending = $parallel.BeginInvoke()
        }
        $archive = Get-VerifiedArchive $pythonRuntime $pythonZip $pythonHash (Join-Path $stage 'download.zip')
        $extracted = Join-Path $stage 'r'
        Expand-PublisherZip $archive $extracted
        # Keep the embedded runtime isolated and preserve the complete wheel with its license files.
        $site = Join-Path $extracted 'packages'
        [IO.File]::WriteAllLines((Join-Path $extracted 'python313._pth'),
            [string[]] @('python313.zip', '.', 'packages'), [Text.Encoding]::ASCII)
        if ($parallel) {
            $null = $parallel.EndInvoke($pending)
            if ($parallel.HadErrors) { throw $parallel.Streams.Error[0] }
        } else {
            $local = if ($cached) { Join-Path $cached.FullName $pillowWheel }
            $wheelArchive = Get-VerifiedArchive $pillowWheel $pillowUrl $pillowHash $wheelArchive $local
        }
        # This exact wheel uses only the root package layout (no .data members).
        Expand-PublisherZip $wheelArchive $site
        $python = Get-Python (Join-Path $extracted 'python.exe')
        if (!(Test-CompactPython $python)) { throw "The private Python runtime failed its image and TLS probe. $($python.error)" }
        Optimize-CampAtlasTools $extracted -Layout Python
        $target = Get-NewRuntimeDirectory $pythonRuntime
        try { [IO.Directory]::Move($extracted, $target) } catch {
            if (![IO.Directory]::Exists($target)) { throw }
        }
        $python = Get-Python (Join-Path $target 'python.exe')
        if (!(Test-CompactPython $python)) { throw "The published private Python runtime failed verification. $($python.error)" }
        $python
    } finally {
        if ($parallel) { $parallel.Dispose() }
        [Net.ServicePointManager]::SecurityProtocol = $tls
        Remove-ToolStage $stage
    }
}

function Install-Archive($name, $target, $url, $digest, $localArchive = '', $algorithm = 'SHA256') {
    $stage = New-ToolDirectory 'stage'
    $tls = [Net.ServicePointManager]::SecurityProtocol
    try {
        $archive = Get-VerifiedArchive $name $url $digest (Join-Path $stage 'download.zip') $localArchive $algorithm
        $extracted = Join-Path $stage 'r'
        Expand-PublisherZip $archive $extracted
        if ($name -eq 'LSLib 1.20.4') {
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'LSLib-LICENSE.txt') -Destination $extracted
            Optimize-CampAtlasTools $extracted -Layout LSLib
        } elseif ($name -eq $dotnetRuntime) {
            Optimize-CampAtlasTools $extracted -Layout DotNet
        }
        # Publish the complete extraction in one move. A concurrent preparation may already have won.
        try { [IO.Directory]::Move($extracted, $target) } catch {
            if (![IO.Directory]::Exists($target)) { throw }
        }
    } finally {
        Remove-ToolStage $stage
    }
}

function Get-RuntimeDirectories($name) {
    $pattern = '^' + [regex]::Escape($name) + '(-([0-9a-f]{16}|[0-9a-f]{32}))?$'
    Get-ChildItem -LiteralPath $toolsRoot -Directory -Filter "$name*" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $pattern } | Sort-Object LastWriteTime -Descending |
        Select-Object -ExpandProperty FullName
}

function Get-NewRuntimeDirectory($name) {
    $target = Join-Path $toolsRoot $name
    if (Test-Path -LiteralPath $target) {
        # A failed probe can mean this copy is damaged. Keep its path for existing launchers.
        $target += '-' + [Guid]::NewGuid().ToString('N').Substring(0, 16)
    }
    $target
}

function Install-RuntimeArchive($name, $url, $digest, $algorithm = 'SHA256') {
    $target = Get-NewRuntimeDirectory $name
    Install-Archive $name $target $url $digest -algorithm $algorithm
    $target
}

function Install-LSLibTools($target, $pythonExe) {
    $stage = New-ToolDirectory 'stage'
    try {
        $extracted = Join-Path $stage 'r'
        $arguments = @('-I', '-B', '-Xutf8', (Join-Path $PSScriptRoot 'download_lslib.py'), $extracted)
        [Console]::Error.WriteLine('Downloading the required LSLib files from Norbyte...')
        $result = Invoke-Child $pythonExe $arguments
        if ($result.code -eq 2) {
            $archive = Get-VerifiedArchive 'LSLib 1.20.4' $lslibZip $lslibHash (Join-Path $stage 'full.zip')
            $result = Invoke-Child $pythonExe ($arguments + @('--archive', $archive))
        }
        if ($result.code -ne 0) { throw $result.output }
        $receipt = $result.output | ConvertFrom-Json
        [Console]::Error.WriteLine("LSLib $($receipt.method) verified ($($receipt.transferredBytes) bytes transferred).")
        Optimize-CampAtlasTools $extracted -Layout LSLib
        try { [IO.Directory]::Move($extracted, $target) }
        catch { if (![IO.Directory]::Exists($target)) { throw } }
    } finally { Remove-ToolStage $stage }
}

function Resolve-LSLib($pythonExe) {
    $version = 'lslib-1.20.4'
    $localArchive = ''
    $guide = "Download ExportTool-v1.20.4.zip from $lslibRelease and use -LSLibPath to supply the ZIP or its extracted Packed\Tools folder."
    if ($LSLibPath) {
        $item = Get-Item -LiteralPath $LSLibPath
        $path = $item.FullName
        if (!$item.PSIsContainer) {
            if ($item.Extension -ieq '.zip') {
                if ($CheckOnly) { throw 'Extract the LSLib ZIP and pass -LSLibPath its Packed\Tools folder for a read-only check.' }
                $localArchive = Get-VerifiedArchive 'LSLib 1.20.4' $lslibZip $lslibHash '' $path
            } elseif ($item.Name -in @('Divine.exe', 'LSLib.dll')) { $path = $item.DirectoryName }
            else { throw $guide }
        }
    }
    $roots = if ($LSLibPath -and !$localArchive) { @($path) } else { @(Get-RuntimeDirectories $version) }
    $candidates = @($roots | ForEach-Object { $_; Join-Path $_ 'Tools'; Join-Path $_ 'Packed\Tools' })
    if (!$LSLibPath) {
        $candidates += @(Get-ApplicationPaths 'Divine.exe' | ForEach-Object { Split-Path -Parent $_ })
    }
    $files = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'lslib-1.20.4-sha256.json') -Raw | ConvertFrom-Json
    $detail = 'LSLib 1.20.4 was not found.'
    foreach ($library in ($candidates | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath (Join-Path $library 'Divine.exe') -PathType Leaf)) { continue }
        $external = ![IO.Path]::GetFullPath($library).StartsWith($toolsRoot.TrimEnd('\','/') + '\', [StringComparison]::OrdinalIgnoreCase)
        $difference = Find-LSLibDifference $library $files -AllowMissingExternalConfig:$external
        if (!$difference) { return (Get-Item -LiteralPath $library).FullName }
        $detail = "The LSLib 1.20.4 file '$difference' is missing or differs from the publisher's release."
    }
    if ($localArchive -or (!$LSLibPath -and !$CheckOnly -and !$Offline)) {
        $target = Get-NewRuntimeDirectory $version
        try {
            if ($localArchive) { Install-Archive 'LSLib 1.20.4' $target $lslibZip $lslibHash $localArchive }
            else { Install-LSLibTools $target $pythonExe }
        }
        catch { throw "$guide $($_.Exception.Message)" }
        $library = Join-Path $target 'Packed\Tools'
        $difference = Find-LSLibDifference $library $files
        if (!$difference) { return $library }
        $detail = "The downloaded LSLib file '$difference' did not pass verification."
    }
    throw "$detail $guide"
}

function Find-LSLibDifference($library, $files, [switch] $AllowMissingExternalConfig) {
    foreach ($file in $files.PSObject.Properties) {
        $candidate = Join-Path $library $file.Name
        if ($AllowMissingExternalConfig -and $file.Name -eq 'Divine.dll.config' -and !(Test-Path -LiteralPath $candidate)) { continue }
        if (!(Test-Path -LiteralPath $candidate -PathType Leaf) -or
            (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash -ne $file.Value) {
            return $candidate
        }
    }
}

function Test-DivineRuntime($divine, $runtimeRoot) {
    # Read the runtime selected by the app host itself. Older app hosts use COREHOST_TRACE.
    $probeEnvironment = @{
        DOTNET_HOST_TRACE = '1'; DOTNET_HOST_TRACEFILE = $null; DOTNET_HOST_TRACE_VERBOSITY = '4'
        COREHOST_TRACE = '1'; COREHOST_TRACEFILE = $null; COREHOST_TRACE_VERBOSITY = '4'
        DOTNET_ROLL_FORWARD = 'LatestMajor'
    }
    if ($runtimeRoot) {
        $probeEnvironment.DOTNET_ROOT = $runtimeRoot
        $probeEnvironment.DOTNET_ROOT_X64 = $runtimeRoot
    }
    $saved = @{}
    $encoding = [Console]::OutputEncoding
    try {
        # The hostfxr line identifying the framework directory is UTF-8 on Windows as well.
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        foreach ($name in $probeEnvironment.Keys) {
            $saved[$name] = [Environment]::GetEnvironmentVariable($name)
            [Environment]::SetEnvironmentVariable($name, $probeEnvironment[$name])
        }
        $result = Invoke-Child $divine @('--help')
        if ($result.code -ne 0 -or $result.output -notmatch 'list actions') { return }
        if ($result.output -notmatch '(?m)^Chose FX version \[(?<root>.+)[\\/]shared[\\/]Microsoft\.NETCore\.App[\\/](?<major>\d+)\.\d+\.\d+\]') { return }
        $root = [IO.Path]::GetFullPath($Matches.root)
        if ([int] $Matches.major -lt 10 -or ($runtimeRoot -and $root -ne $runtimeRoot)) { return }
        $dotnet = Join-Path $root 'dotnet.exe'
        if (!(Test-Path -LiteralPath $dotnet -PathType Leaf)) { return }
        $hostEnvironment = @('DOTNET_HOST_TRACE', 'COREHOST_TRACE')
        foreach ($name in $hostEnvironment) { [Environment]::SetEnvironmentVariable($name, '0') }
        $bridge = Join-Path (Split-Path -Parent $PSScriptRoot) 'native\CampAtlas.GameTools.dll'
        $result = Invoke-Child $dotnet @($bridge, (Split-Path -Parent $divine), 'probe')
        if ($result.code -eq 0 -and $result.output -eq '{"ready":true}') {
            return [pscustomobject] @{ rollForward = 'LatestMajor'; dotnetRoot = $root }
        }
        $script:bridgeError = $result.output
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
        [Console]::OutputEncoding = $encoding
    }
}

function Resolve-DivineRuntime($divine, $pythonExe) {
    if (!$ManagedRuntimes) {
        $runtime = Test-DivineRuntime $divine
        if ($runtime) { return $runtime }
    }
    foreach ($root in Get-RuntimeDirectories $dotnetRuntime) {
        $runtime = Test-DivineRuntime $divine $root
        if ($runtime) { return $runtime }
    }
    if (!$CheckOnly -and $programFiles64) {
        $root = Copy-InstalledPublisherRuntime $dotnetRuntime $pythonExe (Join-Path $programFiles64 'dotnet')
        if ($root) {
            $runtime = Test-DivineRuntime $divine $root
            if ($runtime) { return $runtime }
        }
    }
    if (!$CheckOnly -and !$Offline) {
        $root = Install-PublisherDotNetRuntime $dotnetRuntime $pythonExe $dotnetZip $dotnetHash
        $runtime = Test-DivineRuntime $divine $root
        if ($runtime) { return $runtime }
    }
    throw "Divine and Camp Atlas Game Tools need a compatible Windows x64 .NET 10 or newer runtime. Run Setup Camp Atlas.cmd with internet access to prepare or repair a private copy. $bridgeError"
}

function Install-PythonLibraries($python) {
    if (!$python.error) { return $python.executable }
    $guide = "Install Pillow in the selected Python environment, or run preparation with access to PyPI or -Wheelhouse. $($python.error)"
    if ($CheckOnly -or ($Offline -and !$Wheelhouse)) { throw $guide }
    if (!$python.canInstall) { throw "The selected Python cannot create a compatible virtual environment. $guide" }

    $source = @('--index-url', 'https://pypi.org/simple')
    if ($Wheelhouse) {
        $wheelDirectory = (Get-Item -LiteralPath $Wheelhouse).FullName
        if (!(Test-Path -LiteralPath $wheelDirectory -PathType Container)) { throw '-Wheelhouse must point to a folder of wheels.' }
        $source = @('--no-index', '--find-links', $wheelDirectory)
    }
    $venv = New-ToolDirectory 'venv'
    $venvPython = Join-Path $venv 'Scripts\python.exe'
    $savedPipConfig = $env:PIP_CONFIG_FILE
    $ready = $false
    try {
        [Console]::Error.WriteLine('Preparing Pillow in a Camp Atlas virtual environment...')
        $create = @('-I', '-B', '-m', 'venv')
        $pip = @('-I', '-B', '-m', 'pip')
        $destination = @()
        if ($venv.Length -gt 145) {
            # Deep wheel members can exceed MAX_PATH even when the venv itself fits. Run the
            # bundled pip wheel directly so ensurepip need not copy its own tree into the venv.
            $create += '--without-pip'
            $bootstrap = @'
import ensurepip, runpy, sys
from pathlib import Path
wheel, = Path(ensurepip.__file__).with_name('_bundled').glob('pip-*.whl')
sys.path.insert(0, str(wheel))
runpy.run_module('pip', run_name='__main__')
'@
            $pip = @('-I', '-B', '-c', $bootstrap)
            $extended = if ($venv.StartsWith('\\?\')) { $venv } elseif ($venv.StartsWith('\\')) {
                '\\?\UNC\' + $venv.Substring(2)
            } else { '\\?\' + $venv }
            $destination = @('--prefix', $extended)
        }
        $result = Invoke-Child $python.executable ($create + $venv)
        if ($result.code -ne 0) { throw "Python could not create a virtual environment. $($result.output)" }
        $env:PIP_CONFIG_FILE = 'nul'
        $requirement = Join-Path $PSScriptRoot 'requirements-x64.txt'
        $arguments = $pip + @('--isolated', '--disable-pip-version-check', '--no-input', 'install',
            '--no-cache-dir', '--no-compile', '--only-binary=:all:', '--require-hashes', '-r', $requirement) + $destination + $source
        $result = Invoke-Child $venvPython $arguments
        if ($result.code -ne 0 -and $result.output -match '\[WinError 206\]') {
            throw 'The Camp Atlas data folder path is too long for Windows to install the image packages. Choose a shorter data folder and run Setup again.'
        }
        if ($result.code -ne 0) { throw "$guide`n$($result.output)" }
        $result = Get-Python $venvPython
        if ($result.error) { throw "Pillow failed the image probe. $($result.error)" }
        $ready = $true
        $result.executable
    } finally {
        $env:PIP_CONFIG_FILE = $savedPipConfig
        if (!$ready) { Remove-ToolStage $venv }
    }
}

try {
    if (![Environment]::Is64BitOperatingSystem) { throw 'Camp Atlas requires 64-bit Windows.' }
    if ($ManagedRuntimes -and !$LSLibPath) { Confirm-AtlasCppRuntime }
    $python = Find-Python
    if ($CheckOnly -and $python.error) { $null = Install-PythonLibraries $python }
    $library = Resolve-LSLib $python.executable
    $divine = Join-Path $library 'Divine.exe'
    $runtime = Resolve-DivineRuntime $divine $python.executable
    $pythonExe = Install-PythonLibraries $python
    if ($OptimizeExistingRuntimeStorage -and $ManagedRuntimes -and !$CheckOnly -and !$PythonPath -and !$LSLibPath) {
        Optimize-CampAtlasInstalledTools -ToolsRoot $toolsRoot -Python $pythonExe -Library $library -DotNetRoot $runtime.dotnetRoot
    }
    $json = [ordered] @{ python = $pythonExe; lslib = $library; divine = $divine
        rollForward = $runtime.rollForward; dotnetRoot = $runtime.dotnetRoot } | ConvertTo-Json -Compress
    # ASCII JSON keeps wide Windows paths intact even through Windows PowerShell console code pages.
    [regex]::Replace($json, '[^\x00-\x7f]', { param($match) '\u{0:x4}' -f [int][char] $match.Value[0] })
    exit 0
} catch {
    [Console]::Error.WriteLine("Camp Atlas preparation could not verify its tools. $($_.Exception.Message)")
    exit 1
}
