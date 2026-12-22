using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using System.Xml;
using Microsoft.Win32;

internal static class Setup
{
    internal const string LogoPath = @"companion\web\camp-atlas.png";
    [STAThread]
    public static int Main(string[] args)
    {
        bool silent = Array.Exists(args, arg => arg.Equals("/quiet", StringComparison.OrdinalIgnoreCase) ||
                                                arg.Equals("/verify", StringComparison.OrdinalIgnoreCase));
        try
        {
            var options = new SetupOptions(args);
            if (options.Verify)
            {
                using (var payload = OpenPayload()) { ReadEntries(payload); }
                using (var launcher = Resource("DesktopLauncher"))
                    if (launcher.ReadByte() != 'M' || launcher.ReadByte() != 'Z')
                        throw new InvalidDataException("Camp Atlas Setup is missing the desktop launcher.");
                return 0;
            }
            var installer = new AtlasInstaller(options);
            if (options.Quiet)
            {
                string app = installer.Install(options.GameData, (message, detail) => { });
                if (!options.NoOpen) installer.OpenMap(app, true);
                return 0;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new SetupWindow(installer, options))
            {
                Application.Run(window);
                return window.Result;
            }
        }
        catch (Exception error)
        {
            if (silent) Console.Error.WriteLine(error.Message);
            else MessageBox.Show(error.Message, "Camp Atlas Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    internal static Stream Resource(string name)
    {
        var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("CampAtlas." + name);
        if (stream == null) throw new InvalidDataException("Camp Atlas Setup is missing required files. Download a fresh copy.");
        return stream;
    }

    internal static ZipArchive OpenPayload()
    {
        var stream = Resource("Payload");
        try
        {
            using (var sha = SHA256.Create())
            {
                string actual = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
                if (actual != Release.PayloadSha256)
                    throw new InvalidDataException("The Camp Atlas download failed its integrity check. Download a fresh copy.");
            }
            stream.Position = 0;
            return new ZipArchive(stream, ZipArchiveMode.Read);
        }
        catch
        {
            stream.Dispose();
            throw;
        }
    }

    internal static IDictionary<string, ZipArchiveEntry> ReadEntries(ZipArchive payload)
    {
        const string prefix = "Camp Atlas/";
        var entries = new Dictionary<string, ZipArchiveEntry>(StringComparer.OrdinalIgnoreCase);
        foreach (var entry in payload.Entries)
        {
            if (!entry.FullName.StartsWith(prefix, StringComparison.Ordinal))
                throw new InvalidDataException("The Camp Atlas package contains an unexpected path.");
            string path = entry.FullName.Substring(prefix.Length);
            foreach (string segment in path.Split('/'))
                if (segment.Length == 0 || segment.EndsWith(".") || segment.EndsWith(" ") ||
                    segment.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                    throw new InvalidDataException("The Camp Atlas package contains an invalid filename.");
            entries.Add(path.Replace('/', Path.DirectorySeparatorChar), entry);
        }
        foreach (string required in new[] { DesktopActivation.Runner, DesktopActivation.ManifestName, "Open Map.cmd", "Share Screen.cmd", LogoPath })
            if (!entries.ContainsKey(required)) throw new InvalidDataException("The Camp Atlas package is incomplete.");
        return entries;
    }
}

internal sealed class SetupOptions
{
    internal readonly bool Quiet, NoOpen, Verify;
    internal readonly string GameData, LocalAppData;
    internal readonly int Port = 48743;
    internal readonly bool AutoPort = true;

    internal SetupOptions(string[] args)
    {
        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i].ToLowerInvariant())
            {
                case "/quiet": Quiet = true; break;
                case "/noopen": NoOpen = true; break;
                case "/verify": Verify = true; break;
                case "/game-data": GameData = Path.GetFullPath(PathOption(args, ref i)); break;
                case "/local-app-data": LocalAppData = Path.GetFullPath(PathOption(args, ref i)); break;
                case "/port":
                    if (++i == args.Length || !Int32.TryParse(args[i], out Port) || Port < 1 || Port > 65535)
                        throw new ArgumentException("Choose a port in the range 1 to 65535.");
                    AutoPort = false;
                    break;
                default: throw new ArgumentException("Unrecognized setup option: " + args[i]);
            }
        }
    }

    private static string PathOption(string[] args, ref int i)
    {
        string option = args[i++];
        if (i == args.Length || String.IsNullOrWhiteSpace(args[i]))
            throw new ArgumentException("Provide a folder path after " + option + ".");
        return args[i];
    }
}

internal enum GameReadiness { Ready, NeedsFirstLaunch, NeedsExit }

internal sealed class AtlasInstaller
{
    private const string IconName = "Camp Atlas.ico";
    private const string GameFolderMessage = "Choose the Baldur’s Gate 3 installation folder or its Data folder.";
    private const string ProfileMods = "/save/region[@id='ModuleSettings']/node[@id='root']/children/node[@id='Mods']/children";
    private const string CampaignModule = "node[@id='ModuleShortDesc'][attribute[@id='Folder'][@value='GustavX']]" +
        "[attribute[@id='UUID'][@value='cb555efe-2d9e-131f-8195-a89329d218ea']]";
    private static readonly string[] GameProcesses = { "bg3", "bg3_dx11", "BG3ModManager" };
    private static readonly string PowerShellPath = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
    private readonly string programRoot, configRoot, menuRoot;
    private readonly string local, profilePath;
    private readonly int port;
    private readonly bool autoPort, isolated, interactive;
    private KeyValuePair<string, byte[]>? repeatInstall;
    internal string LogPath { get { return Path.Combine(configRoot, "setup.log"); } }
    internal string ShortcutWarning { get; private set; }

