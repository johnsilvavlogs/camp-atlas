function Save-PublisherDotNetResponse($response, $bundle, [string] $stage, [long] $received = 0) {
    $status = [int] $response.StatusCode
    if ($status -eq 206) {
        $end = $bundle.cabinetOffset + $bundle.cabinetBytes - 1
        $contentRange = "bytes $($bundle.cabinetOffset + $received)-$end/$($bundle.bytes)"
        $expected = $bundle.cabinetBytes - $received
        if ($response.Headers['Content-Range'] -cne $contentRange -or $response.ContentLength -ne $expected) {
            throw 'The Microsoft .NET response did not match the pinned cabinet range.'
        }
        $filename = 'bundle.cab'
    } elseif ($status -eq 200) {
        if ($response.ContentLength -ne -1 -and $response.ContentLength -ne $bundle.bytes) {
            throw 'The Microsoft .NET response did not match the pinned bundle size.'
        }
        $filename = 'bundle.exe'
        $expected = $bundle.bytes
    } elseif ($status -in @(403, 404, 410)) {
        return 'missing'
    } elseif ($status -in @(301, 302, 303, 307, 308, 405, 416, 501)) {
        return 'unsupported'
    } else {
        throw "The Microsoft .NET request returned HTTP $status."
    }

    $source = $response.GetResponseStream()
    try {
        $path = Join-Path $stage $filename
        $append = $status -eq 206 -and $received -gt 0
        $mode = if ($append) { [IO.FileMode]::Open } else { [IO.FileMode]::CreateNew }
        $output = [IO.File]::Open($path, $mode, [IO.FileAccess]::Write)
        try {
            if ($append) {
                if ($output.Length -ne $received) { throw 'The staged .NET cabinet length changed before resuming.' }
                $output.Position = $received
            }
            $buffer = [byte[]]::new(131072)
            $remaining = $expected
            while ($remaining -gt 0) {
                try { $read = $source.Read($buffer, 0, [Math]::Min($buffer.Length, $remaining)) }
                catch [IO.IOException], [Net.WebException] {
                    throw [Net.WebException]::new('The Microsoft .NET response was interrupted.', $_.Exception,
                        [Net.WebExceptionStatus]::ReceiveFailure, $null)
                }
                if ($read -eq 0) { throw [Net.WebException]::new('The Microsoft .NET response was truncated.') }
                $output.Write($buffer, 0, $read)
                $remaining -= $read
            }
            if ($source.ReadByte() -ne -1) { throw 'The Microsoft .NET response exceeded the pinned size.' }
        } finally { $output.Dispose() }
    } finally { $source.Dispose() }
    return $filename
}

function Open-PublisherDotNetResponse($bundle, [long] $received) {
    $request = [Net.HttpWebRequest] [Net.WebRequest]::Create($bundle.url)
    $request.AllowAutoRedirect = $false
    $request.Timeout = $request.ReadWriteTimeout = 300000
    $request.AddRange([long] ($bundle.cabinetOffset + $received), [long] ($bundle.cabinetOffset + $bundle.cabinetBytes - 1))
    try { $request.GetResponse() } catch [Net.WebException] {
        if ($_.Exception.Response) { return $_.Exception.Response }
        if ($_.Exception.Status -notin @('ConnectionClosed', 'ReceiveFailure', 'KeepAliveFailure')) { throw }
    }
}

