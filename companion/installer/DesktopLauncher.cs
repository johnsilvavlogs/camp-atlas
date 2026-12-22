using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class DesktopLauncher
{
    internal const string FileName = "Camp Atlas.exe";
    internal const string ScreensArgument = "--screens";

    [STAThread]
    public static int Main(string[] args)
    {
        bool screens = args.Length == 1 && args[0] == ScreensArgument;
        try
        {
            var activation = DesktopActivation.Read(AppDomain.CurrentDomain.BaseDirectory);
            MapLaunch.Open(activation.App, activation.ConfigRoot, activation.Port, null, activation.AutoPort, screens);
            return 0;
        }
        catch (Exception error)
        {
            string view = screens ? "the screens page" : "the map";
            MessageBox.Show("Camp Atlas could not open " + view + ".\n\n" + error.Message +
                "\n\nIf the problem persists, run Camp Atlas Setup again.",
                "Camp Atlas", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}

internal sealed class DesktopActivation
{
    internal const string FileName = "current-map.json";
    internal const string Runner = @"companion\beta\Run-CampAtlas.ps1";
    internal const string ManifestName = "SHA256SUMS.txt";
    private const int Schema = 1;
    private const int MaxDescriptorBytes = 32768;
    private const int MaxManifestBytes = 262144;
    private const string VersionNamePattern =
        @"\A[0-9]{1,5}(\.[0-9]{1,5}){2}(-(alpha|beta|rc)\.[0-9]{1,5})?-[0-9a-f]{12}(-repair-[0-9a-f]{8})?\z";
    private const string DigestPattern = @"\A[0-9a-f]{64}\z";

    internal readonly string App, ConfigRoot;
    internal readonly int Port;
    internal readonly bool AutoPort;
    private readonly string packageId;

    private DesktopActivation(string app, string configRoot, string packageId, int port, bool autoPort)
    {
        App = app;
        ConfigRoot = configRoot;
        this.packageId = packageId;
        Port = port;
        AutoPort = autoPort;
    }

    internal static DesktopActivation Create(string programRoot, string app, string configRoot, int port, bool autoPort)
    {
        string checkedApp = ResolveVersion(programRoot, Path.GetFileName(app));
        if (!String.Equals(checkedApp, app, StringComparison.OrdinalIgnoreCase)) throw Invalid();
        return new DesktopActivation(app, CheckConfigRoot(configRoot), VerifyPackage(app, null), port, autoPort);
    }

    internal static DesktopActivation Read(string programRoot)
    {
        RequireRegularPath(programRoot, true);
        string descriptor = Path.Combine(programRoot, FileName);
        RequireRegularPath(descriptor, false);
        var data = new JavaScriptSerializer().DeserializeObject(
            new UTF8Encoding(false, true).GetString(ReadSmallFile(descriptor, MaxDescriptorBytes))) as Dictionary<string, object>;
        object version, port, autoPort;
        if (data == null || !data.TryGetValue("schema", out version) || !(version is int) || (int)version != Schema ||
            !data.TryGetValue("port", out port) || !(port is int) || (int)port < 1 || (int)port > 65535 ||
            !data.TryGetValue("autoPort", out autoPort) || !(autoPort is bool))
            throw Invalid();

        string app = ResolveVersion(programRoot, Field(data, "versionDirectory"));
        string packageId = Field(data, "packageId");
        if (!Regex.IsMatch(packageId, DigestPattern)) throw Invalid();
        VerifyPackage(app, packageId);
        return new DesktopActivation(app, CheckConfigRoot(Field(data, "configRoot")), packageId, (int)port, (bool)autoPort);
    }

    internal byte[] Encode()
    {
        byte[] bytes = new UTF8Encoding(false).GetBytes(new JavaScriptSerializer().Serialize(new
        {
            schema = Schema,
            versionDirectory = Path.GetFileName(App),
            packageId,
            configRoot = ConfigRoot,
            port = Port,
            autoPort = AutoPort
        }));
        if (bytes.Length > MaxDescriptorBytes) throw Invalid();
        return bytes;
    }

    internal static bool IsVersionName(string name)
    {
        return Regex.IsMatch(name ?? "", VersionNamePattern);
    }

    internal static void RequireRegularPath(string path, bool directory)
    {
        FileAttributes expected = directory ? FileAttributes.Directory : 0;
        if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != expected)
            throw Invalid();
    }

    private static string ResolveVersion(string programRoot, string name)
    {
        if (!IsVersionName(name)) throw Invalid();
        RequireRegularPath(programRoot, true);
        string versions = Path.Combine(programRoot, "versions");
        RequireRegularPath(versions, true);
        string app = Path.Combine(versions, name);
        RequireRegularPath(app, true);
        return app;
    }

    private static string CheckConfigRoot(string path)
    {
        if (String.IsNullOrWhiteSpace(path) || path.StartsWith(@"\\?\", StringComparison.Ordinal) ||
            path.StartsWith(@"\\.\", StringComparison.Ordinal)) throw Invalid();
        string fullPath = Path.GetFullPath(path);
        if (!String.Equals(path, fullPath, StringComparison.OrdinalIgnoreCase) || !Directory.Exists(fullPath))
            throw Invalid();
        return fullPath;
    }

    private static string VerifyPackage(string app, string expectedPackageId)
    {
        string manifest = Path.Combine(app, ManifestName);
        RequireRegularPath(manifest, false);
        byte[] manifestBytes = ReadSmallFile(manifest, MaxManifestBytes);
        using (var sha = SHA256.Create())
        {
            string packageId = Digest(sha.ComputeHash(manifestBytes));
            if (expectedPackageId != null && !String.Equals(packageId, expectedPackageId, StringComparison.Ordinal))
                throw Invalid();

            string runnerHash = null;
            using (var lines = new StringReader(new UTF8Encoding(false, true).GetString(manifestBytes)))
            {
                const string runnerEntry = "  companion/beta/Run-CampAtlas.ps1";
                for (string line = lines.ReadLine(); line != null; line = lines.ReadLine())
                {
                    if (line.Length < 64 || line.Substring(64) != runnerEntry) continue;
                    if (runnerHash != null) throw Invalid();
                    runnerHash = line.Substring(0, 64);
                }
            }

            if (!Regex.IsMatch(runnerHash ?? "", DigestPattern)) throw Invalid();
            string runner = Path.Combine(app, Runner);
            RequireRegularPath(Path.Combine(app, "companion"), true);
            RequireRegularPath(Path.GetDirectoryName(runner), true);
            RequireRegularPath(runner, false);
            using (var stream = File.OpenRead(runner))
                if (!String.Equals(Digest(sha.ComputeHash(stream)), runnerHash, StringComparison.Ordinal)) throw Invalid();
            return packageId;
        }
    }

    private static byte[] ReadSmallFile(string path, int maximum)
    {
        using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete))
        {
            if (stream.Length <= 0 || stream.Length > maximum) throw Invalid();
            var bytes = new byte[(int)stream.Length];
            for (int offset = 0; offset < bytes.Length;)
            {
                int read = stream.Read(bytes, offset, bytes.Length - offset);
                if (read == 0) throw Invalid();
                offset += read;
            }
            return bytes;
        }
    }

    private static string Field(Dictionary<string, object> data, string name)
    {
        object value;
        return data.TryGetValue(name, out value) ? (value as string ?? "") : "";
    }

    private static string Digest(byte[] bytes)
    {
        return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
    }

    private static InvalidDataException Invalid()
    {
        return new InvalidDataException("The Camp Atlas installation is incomplete or its files have changed.");
    }
}