    internal AtlasInstaller(SetupOptions options)
    {
        port = options.Port;
        autoPort = options.AutoPort;
        isolated = options.LocalAppData != null;
        interactive = !options.Quiet;
        local = options.LocalAppData ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (String.IsNullOrEmpty(local)) throw new IOException("Windows could not find your local application folder.");
        profilePath = Path.Combine(local, @"Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\modsettings.lsx");
        programRoot = Path.Combine(local, "Programs", "Camp Atlas");
        string menu = options.LocalAppData == null
            ? Environment.GetFolderPath(Environment.SpecialFolder.Programs)
            : Path.Combine(local, "Start Menu", "Programs");
        if (String.IsNullOrEmpty(menu)) throw new IOException("Windows could not find your Start menu folder.");
        menuRoot = Path.Combine(menu, "Camp Atlas");
        string config = options.LocalAppData == null ? Environment.GetEnvironmentVariable("CAMP_ATLAS_CONFIG_DIR") : null;
        configRoot = String.IsNullOrWhiteSpace(config) ? Path.Combine(local, "CampAtlas") : Path.GetFullPath(config);
        if (options.LocalAppData != null)
        {
            Environment.SetEnvironmentVariable("LOCALAPPDATA", local);
            Environment.SetEnvironmentVariable("CAMP_ATLAS_CONFIG_DIR", configRoot);
        }
    }

