function Get-CampAtlasCompressionPath([string] $Path) {
    $localPath = if ($Path.StartsWith('\\?\')) { $Path.Substring(4) } else { $Path }
    if ($localPath -notmatch '^[A-Za-z]:\\[^\\]' -or $localPath.Substring(2).Contains(':') -or
        $localPath.Contains('/')) { return }
    $volume = [IO.DriveInfo]::new($localPath.Substring(0, 3))
    if ($volume.DriveType -in @([IO.DriveType]::Fixed, [IO.DriveType]::Removable) -and
        $volume.DriveFormat -eq 'NTFS') { $localPath }
}

function Initialize-CampAtlasToolCompression {
    if ('CampAtlas.ToolFileCompression' -as [type]) { return }
    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32.SafeHandles;

namespace CampAtlas
{
    public static class ToolFileCompression
    {
        private const uint CreateNew = 1;
        private const uint OpenExisting = 3;
        private const uint OpenReparsePoint = 0x00200000;
        private const uint BackupSemantics = 0x02000000;
        private const uint DirectoryAttribute = 0x10;
        private const uint ReparseAttribute = 0x400;
        private const uint IneligibleAttributes = 0x5E11; // Read-only, directory, sparse, reparse, compressed, offline, encrypted.
        private const uint ReadAttributes = 0x80;
        private const uint ReadWriteAccess = 0xC0000000;
        private const uint ShareRead = 1;
        private const uint ShareWrite = 2;
        private const uint FileProvider = 2;
        private const uint Xpress4K = 0;
        private const uint Xpress8K = 2;
        private const long MinimumFileSize = 128 * 1024;
        private const string LayoutReceipt = "storage-wof-v1.done";

        [StructLayout(LayoutKind.Sequential)]
        private struct FileInfoByHandle
        {
            internal uint Attributes;
            internal System.Runtime.InteropServices.ComTypes.FILETIME Created;
            internal System.Runtime.InteropServices.ComTypes.FILETIME Accessed;
            internal System.Runtime.InteropServices.ComTypes.FILETIME Written;
            internal uint VolumeSerial, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct CompressionInfo
        {
            internal uint Algorithm;
            internal uint Flags;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security,
            uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out FileInfoByHandle file);

        [DllImport("kernel32.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern bool SetFileTime(SafeFileHandle handle,
            ref System.Runtime.InteropServices.ComTypes.FILETIME created,
            ref System.Runtime.InteropServices.ComTypes.FILETIME accessed,
            ref System.Runtime.InteropServices.ComTypes.FILETIME written);

        [DllImport("wofutil.dll")]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int WofSetFileDataLocation(SafeFileHandle handle, uint provider,
            ref CompressionInfo compression, uint size);

        [DllImport("wofutil.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        private static extern int WofIsExternalFile(string path, [MarshalAs(UnmanagedType.Bool)] out bool external,
            IntPtr provider, IntPtr externalFileInfo, IntPtr bufferLength);

        private static bool PinDirectory(string path, Dictionary<string, SafeFileHandle> pinned, ref uint serial)
        {
            if (pinned.ContainsKey(path)) return true;
            var handle = CreateFileW(path, ReadAttributes, ShareRead | ShareWrite, IntPtr.Zero,
                OpenExisting, OpenReparsePoint | BackupSemantics, IntPtr.Zero);
            FileInfoByHandle info;
            if (handle.IsInvalid || !GetFileInformationByHandle(handle, out info) ||
                (info.Attributes & (DirectoryAttribute | ReparseAttribute)) != DirectoryAttribute ||
                (pinned.Count > 0 && info.VolumeSerial != serial))
            {
                handle.Dispose();
                return false;
            }
            serial = info.VolumeSerial;
            // Keep the checked directories open without delete sharing while using their paths.
            pinned.Add(path, handle);
            return true;
        }

        private static string PinChild(string root, string relative, Dictionary<string, SafeFileHandle> pinned,
            ref uint serial)
        {
            string directory = root;
            foreach (var part in relative.Split('\\'))
            {
                if (part.Length == 0) continue;
                if (part == "." || part == ".." || part.EndsWith(".") || part.EndsWith(" ")) return null;
                directory = Path.Combine(directory, part);
                if (!PinDirectory(directory, pinned, ref serial)) return null;
            }
            return directory;
        }

        private enum Outcome { Skipped, Compressed, Locked }

        private static bool SharingFailure(int result)
        {
            return result == unchecked((int)0x80070020) || result == unchecked((int)0x80070021);
        }

        private static void CompleteLayout(string root)
        {
            using (var marker = CreateFileW(Path.Combine(root, LayoutReceipt), ReadWriteAccess, ShareRead,
                IntPtr.Zero, CreateNew, OpenReparsePoint, IntPtr.Zero)) { }
        }

        private static bool CanCompress(FileInfo candidate)
        {
            string extension = candidate.Extension.ToLowerInvariant();
            return (extension == ".dll" || extension == ".exe" || extension == ".pyd") &&
                (candidate.Attributes & (FileAttributes)IneligibleAttributes) == 0 &&
                candidate.Length >= MinimumFileSize;
        }

        private static bool MatchesPublisherFile(SafeFileHandle handle, string expectedHash)
        {
            // Keep the original write handle open from verification through compression.
            using (var reader = new FileStream(new SafeFileHandle(handle.DangerousGetHandle(), false), FileAccess.Read))
            using (var sha256 = SHA256.Create())
            {
                string actualHash = BitConverter.ToString(sha256.ComputeHash(reader)).Replace("-", "");
                return String.Equals(actualHash, expectedHash, StringComparison.OrdinalIgnoreCase);
            }
        }

        private static Outcome CompressFile(FileInfo candidate, uint serial, ref CompressionInfo compression,
            string expectedHash)
        {
            if (!CanCompress(candidate)) return Outcome.Skipped;
            if (expectedHash != null)
            {
                // WOF-backed files can appear as ordinary files through the Win32 attribute APIs.
                bool external;
                int status = WofIsExternalFile(candidate.FullName, out external, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
                if (SharingFailure(status)) return Outcome.Locked;
                if (status != 0 || external) return Outcome.Skipped;
            }
            using (var handle = CreateFileW(candidate.FullName, ReadWriteAccess, ShareRead, IntPtr.Zero,
                OpenExisting, OpenReparsePoint, IntPtr.Zero))
            {
                if (handle.IsInvalid)
                {
                    int error = Marshal.GetLastWin32Error();
                    return error == 32 || error == 33 ? Outcome.Locked : Outcome.Skipped;
                }
                FileInfoByHandle info;
                if (!GetFileInformationByHandle(handle, out info) || info.VolumeSerial != serial ||
                    info.Links != 1 || (info.Attributes & IneligibleAttributes) != 0 ||
                    (((long)info.SizeHigh << 32) | info.SizeLow) < MinimumFileSize)
                    return Outcome.Skipped;
                if (expectedHash != null)
                {
                    FileInfoByHandle current;
                    if (!MatchesPublisherFile(handle, expectedHash) ||
                        !GetFileInformationByHandle(handle, out current) || current.Links != 1)
                        return Outcome.Skipped;
                }
                int result = WofSetFileDataLocation(handle, FileProvider, ref compression, 8);
                if (SharingFailure(result)) return Outcome.Locked;
                if (result != 0) return Outcome.Skipped;
                if (expectedHash != null)
                    SetFileTime(handle, ref info.Created, ref info.Accessed, ref info.Written);
                return Outcome.Compressed;
            }
        }

        private static int CompressFiles(string directory, uint serial, uint algorithm)
        {
            int completed = 0;
            var compression = new CompressionInfo { Algorithm = algorithm, Flags = 0 };
            foreach (var candidate in new DirectoryInfo(directory).EnumerateFiles())
            {
                if (CompressFile(candidate, serial, ref compression, null) == Outcome.Compressed) completed++;
            }
            return completed;
        }

        public static int OptimizeInstalled(string toolsPath, string runtimeName, string layout,
            string[] filePaths, string[] fileHashes)
        {
            var pinned = new Dictionary<string, SafeFileHandle>(StringComparer.OrdinalIgnoreCase);
            uint serial = 0;
            int completed = 0;
            bool retry = false;
            var compression = new CompressionInfo { Algorithm = layout == "DotNet" ? Xpress8K : Xpress4K };
            try
            {
                string volume = @"\\?\" + toolsPath.Substring(0, 3);
                string runtime = PinChild(volume, toolsPath.Substring(3) + @"\" + runtimeName, pinned, ref serial);
                if (runtime == null) return 0;
                if (File.Exists(Path.Combine(runtime, LayoutReceipt))) return 0;
                for (int index = 0; index < filePaths.Length; index++)
                {
                    string relative = filePaths[index].Replace('/', '\\');
                    if (Path.IsPathRooted(relative) || relative.Contains(":")) continue;
                    string folder = PinChild(runtime, Path.GetDirectoryName(relative), pinned, ref serial);
                    if (folder == null) continue;
                    var candidate = new FileInfo(Path.Combine(folder, Path.GetFileName(relative)));
                    string expectedHash = fileHashes[index];
                    if (!candidate.Exists || expectedHash == null || expectedHash.Length != 64) continue;
                    Outcome result = CompressFile(candidate, serial, ref compression, expectedHash);
                    if (result == Outcome.Compressed) completed++;
                    if (result == Outcome.Locked) retry = true;
                }
                // A running old launcher can keep binaries busy. Retry only on a later explicit install.
                if (!retry) CompleteLayout(runtime);
                return completed;
            }
            finally
            {
                foreach (var handle in pinned.Values) handle.Dispose();
            }
        }

        public static int Optimize(string localPath, string layout)
        {
            var pinned = new Dictionary<string, SafeFileHandle>(StringComparer.OrdinalIgnoreCase);
            uint serial = 0;
            int completed = 0;
            string volume = @"\\?\" + localPath.Substring(0, 3);
            try
            {
                string stage = PinChild(volume, localPath.Substring(3), pinned, ref serial);
                if (stage == null) return 0;
                if (File.Exists(Path.Combine(stage, LayoutReceipt))) return 0;
                bool dotnet = String.Equals(layout, "DotNet", StringComparison.OrdinalIgnoreCase);
                uint algorithm = dotnet ? Xpress8K : Xpress4K;
                completed += CompressFiles(stage, serial, algorithm);
                if (dotnet)
                {
                    foreach (var parent in new[] { @"host\fxr", @"shared\Microsoft.NETCore.App" })
                    {
                        string folder = PinChild(stage, parent, pinned, ref serial);
                        if (folder == null) continue;
                        foreach (string versionPath in Directory.EnumerateDirectories(folder))
                        {
                            Version version;
                            string name = Path.GetFileName(versionPath);
                            if (!Version.TryParse(name, out version)) continue;
                            string versionFolder = PinChild(folder, name, pinned, ref serial);
                            if (versionFolder != null)
                                completed += CompressFiles(versionFolder, serial, algorithm);
                        }
                    }
                }
                else
                {
                    var folders = String.Equals(layout, "Python", StringComparison.OrdinalIgnoreCase) ?
                        new[] { @"packages\PIL", @"packages\pillow.libs" } :
                        new[] { "Packed", @"Packed\Tools" };
                    foreach (var relative in folders)
                    {
                        string folder = PinChild(stage, relative, pinned, ref serial);
                        if (folder != null)
                            completed += CompressFiles(folder, serial, algorithm);
                    }
                }
                // The receipt moves with the verified staging tree into the private runtime path.
                CompleteLayout(stage);
                return completed;
            }
            finally
            {
                foreach (var handle in pinned.Values) handle.Dispose();
            }
        }
    }
}
'@
}

function Optimize-CampAtlasTools {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory, Position = 0)][string] $Stage,
        [Parameter(Mandatory)][ValidateSet('Python', 'LSLib', 'DotNet')][string] $Layout
    )

    # The caller owns this new staging tree and has already verified its publisher files.
    try {
        $localPath = Get-CampAtlasCompressionPath $Stage
        if (!$localPath) { return }
        Initialize-CampAtlasToolCompression
        $completed = [CampAtlas.ToolFileCompression]::Optimize($localPath, $Layout)
        Write-Verbose "Windows file compression completed for $completed $Layout tool files."
    } catch {
        # Compression is optional. A rejected or unavailable file provider does not invalidate the stage.
        Write-Verbose "Windows file compression unavailable for $Layout tools. $($_.Exception.Message)"
    }
}

function Optimize-CampAtlasInstalledTools {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string] $ToolsRoot,
        [string] $Python,
        [string] $Library,
        [string] $DotNetRoot
    )

    # Only the successfully resolved private copies from explicit installation are eligible.
    try {
        $toolsPath = Get-CampAtlasCompressionPath $ToolsRoot.TrimEnd('\')
        if (!$toolsPath) { return }
        $privatePrefix = $toolsPath + '\'
        $layouts = @(
            @{ Name = 'Python'; Path = $Python; Leaf = '\python.exe'; Version = 'python-3.13.17-embed' },
            @{ Name = 'LSLib'; Path = $Library; Leaf = '\Packed\Tools'; Version = 'lslib-1.20.4' },
            @{ Name = 'DotNet'; Path = $DotNetRoot; Version = 'dotnet-10.0.15' }
        )
        foreach ($layout in $layouts) {
            $path = [string] $layout.Path
            if ($path.StartsWith('\\?\')) { $path = $path.Substring(4) }
            if (!$path.StartsWith($privatePrefix, [StringComparison]::OrdinalIgnoreCase)) { continue }
            if ($layout.Leaf) {
                if (!$path.EndsWith($layout.Leaf, [StringComparison]::OrdinalIgnoreCase)) { continue }
                $path = $path.Substring(0, $path.Length - $layout.Leaf.Length)
            }
            $name = $path.Substring($privatePrefix.Length)
            if ($name -notmatch ('^' + [regex]::Escape($layout.Version) + '(-([a-f0-9]{16}|[a-f0-9]{32}))?$')) { continue }
            if ([IO.File]::Exists('\\?\' + $path + '\storage-wof-v1.done')) { continue }

            $files = [Collections.Generic.List[string]]::new()
            $hashes = [Collections.Generic.List[string]]::new()
            switch ($layout.Name) {
                'DotNet' {
                    $manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'dotnet-10.0.15-files.json') -Raw |
                        ConvertFrom-Json
                    foreach ($package in $manifest.packages.PSObject.Properties) {
                        foreach ($member in $package.Value.files.PSObject.Properties) {
                            $files.Add($member.Value[0])
                            $hashes.Add($member.Value[1])
                        }
                    }
                }
                default {
                    # Python and Pillow paths come from the pinned embeddable ZIP and x64 wheel.
                    $manifestName = if ($layout.Name -eq 'LSLib') { 'lslib-1.20.4-sha256.json' }
                        else { 'python-3.13.17-compressible-files.json' }
                    $manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot $manifestName) -Raw | ConvertFrom-Json
                    foreach ($member in $manifest.PSObject.Properties) {
                        $relative = if ($layout.Name -eq 'LSLib') { 'Packed\Tools\' + $member.Name } else { $member.Name }
                        $files.Add($relative)
                        $hashes.Add($member.Value)
                    }
                }
            }

            Initialize-CampAtlasToolCompression
            $completed = [CampAtlas.ToolFileCompression]::OptimizeInstalled(
                $toolsPath, $name, $layout.Name, $files.ToArray(), $hashes.ToArray())
            Write-Verbose "Windows file compression completed for $completed installed $($layout.Name) files."
        }
    } catch {
        Write-Verbose "Windows file compression unavailable for installed tools. $($_.Exception.Message)"
    }
}
