using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Cache;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

internal static class MapLaunch
{
    internal const string SettingsName = "beta-settings.json";
    private const string LaunchRecordName = "desktop-launch.json";
    private const int WaitMilliseconds = 35000;
    private const int ReuseMilliseconds = 175;
    private const int MaxJsonBytes = 65536;

    private sealed class VerifiedMap
    {
        public readonly Uri Address;
        public readonly Uri ScreensAddress;
        public readonly string ViewIdentity;
        internal readonly string Storage, Campaign;
        internal readonly bool ExplicitCampaign;

        internal VerifiedMap(string origin, string package, string storage, string campaign, bool named)
        {
            string query = named ? "?campaign=" + Uri.EscapeDataString(campaign) : "";
            Address = new Uri(origin + "/" + query + "#atlas");
            ScreensAddress = new Uri(origin + "/screens" + query);
            ViewIdentity = package + "\0" + storage + "\0" + campaign;
            Storage = storage;
            Campaign = campaign;
            ExplicitCampaign = named;
        }
    }

    internal static void Open(string app, string configRoot, int port, byte[] installSettings, bool autoPort, bool screens = false)
    {
        var map = LocateMap(app, configRoot, port, installSettings, autoPort);
        if (screens)
        {
            using (Process.Start(new ProcessStartInfo(map.ScreensAddress.AbsoluteUri) { UseShellExecute = true })) { }
        }
        else DesktopWindow.Open(map.Address, configRoot, map.ViewIdentity);
    }

    private static VerifiedMap LocateMap(string app, string configRoot, int port, byte[] installSettings, bool autoPort)
    {
        if (port < 1 || port > 65535) throw new ArgumentOutOfRangeException("port");
        app = Path.GetFullPath(app);
        configRoot = Path.GetFullPath(configRoot);
        string packageId;
        using (var manifest = File.OpenRead(Path.Combine(app, "SHA256SUMS.txt")))
        using (var sha = SHA256.Create())
            packageId = BitConverter.ToString(sha.ComputeHash(manifest)).Replace("-", "").ToLowerInvariant();

        var clock = Stopwatch.StartNew();
        byte[] current = ReadInstallSettings(configRoot, clock);
        string key = LaunchKey(app, configRoot, packageId, port, autoPort, current, clock);
        VerifiedMap map = null;
        if (current != null && (installSettings == null || current.SequenceEqual(installSettings)))
        {
            if (key != null)
            {
                var record = ReadLocalJson(Path.Combine(configRoot, LaunchRecordName), clock);
                object version;
                if (record != null && record.TryGetValue("version", out version) && version is int &&
                    (int)version == 1 && Field(record, "key") == key)
                {
                    map = FindExistingMap(configRoot, port, packageId, autoPort, record, clock);
                    if (map != null && key == CurrentLaunchKey(app, configRoot, packageId, port, autoPort)) return map;
                    map = null;
                }
            }
            // Only Setup can vouch for desktopLaunch having been recomputed from these exact settings.
            if (installSettings != null)
            {
                var settings = ParseJson(installSettings);
                object version, selection;
                if (settings != null && settings.TryGetValue("version", out version) && version is int &&
                    (int)version == 1 && settings.TryGetValue("desktopLaunch", out selection))
                    map = FindExistingMap(configRoot, port, packageId, autoPort, selection as Dictionary<string, object>, clock);
                if (map != null)
                {
                    byte[] after = ReadInstallSettings(configRoot, clock);
                    if (after == null || !after.SequenceEqual(installSettings)) map = null;
                }
            }
        }

        map = map ?? StartMap(app, configRoot, port, packageId, autoPort);
        if (key != null && key == CurrentLaunchKey(app, configRoot, packageId, port, autoPort))
            WriteLaunchRecord(configRoot, key, map);
        return map;
    }

    private static string CurrentLaunchKey(string app, string configRoot, string packageId, int port, bool autoPort)
    {
        var clock = Stopwatch.StartNew();
        return LaunchKey(app, configRoot, packageId, port, autoPort, ReadInstallSettings(configRoot, clock), clock);
    }