    internal string Install(string gameData, Action<string, bool> progress, Action<GameReadiness> showReadiness = null,
        CancellationToken cancellation = default(CancellationToken))
    {
        repeatInstall = null;
        if (!File.Exists(PowerShellPath))
            throw new IOException("Camp Atlas needs Windows PowerShell to install. Ask your Windows administrator to restore it.");
        gameData = FindGameData(gameData);
        bool firstLaunch = false;
        GameReadiness? lastReadiness = null;
        while (true)
        {
            cancellation.ThrowIfCancellationRequested();
            var readiness = CheckGameReadiness(gameData, firstLaunch);
            if (readiness == GameReadiness.NeedsFirstLaunch) firstLaunch = true;
            if (readiness != lastReadiness && showReadiness != null) showReadiness(readiness);
            if (readiness == GameReadiness.Ready) break;
            if (showReadiness == null) throw new InvalidOperationException(GameInstructions(readiness));
            lastReadiness = readiness;
            cancellation.WaitHandle.WaitOne(850);
        }
        cancellation.ThrowIfCancellationRequested();
        Directory.CreateDirectory(programRoot);
        DesktopActivation.RequireRegularPath(programRoot, true);
        using (LockSetup(Path.Combine(programRoot, "setup.lock")))
        {
            Directory.CreateDirectory(configRoot);
            using (var log = new StreamWriter(LogPath, true, new UTF8Encoding(false)))
            {
                log.AutoFlush = true;
                object writeLock = new object();
                Action<string, bool> report = (message, detail) =>
                {
                    lock (writeLock)
                    {
                        log.WriteLine(message);
                        progress(message, detail);
                    }
                };
                log.WriteLine("\nCamp Atlas Setup {0} ({1:O})", Release.Version, DateTimeOffset.Now);
                try
                {
                    report("Checking the Camp Atlas installation files…", false);
                    string app = Deploy();
                    report("Preparing Camp Atlas for Baldur’s Gate 3…", false);
                    bool hadSettings = File.Exists(Path.Combine(configRoot, MapLaunch.SettingsName));
                    PrepareGame(app, gameData, report);
                    byte[] installSettings = hadSettings ? MapLaunch.ReadInstallSettings(configRoot) : null;
                    PublishActivation(DesktopActivation.Create(programRoot, app, configRoot, port, autoPort));
                    report("Creating Camp Atlas Start menu shortcuts…", false);
                    ShortcutWarning = null;
                    try { PublishShortcuts(); }
                    catch (Exception error)
                    {
                        ShortcutWarning = "Windows could not create the Start menu shortcuts. Open Camp Atlas.exe in " + programRoot;
                        report(ShortcutWarning + Environment.NewLine + error.Message, true);
                    }
                    report("Camp Atlas setup complete.", false);
                    if (installSettings != null) repeatInstall = new KeyValuePair<string, byte[]>(app, installSettings);
                    return app;
                }
                catch (Exception error)
                {
                    report(error.Message, true);
                    throw;
                }
            }
        }
    }

    internal static string GameInstructions(GameReadiness readiness)
    {
        return readiness == GameReadiness.NeedsFirstLaunch
            ? "Open Baldur’s Gate 3 from your usual game launcher. Reach the main menu, then quit the game."
            : "Quit Baldur’s Gate 3 and save and close your mod manager if it’s open.";
    }

    private string FindGameData(string selected)
    {
        if (selected != null)
        {
            string data = VerifiedGameData(selected);
            if (data != null) return data;
            throw new IOException("The selected folder does not contain a supported Windows BG3 installation. " + GameFolderMessage);
        }
        string settings = Path.Combine(configRoot, MapLaunch.SettingsName);
        if (File.Exists(settings))
        {
            var saved = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(settings));
            object version, location;
            if (saved == null || !saved.TryGetValue("version", out version) || !Equals(version, 1))
                throw new InvalidDataException("Camp Atlas could not read the existing setup settings.");
            if (saved.TryGetValue("gameData", out location))
            {
                string data = VerifiedGameData(location as string);
                if (data != null) return data;
            }
        }
        // An override is used for disposable installs. Never fall back to the machine’s game libraries.
        var choices = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (!isolated)
            foreach (string location in GameLibraries())
            {
                string data = VerifiedGameData(location);
                if (data != null) choices.Add(data);
            }
        if (choices.Count == 1)
            foreach (string data in choices) return data;
        throw new IOException((choices.Count > 1 ? "Setup found more than one BG3 installation. " : "Setup couldn’t find Baldur’s Gate 3. ")
            + GameFolderMessage);
    }

    private static string VerifiedGameData(string folder)
    {
        if (String.IsNullOrWhiteSpace(folder)) return null;
        try
        {
            folder = Path.GetFullPath(folder);
            if (folder.Length > Path.GetPathRoot(folder).Length)
                folder = folder.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string data = String.Equals(Path.GetFileName(folder), "Data", StringComparison.OrdinalIgnoreCase)
                ? folder : Path.Combine(folder, "Data");
            string bin = Path.Combine(Path.GetDirectoryName(data), "bin");
            return File.Exists(Path.Combine(data, "Gustav.pak")) &&
                   File.Exists(Path.Combine(data, "GustavX.pak")) &&
                   File.Exists(Path.Combine(data, "VirtualTextures.pak")) &&
                   (File.Exists(Path.Combine(bin, "bg3.exe")) || File.Exists(Path.Combine(bin, "bg3_dx11.exe"))) ? data : null;
        }
        catch (ArgumentException) { return null; }
        catch (NotSupportedException) { return null; }
        catch (IOException) { return null; }
    }

