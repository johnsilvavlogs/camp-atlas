$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DotNet-Runtime.ps1')

function New-TestResponse($status, $header, $length, [byte[]] $body) {
    $response = [pscustomobject] @{
        StatusCode = $status
        ContentLength = $length
        Headers = @{ 'Content-Range' = $header }
        Body = $body
    }
    $response | Add-Member ScriptMethod GetResponseStream { [IO.MemoryStream]::new($this.Body) }
    $response | Add-Member ScriptMethod Dispose {} -PassThru
}

function Open-PublisherDotNetResponse($bundle, [long] $received) {
    $requested.Add($received)
    $replies.Dequeue()
}

function Assert-BadResponse($response, $pins, [string] $directory, [string] $expectedError) {
    try { $null = Save-PublisherDotNetResponse $response $pins $directory }
    catch { if ($_.Exception.Message -like "*$expectedError*") { return }; throw }
    throw "Expected an error about '$expectedError'."
}

$root = [IO.Directory]::CreateDirectory((Join-Path ([IO.Path]::GetTempPath()) ('atlas-dotnet-' + [Guid]::NewGuid().ToString('N')))).FullName
try {
    $pins = [pscustomobject] @{ bytes = 6; cabinetOffset = 2; cabinetBytes = 3 }
    $partial = New-TestResponse 206 'bytes 2-4/6' 3 @(1, 2, 3)
    $full = New-TestResponse 200 '' 6 @(1, 2, 3, 4, 5, 6)
    if ((Save-PublisherDotNetResponse $partial $pins $root) -ne 'bundle.cab' -or
        ([IO.File]::ReadAllBytes((Join-Path $root 'bundle.cab')) -join ',') -ne '1,2,3') { throw 'Invalid partial response staging.' }
    if ((Save-PublisherDotNetResponse $full $pins $root) -ne 'bundle.exe' -or
        ([IO.File]::ReadAllBytes((Join-Path $root 'bundle.exe')) -join ',') -ne '1,2,3,4,5,6') { throw 'Invalid full response staging.' }

    if ((Save-PublisherDotNetResponse (New-TestResponse 404 '' 0 @()) $pins $root) -ne 'missing') { throw 'Missing bundle handling failed.' }
    if ((Save-PublisherDotNetResponse (New-TestResponse 416 '' 0 @()) $pins $root) -ne 'unsupported') { throw 'Unsupported range handling failed.' }
    if ((Save-PublisherDotNetResponse (New-TestResponse 403 '' 0 @()) $pins $root) -ne 'missing') { throw 'Official ZIP fallback failed.' }
    Assert-BadResponse (New-TestResponse 401 '' 0 @()) $pins $root 'HTTP 401'
    Assert-BadResponse (New-TestResponse 206 'bytes 2-4/7' 3 @(1, 2, 3)) $pins $root 'pinned cabinet range'
    Assert-BadResponse (New-TestResponse 206 'bytes 2-4/6' 4 @(1, 2, 3, 4)) $pins $root 'pinned cabinet range'
    Assert-BadResponse (New-TestResponse 200 '' 3 @(1, 2, 3)) $pins $root 'pinned bundle size'

    $short = [IO.Directory]::CreateDirectory((Join-Path $root 'short')).FullName
    $excess = [IO.Directory]::CreateDirectory((Join-Path $root 'excess')).FullName
    Assert-BadResponse (New-TestResponse 206 'bytes 2-4/6' 3 @(1, 2)) $pins $short 'truncated'
    Assert-BadResponse (New-TestResponse 200 '' -1 @(1, 2, 3, 4, 5, 6, 7)) $pins $excess 'exceeded the pinned size'
    if ((Get-Item -LiteralPath (Join-Path $excess 'bundle.exe')).Length -ne 6) { throw 'Streaming exceeded the pinned limit.' }

    $requested = [Collections.Generic.List[long]]::new()
    $replies = [Collections.Generic.Queue[object]]::new()
    $truncated = New-TestResponse 206 'bytes 2-4/6' 3 @(1, 2)
    $resumed = [IO.Directory]::CreateDirectory((Join-Path $root 'resumed')).FullName
    $replies.Enqueue($truncated)
    $replies.Enqueue((New-TestResponse 206 'bytes 4-4/6' 1 @(3)))
    if ((Receive-PublisherDotNetCabinet $pins $resumed) -ne 'bundle.cab' -or
        ($requested -join ',') -ne '0,2' -or
        ([IO.File]::ReadAllBytes((Join-Path $resumed 'bundle.cab')) -join ',') -ne '1,2,3') {
        throw 'The interrupted cabinet was not resumed at the next byte.'
    }

    $requested.Clear()
    $restarted = [IO.Directory]::CreateDirectory((Join-Path $root 'restarted')).FullName
    $replies.Enqueue($truncated)
    $replies.Enqueue($full)
    if ((Receive-PublisherDotNetCabinet $pins $restarted) -ne 'bundle.exe' -or
        ($requested -join ',') -ne '0,2' -or [IO.File]::Exists((Join-Path $restarted 'bundle.cab')) -or
        ([IO.File]::ReadAllBytes((Join-Path $restarted 'bundle.exe')) -join ',') -ne '1,2,3,4,5,6') {
        throw 'A full fallback response did not replace the incomplete cabinet.'
    }
    Write-Output 'Verified exact .NET ranges, interrupted transfers, and full-response fallback.'
} finally { [IO.Directory]::Delete($root, $true) }