    private static string LaunchKey(string app, string configRoot, string packageId, int port, bool autoPort,
        byte[] bytes, Stopwatch clock)
    {
        if (bytes == null) return null;
        var settings = ParseJson(bytes);
        object version, currentGameFirst;
        if (settings == null || !settings.TryGetValue("version", out version) || !(version is int) || (int)version != 1)
            return null;
        string data = Field(settings, "dataDir");
        if (String.IsNullOrEmpty(data) || !File.Exists(Field(settings, "python"))) return null;
        settings.TryGetValue("currentGameFirst", out currentGameFirst);
        if (currentGameFirst != null && !(currentGameFirst is bool)) return null;
        bool named = !String.IsNullOrEmpty(Field(settings, "campaign")) && !Object.Equals(currentGameFirst, true);

        try
        {
            string registry = named ? Field(settings, "profiles") : Path.Combine(data, "current-game", "campaigns.json");
            if (named && (String.IsNullOrEmpty(registry) || !File.Exists(Field(settings, "snapshot")))) return null;
            string registryKey = "";
            // The registry selects the default feed at server startup. The snapshot itself updates while playing.
            if (named || File.Exists(registry))
            {
                byte[] contents = ReadLocalBytes(registry, clock);
                if (contents == null) return null;
                registryKey = Digest(contents);
            }
            string localData = Environment.GetEnvironmentVariable("LOCALAPPDATA") ??
                Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            return Digest(Encoding.UTF8.GetBytes(String.Join("\0", packageId, app, configRoot, localData,
                port.ToString(CultureInfo.InvariantCulture), autoPort.ToString(), Digest(bytes), registryKey)));
        }
        catch (ArgumentException) { return null; }
        catch (NotSupportedException) { return null; }
    }

    private static VerifiedMap FindExistingMap(string configRoot, int port, string packageId, bool autoPort,
        Dictionary<string, object> launch, Stopwatch clock)
    {
        object value;
        if (launch == null) return null;
        string storage = Field(launch, "storageKey");
        string campaign = Field(launch, "campaign");
        if (!Regex.IsMatch(storage ?? "", @"\A[0-9a-f]{64}\z") || String.IsNullOrWhiteSpace(campaign) ||
            campaign.Length > 256 || !launch.TryGetValue("explicitCampaign", out value) || !(value is bool)) return null;
        bool explicitCampaign = (bool)value;

        IPEndPoint[] listeners;
        try { listeners = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners(); }
        catch (NetworkInformationException) { return null; }
        int recordedPort = autoPort ? ReadEndpointPort(configRoot, packageId, storage, campaign, clock) : 0;
        if (recordedPort != 0 && recordedPort != port)
        {
            var recorded = VerifyEndpoint(recordedPort, packageId, storage, campaign, explicitCampaign, listeners, clock);
            if (recorded != null) return recorded;
        }
        return autoPort && IsScreenPort(port) ? null :
            VerifyEndpoint(port, packageId, storage, campaign, explicitCampaign, listeners, clock);
    }