function Receive-PublisherDotNetCabinet($bundle, [string] $stage) {
    $tls = [Net.ServicePointManager]::SecurityProtocol
    $cabinet = Join-Path $stage 'bundle.cab'
    $complete = Join-Path $stage 'bundle.exe'
    $received = 0
    try {
        [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
        for ($attempt = 1; $attempt -le 2; $attempt++) {
            $response = Open-PublisherDotNetResponse $bundle $received
            $source = 'missing'
            if ($response) {
                try { $source = Save-PublisherDotNetResponse $response $bundle $stage $received }
                catch [Net.WebException] {
                    if ($attempt -eq 2) { throw }
                    if ([IO.File]::Exists($cabinet)) {
                        $received = [IO.FileInfo]::new($cabinet).Length
                    }
                    if ($received -ge $bundle.cabinetBytes) { throw }
                    if ($received -eq 0) { [IO.File]::Delete($cabinet) }
                    [IO.File]::Delete($complete)
                    if ($received -gt 0) {
                        [Console]::Error.WriteLine("The .NET connection dropped after $received cabinet bytes. Retrying the remaining range...")
                    } else {
                        [Console]::Error.WriteLine('The .NET connection dropped. Retrying once...')
                    }
                    continue
                } finally { $response.Dispose() }
            }
            if ($source -ne 'bundle.cab') { [IO.File]::Delete($cabinet) }
            if ($source -ne 'bundle.exe') { [IO.File]::Delete($complete) }
            return $source
        }
    } finally { [Net.ServicePointManager]::SecurityProtocol = $tls }
}

function Publish-CampAtlasDotNet([string] $stage, [string] $name) {
    $runtime = Join-Path $stage 'r'
    Optimize-CampAtlasTools $runtime -Layout DotNet
    $target = Get-NewRuntimeDirectory $name
    try { [IO.Directory]::Move($runtime, $target) } catch {
        if (![IO.Directory]::Exists($target)) { throw }
    }
    return $target
}

function Copy-InstalledPublisherRuntime([string] $name, [string] $python, [string] $source) {
    $version = $name -replace '^dotnet-', ''
    if ($source -notmatch '^[A-Za-z]:\\' -or [IO.DriveInfo]::new($source.Substring(0, 3)).DriveType -ne 'Fixed') { return }
    if (!(Test-Path -LiteralPath (Join-Path $source "shared\Microsoft.NETCore.App\$version\System.Private.CoreLib.dll") -PathType Leaf)) { return }
    $stage = New-ToolDirectory 'stage'
    try {
        $extractor = Join-Path $PSScriptRoot 'extract_dotnet_runtime.py'
        $result = Invoke-Child $python @('-I', '-B', $extractor, '--from-installed', $source, $stage)
        if ($result.code -eq 5) { return }
        if ($result.code -ne 0) { throw "Could not prepare the private .NET copy. $($result.output)" }
        [Console]::Error.WriteLine('Prepared the private .NET runtime from verified local Microsoft files.')
        return Publish-CampAtlasDotNet $stage $name
    } finally { Remove-ToolStage $stage }
}

function Install-PublisherDotNetRuntime([string] $name, [string] $python, [string] $zipUrl, [string] $zipHash) {
    $pins = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'dotnet-10.0.15-files.json') -Raw | ConvertFrom-Json
    if ($name -ne "dotnet-$($pins.version)") { return Install-RuntimeArchive $name $zipUrl $zipHash 'SHA512' }

    $stage = New-ToolDirectory 'stage'
    try {
        $extractor = Join-Path $PSScriptRoot 'extract_dotnet_runtime.py'
        $result = Invoke-Child $python @('-I', '-B', $extractor, '--check', $stage)
        if ($result.code -eq 4) {
            [Console]::Error.WriteLine("$($result.output) Using the official .NET ZIP.")
            return Install-RuntimeArchive $name $zipUrl $zipHash 'SHA512'
        }
        if ($result.code -ne 0) { throw "Could not check the .NET package extractor. $($result.output)" }

        [Console]::Error.WriteLine('Downloading .NET from Microsoft...')
        $source = Receive-PublisherDotNetCabinet $pins.bundle $stage
        if ($source -eq 'missing') {
            [Console]::Error.WriteLine('The pinned .NET bundle URL is unavailable. Using the official .NET ZIP.')
            return Install-RuntimeArchive $name $zipUrl $zipHash 'SHA512'
        }
        if ($source -ne 'bundle.cab') {
            # A full 200 response is reusable after its official release SHA-512 is verified.
            # Only a normal range-unsupported response can cause a second HTTP request.
            $download = Join-Path $stage 'bundle.exe'
            $local = if ($source -eq 'bundle.exe') { $download }
            try {
                $null = Get-VerifiedArchive "$name runtime bundle" $pins.bundle.url $pins.bundle.sha512 `
                    $download $local -algorithm 'SHA512'
            } catch {
                $cause = $_.Exception
                while ($cause -and !$cause.PSObject.Properties['Response']) { $cause = $cause.InnerException }
                if (!$cause -or !$cause.Response -or [int] $cause.Response.StatusCode -notin @(403, 404, 410)) { throw }
                [Console]::Error.WriteLine('The pinned .NET bundle URL is unavailable. Using the official .NET ZIP.')
                return Install-RuntimeArchive $name $zipUrl $zipHash 'SHA512'
            }
        }

        $result = Invoke-Child $python @('-I', '-B', $extractor, '--extract', $stage)
        if ($result.code -eq 4) {
            [Console]::Error.WriteLine("$($result.output) Using the official .NET ZIP.")
            return Install-RuntimeArchive $name $zipUrl $zipHash 'SHA512'
        }
        if ($result.code -ne 0) { throw "Could not verify the extracted .NET runtime. $($result.output)" }
        if ($source -eq 'bundle.cab') {
            [Console]::Error.WriteLine("Microsoft .NET cabinet range verified ($($pins.bundle.cabinetBytes) bytes transferred).")
        } elseif ($source -eq 'bundle.exe') {
            [Console]::Error.WriteLine("Microsoft .NET complete bundle verified ($($pins.bundle.bytes) bytes transferred).")
        }

        return Publish-CampAtlasDotNet $stage $name
    } finally {
        Remove-ToolStage $stage
    }
}