    private static IEnumerable<string> GameLibraries()
    {
        var steamRoots = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Steam")
        };
        var gogGames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
            foreach (var view in new[] { RegistryView.Registry32, RegistryView.Registry64 })
                try
                {
                    using (var root = RegistryKey.OpenBaseKey(hive, view))
                    {
                        using (var steam = root.OpenSubKey(@"Software\Valve\Steam"))
                            if (steam != null)
                                foreach (string field in new[] { "SteamPath", "InstallPath" })
                                {
                                    string path = steam.GetValue(field) as string;
                                    if (!String.IsNullOrWhiteSpace(path)) steamRoots.Add(path);
                                }
                        using (var gog = root.OpenSubKey(@"Software\GOG.com\Games"))
                            if (gog != null)
                                foreach (string name in gog.GetSubKeyNames())
                                    using (var game = gog.OpenSubKey(name))
                                        if (game != null) gogGames.Add(game.GetValue("path") as string);
                    }
                }
                catch (SecurityException) { }
                catch (UnauthorizedAccessException) { }
                catch (IOException) { }
        foreach (string game in gogGames) yield return game;
        foreach (string game in SteamGames(steamRoots)) yield return game;
    }

    private static IEnumerable<string> SteamGames(IEnumerable<string> steamRoots)
    {
        var libraries = new HashSet<string>(steamRoots, StringComparer.OrdinalIgnoreCase);
        foreach (string steam in steamRoots)
        {
            string list = ReadDiscoveryFile(steam, @"steamapps\libraryfolders.vdf");
            foreach (Match entry in Regex.Matches(list, @"""(?:path|[0-9]+)""\s*""([^""]+)""", RegexOptions.IgnoreCase))
            {
                string library = entry.Groups[1].Value.Replace(@"\\", @"\");
                if (library.IndexOfAny(Path.GetInvalidPathChars()) < 0 && Path.IsPathRooted(library)) libraries.Add(library);
            }
        }
        foreach (string library in libraries)
        {
            var manifest = Regex.Match(ReadDiscoveryFile(library, @"steamapps\appmanifest_1086940.acf"),
                @"""installdir""\s*""([^""]+)""", RegexOptions.IgnoreCase);
            string name = manifest.Groups[1].Value;
            if (name.Length != 0 && name.IndexOfAny(Path.GetInvalidFileNameChars()) < 0 && name != "." && name != "..")
                yield return Path.Combine(library, @"steamapps\common", name);
            yield return Path.Combine(library, @"steamapps\common\Baldurs Gate 3");
        }
    }

    private static string ReadDiscoveryFile(string root, string relativePath)
    {
        try { return File.ReadAllText(Path.Combine(root, relativePath)); }
        catch (IOException) { return ""; }
        catch (UnauthorizedAccessException) { return ""; }
        catch (ArgumentException) { return ""; }
        catch (NotSupportedException) { return ""; }
    }

    private GameReadiness CheckGameReadiness(string gameData, bool firstLaunch)
    {
        bool running = GameIsRunning(gameData);
        try
        {
            using (var stream = new FileStream(profilePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                if (firstLaunch && running) return GameReadiness.NeedsExit;
                var document = new XmlDocument { XmlResolver = null };
                using (var reader = XmlReader.Create(stream, new XmlReaderSettings { DtdProcessing = DtdProcessing.Prohibit }))
                    document.Load(reader);
                if (document.SelectSingleNode(ProfileMods + "/" + CampaignModule) == null)
                {
                    if (running) return GameReadiness.NeedsExit;
                    throw new InvalidDataException("Camp Atlas needs the Public profile from the current version of Baldur’s Gate 3. " +
                        GameInstructions(GameReadiness.NeedsFirstLaunch));
                }
                if (!running) return GameReadiness.Ready;
                foreach (XmlNode uuid in document.SelectNodes(ProfileMods + "/node[@id='ModuleShortDesc']/attribute[@id='UUID']/@value"))
                    if (String.Equals(uuid.Value, "8740760b-3d14-41cb-ac9d-e39827312168", StringComparison.OrdinalIgnoreCase))
                        return GameReadiness.Ready;
                return GameReadiness.NeedsExit;
            }
        }
        catch (FileNotFoundException) { return GameReadiness.NeedsFirstLaunch; }
        catch (DirectoryNotFoundException) { return GameReadiness.NeedsFirstLaunch; }
        catch (XmlException error)
        {
            if (running) return GameReadiness.NeedsExit;
            throw new InvalidDataException("Camp Atlas could not read the Public BG3 load order. " +
                GameInstructions(GameReadiness.NeedsFirstLaunch), error);
        }
        catch (IOException error)
        {
            if (running && (error.HResult & 0xffff) == 32) return GameReadiness.NeedsExit;
            throw;
        }
    }

    private bool GameIsRunning(string gameData)
    {
        foreach (string name in GameProcesses)
        {
            var processes = Process.GetProcessesByName(name);
            try
            {
                if (!isolated && processes.Length != 0) return true;
                foreach (var process in processes)
                {
                    string expected = name == "BG3ModManager"
                        ? Path.Combine(local, "Programs", name, name + ".exe")
                        : Path.Combine(Path.GetDirectoryName(gameData), "bin", name + ".exe");
                    try
                    {
                        if (String.Equals(process.MainModule.FileName, expected, StringComparison.OrdinalIgnoreCase))
                            return true;
                    }
                    catch (Win32Exception) { }
                    catch (InvalidOperationException) { }
                }
            }
            finally { foreach (var process in processes) process.Dispose(); }
        }
        return false;
    }

    private static FileStream LockSetup(string path)
    {
        try { return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
        catch (IOException error)
        {
            if ((error.HResult & 0xffff) != 32) throw;
            throw new IOException("Camp Atlas Setup is already running. Finish or close it before trying again.", error);
        }
    }

    private string Deploy()
    {
        string versions = Path.Combine(programRoot, "versions");
        Directory.CreateDirectory(versions);
        DesktopActivation.RequireRegularPath(versions, true);
        string name = Release.Version + "-" + Release.PayloadSha256.Substring(0, 12);
        string target = Path.Combine(versions, name);
        using (var payload = Setup.OpenPayload())
        {
            var entries = Setup.ReadEntries(payload);
            if (Directory.Exists(target) || File.Exists(target))
            {
                if (Matches(target, entries)) return target;
                foreach (string repaired in Directory.EnumerateDirectories(versions, name + "-repair-*"))
                    if (Matches(repaired, entries)) return repaired;
                target += "-repair-" + Guid.NewGuid().ToString("N").Substring(0, 8);
            }
            string stage = Path.Combine(versions, ".stage-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(stage);
            try
            {
                foreach (var entry in entries)
                {
                    string path = Path.Combine(stage, entry.Key);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var source = entry.Value.Open())
                    using (var targetFile = File.Open(path, FileMode.CreateNew, FileAccess.Write)) source.CopyTo(targetFile);
                }
                using (var icon = Setup.Resource("Icon"))
                using (var targetFile = File.Open(Path.Combine(stage, IconName), FileMode.CreateNew, FileAccess.Write))
                    icon.CopyTo(targetFile);
                PublishStage(stage, target, entries);
                return target;
            }
            finally
            {
                DiscardStage(stage);
            }
        }
    }

    private static void PublishStage(string stage, string target, IDictionary<string, ZipArchiveEntry> entries)
    {
        int[] retryDelay = { 40, 100, 200, 400, 800 };
        for (int attempt = 0; ; attempt++)
        {
            try
            {
                if (!Matches(stage, entries))
                    throw new InvalidDataException("The staged Camp Atlas files failed verification. Run Setup again.");
                Directory.Move(stage, target);
                return;
            }
            catch (Exception error)
            {
                // On Windows even a read handle on a child can briefly deny the atomic rename.
                if (attempt == retryDelay.Length || !CanRetryStagePublish(error, stage, target)) throw;
                Thread.Sleep(retryDelay[attempt]);
            }
        }
    }

    private static bool CanRetryStagePublish(Exception error, string stage, string target)
    {
        const int accessDenied = unchecked((int)0x80070005);
        const int sharingViolation = unchecked((int)0x80070020);
        const int lockViolation = unchecked((int)0x80070021);
        if (error.HResult != accessDenied && error.HResult != sharingViolation && error.HResult != lockViolation)
            return false;

        try
        {
            if ((File.GetAttributes(stage) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != FileAttributes.Directory)
                return false;

            try { File.GetAttributes(target); }
            catch (FileNotFoundException) { return true; }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        return false;
    }

    private static void DiscardStage(string stage)
    {
        // Only the GUID-named staging directory created by this setup may be removed.
        // A locked partial stage should never hide the extraction or publication error.
        try
        {
            if (Directory.Exists(stage) && (File.GetAttributes(stage) & FileAttributes.ReparsePoint) == 0)
                Directory.Delete(stage, true);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static bool Matches(string folder, IDictionary<string, ZipArchiveEntry> entries)
    {
        if (!Directory.Exists(folder) || (File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0) return false;
        foreach (var entry in entries)
        {
            string path = Path.Combine(folder, entry.Key);
            using (var source = entry.Value.Open())
                if (!SameFile(folder, path, entry.Value.Length, source)) return false;
        }
        using (var icon = Setup.Resource("Icon"))
            return SameFile(folder, Path.Combine(folder, IconName), icon.Length, icon);
    }

    private static bool SameFile(string root, string path, long length, Stream expected)
    {
        var file = new FileInfo(path);
        if (!file.Exists || file.Length != length) return false;
        for (string part = path; part != root; part = Path.GetDirectoryName(part))
            if ((File.GetAttributes(part) & FileAttributes.ReparsePoint) != 0) return false;
        using (var sha = SHA256.Create())
        using (var actual = file.OpenRead())
            return Convert.ToBase64String(sha.ComputeHash(actual)) == Convert.ToBase64String(sha.ComputeHash(expected));
    }

    private void PrepareGame(string app, string gameData, Action<string, bool> report)
    {
        // Use RemoteSigned only for an unconfigured host, without replacing a user's policy.
        const string command = "$ErrorActionPreference = 'Stop'; " +
            "if (!(Get-ExecutionPolicy -List | Where-Object ExecutionPolicy -ne Undefined)) " +
            "{ Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force }; " +
            "$setup = @{ Mode = 'Install' }; if ($env:CAMP_ATLAS_INSTALL_GAME_DATA) " +
            "{ $setup.GameData = $env:CAMP_ATLAS_INSTALL_GAME_DATA }; " +
            "& $env:CAMP_ATLAS_INSTALL_SCRIPT @setup; exit $LASTEXITCODE";
        string args = "-NoLogo -NoProfile -NonInteractive -Command \"" + command + "\"";
        var start = new ProcessStartInfo(PowerShellPath, args)
        {
            WorkingDirectory = app,
            CreateNoWindow = true,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        start.EnvironmentVariables["CAMP_ATLAS_CONFIG_DIR"] = configRoot;
        start.EnvironmentVariables["CAMP_ATLAS_NONINTERACTIVE"] = "1";
        start.EnvironmentVariables["CAMP_ATLAS_SETUP_INTERACTIVE"] = interactive ? "1" : "0";
        start.EnvironmentVariables["PSModulePath"] = Path.Combine(Path.GetDirectoryName(PowerShellPath), "Modules");
        start.EnvironmentVariables["CAMP_ATLAS_INSTALL_SCRIPT"] = Path.Combine(app, DesktopActivation.Runner);
        start.EnvironmentVariables["CAMP_ATLAS_INSTALL_GAME_DATA"] = gameData ?? "";
        string lastError = null;
        using (var process = new Process { StartInfo = start })
        {
            process.OutputDataReceived += (sender, line) =>
            {
                if (!String.IsNullOrWhiteSpace(line.Data)) report(line.Data, false);
            };
            process.ErrorDataReceived += (sender, line) =>
            {
                if (String.IsNullOrWhiteSpace(line.Data)) return;
                lastError = line.Data;
                report(line.Data, true);
            };
            process.Start();
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();
            process.WaitForExit();
            if (process.ExitCode != 0)
            {
                throw new InvalidOperationException(lastError ??
                    "Preparation stopped with Windows PowerShell exit code " + process.ExitCode + ". See setup details for more information.");
            }
        }
    }

    internal void OpenMap(string app, bool immediatelyAfterSetup = false)
    {
        byte[] settings = immediatelyAfterSetup && repeatInstall.HasValue && app == repeatInstall.Value.Key
            ? repeatInstall.Value.Value : null;
        repeatInstall = null;
        MapLaunch.Open(app, configRoot, port, settings, autoPort);
    }

    private void PublishActivation(DesktopActivation activation)
    {
        string executable = Path.Combine(programRoot, DesktopLauncher.FileName);
        string descriptor = Path.Combine(programRoot, DesktopActivation.FileName);
        bool hasExecutable = ExistingRegularFile(executable);
        bool hasDescriptor = ExistingRegularFile(descriptor);
        string stage = Path.Combine(programRoot, ".activation-" + Guid.NewGuid().ToString("N"));
        string pendingExecutable = stage + ".exe";
        string pendingDescriptor = stage + ".json";

        try
        {
            byte[] data = activation.Encode();
            using (var output = new FileStream(pendingDescriptor, FileMode.CreateNew, FileAccess.Write))
            {
                output.Write(data, 0, data.Length);
                output.Flush(true);
            }

            using (var launcher = Setup.Resource("DesktopLauncher"))
            {
                if (!hasExecutable || !SameFile(programRoot, executable, launcher.Length, launcher))
                {
                    launcher.Position = 0;
                    using (var output = new FileStream(pendingExecutable, FileMode.CreateNew, FileAccess.Write))
                    {
                        launcher.CopyTo(output);
                        output.Flush(true);
                    }
                }
            }

            if (hasDescriptor && File.Exists(pendingExecutable))
            {
                // Replacement can keep using the previous v1 descriptor while the new one is published.
                PublishFile(pendingExecutable, executable, hasExecutable);
            }
            PublishFile(pendingDescriptor, descriptor, hasDescriptor);
            if (!hasDescriptor && File.Exists(pendingExecutable))
            {
                // The previous launcher could be the legacy trampoline. Keep it until the descriptor is ready.
                try { PublishFile(pendingExecutable, executable, hasExecutable); }
                catch
                {
                    DiscardTempFile(descriptor);
                    throw;
                }
            }
        }
        finally
        {
            DiscardTempFile(pendingExecutable);
            DiscardTempFile(pendingDescriptor);
        }
    }

    private static bool ExistingRegularFile(string path)
    {
        try { DesktopActivation.RequireRegularPath(path, false); return true; }
        catch (FileNotFoundException) { return false; }
    }

    private static void PublishFile(string pending, string destination, bool exists)
    {
        const int replaceExisting = 1;
        const int writeThrough = 8;
        if (!MoveFileEx(pending, destination, writeThrough | (exists ? replaceExisting : 0)))
            throw new IOException("Windows could not update " + Path.GetFileName(destination) + ".",
                new Win32Exception(Marshal.GetLastWin32Error()));
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool MoveFileEx(string pending, string destination, int flags);

    private void PublishShortcuts()
    {
        Directory.CreateDirectory(menuRoot);
        string prefix = Path.Combine(menuRoot, ".setup-" + Guid.NewGuid().ToString("N"));
        var links = new List<KeyValuePair<string, string>>();
        foreach (string name in new[] { "Open Map", "Share Screen" })
            foreach (string destination in ShortcutDestinations(name))
                links.Add(new KeyValuePair<string, string>(name, destination));
        var backups = new List<string>();
        var destinations = new List<string>();
        try
        {
            for (int i = 0; i < links.Count; i++) CreateShortcut(links[i].Key, prefix + i + ".lnk");
            for (int i = 0; i < links.Count; i++)
            {
                string pending = prefix + i + ".lnk";
                string destination = links[i].Value;
                destinations.Add(destination);
                string backup = prefix + i + ".bak";
                bool hadShortcut = File.Exists(destination);
                if (hadShortcut) File.Move(destination, backup);
                try { File.Move(pending, destination); }
                catch
                {
                    if (hadShortcut) File.Move(backup, destination);
                    throw;
                }
                backups.Add(hadShortcut ? backup : null);
            }
        }
        catch
        {
            for (int i = backups.Count - 1; i >= 0; i--)
            {
                string destination = destinations[i];
                File.Delete(destination);
                if (backups[i] != null) File.Move(backups[i], destination);
            }
            throw;
        }
        finally
        {
            for (int i = 0; i < links.Count; i++) DiscardTempFile(prefix + i + ".lnk");
        }
        foreach (string backup in backups)
            if (backup != null) DiscardTempFile(backup);
    }

    private static void DiscardTempFile(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private IEnumerable<string> ShortcutDestinations(string name)
    {
        bool found = false;
        string ownedLabel = @"\A" + Regex.Escape(name) + @"( \(Camp Atlas( [0-9]+)?\))?\z";
        foreach (string path in Directory.EnumerateFiles(menuRoot, name + "*.lnk"))
        {
            string label = Path.GetFileNameWithoutExtension(path);
            if (!Regex.IsMatch(label, ownedLabel, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)) continue;
            if (!IsManagedShortcut(path, name)) continue;
            found = true;
            yield return path;
        }
        if (found) yield break;

        for (int copy = 0; ; copy++)
        {
            string label = copy == 0 ? name : name + " (Camp Atlas" + (copy == 1 ? "" : " " + copy) + ")";
            string path = Path.Combine(menuRoot, label + ".lnk");
            if (Directory.Exists(path) || File.Exists(path)) continue;
            yield return path;
            yield break;
        }
    }

    private bool IsManagedShortcut(string path, string name)
    {
        if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) return false;
        Type shellType = Type.GetTypeFromProgID("WScript.Shell", true);
        object shell = Activator.CreateInstance(shellType), link = null;
        try
        {
            link = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { path });
            Type type = link.GetType();
            string description = (string)type.InvokeMember("Description", BindingFlags.GetProperty, null, link, null);
            string target = (string)type.InvokeMember("TargetPath", BindingFlags.GetProperty, null, link, null);
            if (description != "Camp Atlas - " + name || String.IsNullOrEmpty(target)) return false;
            target = Path.GetFullPath(target);
            if (String.Equals(target, Path.Combine(programRoot, DesktopLauncher.FileName), StringComparison.OrdinalIgnoreCase))
            {
                string arguments = (string)type.InvokeMember("Arguments", BindingFlags.GetProperty, null, link, null);
                return arguments == ShortcutArguments(name);
            }
            string app = Path.GetDirectoryName(target);
            return String.Equals(Path.GetFileName(target), name + ".cmd", StringComparison.OrdinalIgnoreCase)
                && DesktopActivation.IsVersionName(Path.GetFileName(app))
                && String.Equals(Path.GetDirectoryName(app), Path.Combine(programRoot, "versions"), StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception) { return false; }
        finally
        {
            if (link != null) Marshal.FinalReleaseComObject(link);
            Marshal.FinalReleaseComObject(shell);
        }
    }

    private static string ShortcutArguments(string name)
    {
        return name == "Open Map" ? "" : DesktopLauncher.ScreensArgument;
    }

    private void CreateShortcut(string name, string file)
    {
        string target = Path.Combine(programRoot, DesktopLauncher.FileName);
        Type shellType = Type.GetTypeFromProgID("WScript.Shell", true);
        object shell = Activator.CreateInstance(shellType), link = null;
        try
        {
            link = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { file });
            Type type = link.GetType();
            type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, link, new object[] { target });
            type.InvokeMember("Arguments", BindingFlags.SetProperty, null, link, new object[] { ShortcutArguments(name) });
            type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, link, new object[] { programRoot });
            type.InvokeMember("IconLocation", BindingFlags.SetProperty, null, link, new object[] { target + ",0" });
            type.InvokeMember("Description", BindingFlags.SetProperty, null, link, new object[] { "Camp Atlas - " + name });
            type.InvokeMember("Save", BindingFlags.InvokeMethod, null, link, new object[0]);
        }
        finally
        {
            if (link != null) Marshal.FinalReleaseComObject(link);
            Marshal.FinalReleaseComObject(shell);
        }
        if (name == "Open Map") DesktopWindow.SetShortcutAppId(file);
    }
}