    private static VerifiedMap VerifyEndpoint(int port, string packageId, string storage, string campaign,
        bool explicitCampaign, IPEndPoint[] listeners, Stopwatch clock)
    {
        if (!Array.Exists(listeners, address => address.Port == port && IPAddress.Loopback.Equals(address.Address))) return null;
        string origin = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);
        var identity = ReadIdentity(origin, clock, ReuseMilliseconds);
        if (!MatchesMap(identity, packageId, storage, campaign, explicitCampaign)) return null;
        try { return new VerifiedMap(origin, packageId, storage, campaign, explicitCampaign); }
        catch (UriFormatException) { return null; }
    }

    private static int ReadEndpointPort(string configRoot, string packageId, string storage, string campaign, Stopwatch clock)
    {
        // server.py records automatic desktop ports using the verified map selection.
        string key = Digest(Encoding.UTF8.GetBytes(String.Join("\0", packageId, storage, campaign)));
        var record = ReadLocalJson(Path.Combine(configRoot, "desktop-endpoints", key + ".json"), clock);
        object version, port;
        if (record == null || !record.TryGetValue("version", out version) || !(version is int) || (int)version != 1 ||
            Field(record, "packageId") != packageId || Field(record, "storageKey") != storage ||
            Field(record, "campaign") != campaign || !record.TryGetValue("port", out port) || !(port is int) ||
            (int)port < 1 || (int)port > 65535 || IsScreenPort((int)port)) return 0;
        return (int)port;
    }

    private static bool IsScreenPort(int port)
    {
        return port == 48744 || port == 48745;
    }

    private static void WriteLaunchRecord(string configRoot, string key, VerifiedMap map)
    {
        string path = Path.Combine(configRoot, LaunchRecordName);
        string temporary = Path.Combine(configRoot, ".desktop-launch-" + Guid.NewGuid().ToString("N"));
        try
        {
            var bytes = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(new
            {
                version = 1, key, storageKey = map.Storage, campaign = map.Campaign, explicitCampaign = map.ExplicitCampaign
            }));
            using (var stream = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                stream.Write(bytes, 0, bytes.Length);
            const int replaceExisting = 1;
            MoveFileEx(temporary, path, replaceExisting);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        finally
        {
            try { File.Delete(temporary); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool MoveFileEx(string pending, string destination, int flags);

    private static string Digest(byte[] bytes)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
    }

    internal static byte[] ReadInstallSettings(string configRoot)
    {
        return ReadInstallSettings(configRoot, Stopwatch.StartNew());
    }

    private static byte[] ReadInstallSettings(string configRoot, Stopwatch clock)
    {
        return ReadLocalBytes(Path.Combine(configRoot, SettingsName), clock);
    }

    private static Dictionary<string, object> ReadLocalJson(string path, Stopwatch clock)
    {
        byte[] bytes = ReadLocalBytes(path, clock);
        return bytes == null ? null : ParseJson(bytes);
    }

    private static byte[] ReadLocalBytes(string path, Stopwatch clock)
    {
        try
        {
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete))
                return ReadBytes(stream, clock, ReuseMilliseconds);
        }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
    }

    private static VerifiedMap StartMap(string app, string configRoot, int port, string packageId, bool autoPort)
    {
        string readyPath = Path.Combine(configRoot, ".map-ready-" + Guid.NewGuid().ToString("N") + ".json");
        try
        {
            using (var host = Process.Start(HostStart(app, configRoot, readyPath, port, autoPort)))
            {
                if (host == null) throw new InvalidOperationException("Windows could not start the Camp Atlas map.");
                return WaitForMap(host, readyPath, port, packageId, autoPort);
            }
        }
        finally
        {
            try { File.Delete(readyPath); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    private static ProcessStartInfo HostStart(string app, string configRoot, string readyPath, int port, bool autoPort)
    {
        string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
        string command = "$ErrorActionPreference = 'Stop'; " +
            "if (!(Get-ExecutionPolicy -List | Where-Object ExecutionPolicy -ne Undefined)) " +
            "{ Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force }; " +
            "& $env:CAMP_ATLAS_MAP_SCRIPT -Mode Play -NoOpen -ReadyFile $env:CAMP_ATLAS_MAP_READY " +
            "-Port ([int] $env:CAMP_ATLAS_MAP_PORT)" + (autoPort ? " -AutoPort" : "") + "; exit $LASTEXITCODE";
        var start = new ProcessStartInfo(powershell,
            "-NoLogo -NoProfile -NonInteractive -Command \"" + command + "\"")
        {
            WorkingDirectory = app,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden,
            UseShellExecute = false
        };
        start.EnvironmentVariables["PSModulePath"] = Path.Combine(Path.GetDirectoryName(powershell), "Modules");
        start.EnvironmentVariables["CAMP_ATLAS_CONFIG_DIR"] = configRoot;
        start.EnvironmentVariables["CAMP_ATLAS_MAP_SCRIPT"] = Path.Combine(app, @"companion\beta\Run-CampAtlas.ps1");
        start.EnvironmentVariables["CAMP_ATLAS_MAP_READY"] = readyPath;
        start.EnvironmentVariables["CAMP_ATLAS_MAP_PORT"] = port.ToString(CultureInfo.InvariantCulture);
        return start;
    }

    private static VerifiedMap WaitForMap(Process host, string readyPath, int preferredPort, string packageId, bool autoPort)
    {
        var clock = Stopwatch.StartNew();
        while (clock.ElapsedMilliseconds < WaitMilliseconds)
        {
            var receipt = ReadReceipt(readyPath, clock);
            if (receipt != null)
            {
                string url = Field(receipt, "url");
                string storage = Field(receipt, "storageKey");
                string campaign = Field(receipt, "campaign");
                object number, named;
                if (!receipt.TryGetValue("port", out number) || !(number is int) ||
                    !receipt.TryGetValue("explicitCampaign", out named) || !(named is bool) ||
                    String.IsNullOrWhiteSpace(campaign) || campaign.Length > 256 ||
                    Field(receipt, "packageId") != packageId || !Regex.IsMatch(storage ?? "", @"\A[0-9a-f]{64}\z"))
                    throw new InvalidDataException("Camp Atlas reported an unexpected local map address or installation.");
                int port = (int)number;
                bool explicitCampaign = (bool)named;
                if (port < 1 || port > 65535 || (autoPort && IsScreenPort(port)) || (port != preferredPort && !autoPort))
                    throw new InvalidDataException("The map did not confirm an allowed desktop port.");
                string origin = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);
                // Match Play's form-encoded selector, then build our own navigation target.
                if (!IsReportedAtlasUrl(url, origin, campaign, explicitCampaign))
                    throw new InvalidDataException("The map address does not match the selected campaign.");
                var identity = ReadIdentity(origin, clock, WaitMilliseconds);
                if (identity != null)
                {
                    if (!MatchesMap(identity, packageId, storage, campaign, explicitCampaign))
                        throw new InvalidDataException("The local viewer did not confirm the selected installation and campaign.");
                    return new VerifiedMap(origin, packageId, storage, campaign, explicitCampaign);
                }
            }
            if (host.HasExited && host.ExitCode != 0)
                throw new InvalidOperationException(autoPort
                    ? "Camp Atlas could not start a local map for the selected campaign."
                    : "Camp Atlas could not open the selected map on port " + preferredPort.ToString(CultureInfo.InvariantCulture) + ".");
            int remaining = (int) (WaitMilliseconds - clock.ElapsedMilliseconds);
            if (remaining > 0) Thread.Sleep(Math.Min(remaining, 125));
        }
        throw new TimeoutException("Camp Atlas did not confirm that its local map was ready. Try Open Map again.");
    }

    private static bool IsReportedAtlasUrl(string url, string origin, string campaign, bool explicitCampaign)
    {
        if (!explicitCampaign) return url == origin + "/#atlas";
        const string view = "#atlas";
        string prefix = origin + "/?campaign=";
        if (url == null || !url.StartsWith(prefix, StringComparison.Ordinal) ||
            !url.EndsWith(view, StringComparison.Ordinal)) return false;
        string value = url.Substring(prefix.Length, url.Length - prefix.Length - view.Length);
        return value.IndexOf('&') < 0 && value.IndexOf('#') < 0 && WebUtility.UrlDecode(value) == campaign;
    }

    private static Dictionary<string, object> ReadReceipt(string path, Stopwatch clock)
    {
        try
        {
            using (var stream = File.OpenRead(path)) return ReadJson(stream, clock, WaitMilliseconds);
        }
        catch (IOException) { return null; }
    }

    private static Dictionary<string, object> ReadIdentity(string origin, Stopwatch clock, int budgetMilliseconds)
    {
        int timeout = (int) Math.Min(1000, budgetMilliseconds - clock.ElapsedMilliseconds);
        if (timeout <= 0) return null;
        var request = WebRequest.CreateHttp(origin + "/api/identity");
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        request.KeepAlive = false;
        request.Timeout = timeout;
        request.ReadWriteTimeout = timeout;
        request.CachePolicy = new RequestCachePolicy(RequestCacheLevel.NoCacheNoStore);
        try
        {
            using (var response = (HttpWebResponse) request.GetResponse())
            {
                if (response.StatusCode != HttpStatusCode.OK) return null;
                using (var stream = response.GetResponseStream()) return ReadJson(stream, clock, budgetMilliseconds);
            }
        }
        catch (WebException error)
        {
            using (error.Response) { }
            return null;
        }
        catch (IOException) { return null; }
    }

    private static Dictionary<string, object> ReadJson(Stream stream, Stopwatch clock, int budgetMilliseconds)
    {
        byte[] bytes = ReadBytes(stream, clock, budgetMilliseconds);
        return bytes == null ? null : ParseJson(bytes);
    }

    private static byte[] ReadBytes(Stream stream, Stopwatch clock, int budgetMilliseconds)
    {
        using (var body = new MemoryStream())
        {
            var buffer = new byte[4096];
            while (body.Length <= MaxJsonBytes)
            {
                int remaining = (int) (budgetMilliseconds - clock.ElapsedMilliseconds);
                if (remaining <= 0) return null;
                if (stream.CanTimeout) stream.ReadTimeout = Math.Min(remaining, 1000);
                int count = stream.Read(buffer, 0, buffer.Length);
                if (count != 0) { body.Write(buffer, 0, count); continue; }
                return body.ToArray();
            }
        }
        return null;
    }

    private static Dictionary<string, object> ParseJson(byte[] bytes)
    {
        try
        {
            var serializer = new JavaScriptSerializer { MaxJsonLength = MaxJsonBytes, RecursionLimit = 12 };
            return serializer.DeserializeObject(Encoding.UTF8.GetString(bytes)) as Dictionary<string, object>;
        }
        catch (ArgumentException) { return null; }
        catch (InvalidOperationException) { return null; }
    }

    private static bool MatchesMap(Dictionary<string, object> identity, string packageId, string storageKey,
        string campaign, bool explicitCampaign)
    {
        object value;
        if (identity == null || Field(identity, "application") != "bg3-camp-atlas" ||
            !identity.TryGetValue("version", out value) || !(value is int) || (int)value != 2 ||
            Field(identity, "packageId") != packageId || Field(identity, "storageKey") != storageKey ||
            !identity.TryGetValue("campaigns", out value)) return false;
        var campaigns = value as Dictionary<string, object>;
        return campaigns != null && Field(campaigns, campaign) != null &&
            (explicitCampaign || Field(identity, "defaultCampaign") == campaign);
    }

    private static string Field(Dictionary<string, object> value, string name)
    {
        object result;
        return value.TryGetValue(name, out result) ? result as string : null;
    }
}
