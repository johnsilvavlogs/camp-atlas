# No system changes. The Microsoft installer handoff is always substituted here.
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'Prepare-Tools.ps1'), [ref]$null, [ref]$null)
$handler = $ast.Find({param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Confirm-AtlasCppRuntime'
}, $true)
if (!$handler) { throw 'Missing Visual C++ setup handler.' }
. ([scriptblock]::Create($handler.Extent.Text))

$script:available = $true
$script:status = 0
$script:downloads = 0
$script:runs = 0
$script:signer = 'CN=Microsoft Corporation, O=Microsoft Corporation, C=US'
$script:hash = ''
function Test-AtlasCppRuntime { $script:available }
function New-ToolDirectory { $PSScriptRoot }
function Remove-ToolStage { }
function Get-VerifiedArchive($name, $uri, $digest) {
    if ($uri -notlike 'https://download.visualstudio.microsoft.com/*/VC_redist.x64.exe' -or
        $uri -notlike "*/$digest/*" -or $digest -notmatch '^[0-9a-f]{64}$') { throw 'Incorrect Microsoft URL.' }
    $script:downloads++
    $script:hash = $digest
    $PSCommandPath
}
function Get-AuthenticodeSignature { [pscustomobject]@{ Status = 'Valid'; SignerCertificate = @{ Subject = $script:signer } } }
function Get-FileHash { [pscustomobject]@{ Hash = $script:hash } }
function Start-Process($FilePath, $ArgumentList, [switch]$PassThru, [switch]$Wait) {
    if ($FilePath -ne $PSCommandPath -or !$Wait -or !$PassThru -or ($ArgumentList -join ' ') -ne '/install /norestart') {
        throw 'Unexpected installer arguments.'
    }
    $script:runs++
    $script:available = $script:status -eq 0
    [pscustomobject]@{ ExitCode = $script:status }
}
function Assert-SetupFailure($message) {
    try { Confirm-AtlasCppRuntime }
    catch {
        if ($_.Exception.Message -notlike "*$message*") { throw }
        return
    }
    throw "Expected a failure mentioning $message"
}

$original = $env:CAMP_ATLAS_SETUP_INTERACTIVE
try {
    $ManagedRuntimes = $true
    $CheckOnly = $Offline = $false
    $env:CAMP_ATLAS_SETUP_INTERACTIVE = '1'
    Confirm-AtlasCppRuntime
    $script:available = $false
    $Offline = $true
    Assert-SetupFailure 'aka.ms'
    $Offline = $false
    $CheckOnly = $true
    Assert-SetupFailure 'aka.ms'
    $CheckOnly = $false
    $env:CAMP_ATLAS_SETUP_INTERACTIVE = '0'
    Assert-SetupFailure 'aka.ms'
    if ($script:downloads -or $script:runs) { throw 'Unexpected setup attempt.' }
    $env:CAMP_ATLAS_SETUP_INTERACTIVE = '1'
    Confirm-AtlasCppRuntime
    if (!$script:available -or $script:runs -ne 1) { throw 'Interactive setup failed.' }
    $script:available = $false
    $script:status = 1602
    Assert-SetupFailure 'did not finish'
    $script:status = 3010
    Assert-SetupFailure 'restart'
    $script:signer = 'CN=Unexpected'
    Assert-SetupFailure 'could not be verified'
    if ($script:runs -ne 3) { throw 'Unverified installer launched.' }
    Write-Output 'Visual C++ prerequisite checks passed.'
} finally {
    $env:CAMP_ATLAS_SETUP_INTERACTIVE = $original
}
