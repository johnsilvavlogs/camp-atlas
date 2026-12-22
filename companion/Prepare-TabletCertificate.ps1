[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Bind,
    [string]$Directory = (Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'CampAtlas\TabletTLS'),
    [switch]$Renew
)

$ErrorActionPreference = 'Stop'
$helper = Join-Path $PSScriptRoot 'native\CampAtlas.GameTools.dll'
if (!(Test-Path -LiteralPath $helper -PathType Leaf)) {
    throw 'Camp Atlas HTTPS tools are missing. Use the complete Camp Atlas package.'
}

$dotnet = $null
foreach ($root in @($env:DOTNET_ROOT_X64, $env:DOTNET_ROOT)) {
    if (!$root) { continue }
    $candidate = Join-Path $root 'dotnet.exe'
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $dotnet = $candidate
        break
    }
}
if (!$dotnet) {
    $configDir = if ($env:CAMP_ATLAS_CONFIG_DIR) { [IO.Path]::GetFullPath($env:CAMP_ATLAS_CONFIG_DIR) } else {
        Join-Path $env:LOCALAPPDATA 'CampAtlas'
    }
    $settingsFile = Join-Path $configDir 'beta-settings.json'
    if (Test-Path -LiteralPath $settingsFile -PathType Leaf) {
        $settings = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($settings.version -ne 1) { throw 'Unknown local settings version. Run Setup Camp Atlas.cmd again.' }
        if ($settings.dotnetRoot) {
            $candidate = Join-Path $settings.dotnetRoot 'dotnet.exe'
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $dotnet = $candidate }
        }
    }
}
if (!$dotnet) {
    $dotnet = (Get-Command dotnet.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1).Source
}
if (!$dotnet) { throw 'Camp Atlas HTTPS requires the .NET 10 runtime. Run Setup Camp Atlas.cmd.' }

$path = [IO.Path]::GetFullPath($Directory)
if ($path.Length -gt [IO.Path]::GetPathRoot($path).Length) { $path = $path.TrimEnd('\', '/') }
$arguments = @($helper, '-', 'tablet-certificates', $Bind, $path)
if ($Renew) { $arguments += 'renew' }
$summary = & $dotnet @arguments
if ($LASTEXITCODE -ne 0 -or !$summary) {
    throw 'Camp Atlas could not prepare the local HTTPS certificate.'
}
$summary
