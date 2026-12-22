using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Management;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Microsoft.Win32;

internal static class DesktopWindow
{
    internal const string AppUserModelId = "BG3.CampAtlas";
    private const int WindowWaitMilliseconds = 8000;

    internal static void Open(Uri verifiedAddress, string configRoot, string viewIdentity)
    {
        if (verifiedAddress == null || !verifiedAddress.IsAbsoluteUri ||
            verifiedAddress.Scheme != Uri.UriSchemeHttp || verifiedAddress.Host != "127.0.0.1" ||
            verifiedAddress.UserInfo.Length != 0 || verifiedAddress.AbsolutePath != "/" ||
            verifiedAddress.Fragment != "#atlas" || verifiedAddress.Port == 0)
            throw new ArgumentException("Camp Atlas requires a verified local map address.", "verifiedAddress");
        if (String.IsNullOrWhiteSpace(viewIdentity))
            throw new ArgumentException("Camp Atlas requires a verified map identity.", "viewIdentity");

        string profileRoot = Path.Combine(Path.GetFullPath(configRoot), "Desktop Browser");
        string key = Digest(profileRoot.ToUpperInvariant());
        using (var gate = new Mutex(false, @"Local\CampAtlasDesktop." + key))
        {
            try
            {
                if (!gate.WaitOne(25000)) throw new TimeoutException("Camp Atlas is still opening its map window. Try again in a moment.");
            }
            catch (AbandonedMutexException) { }
            try
            {
                string marker = "CampAtlas.Window." + key;
                string addressMarker = marker + "." + Digest(verifiedAddress.AbsoluteUri + "\n" + viewIdentity);
                var browsers = InstalledBrowsers(profileRoot).ToArray();
                Browser previousBrowser = null;
                foreach (var window in BrowserWindows().Where(handle => Marked(handle, marker)))
                {
                    var owner = Identify(window, browsers);
                    if (owner == null || !owner.IsCurrent() || !Marked(window, marker)) continue;
                    if (Marked(window, addressMarker))
                    {
                        if (Activate(owner, marker)) return;
                    }
                    else
                    {
                        previousBrowser = owner.Browser;
                        ClosePrevious(owner, marker);
                    }
                }

                if (previousBrowser != null && StartApp(previousBrowser, verifiedAddress, marker, addressMarker)) return;
                foreach (var browser in browsers)
                    if (browser != previousBrowser && StartApp(browser, verifiedAddress, marker, addressMarker)) return;

                using (Process.Start(new ProcessStartInfo(verifiedAddress.AbsoluteUri) { UseShellExecute = true })) { }
            }
            finally { gate.ReleaseMutex(); }
        }
    }

    private static bool StartApp(Browser browser, Uri address, string marker, string addressMarker)
    {
        var existing = new HashSet<IntPtr>(BrowserWindows());
        var start = new ProcessStartInfo(browser.Executable, "--user-data-dir=\"" + browser.Profile +
            "\" --no-first-run --no-default-browser-check --disable-background-mode --disable-sync --app=\"" + address.AbsoluteUri + "\"")
        {
            UseShellExecute = false,
            WorkingDirectory = Path.GetDirectoryName(browser.Executable)
        };
        Process launched;
        try { launched = Process.Start(start); }
        catch (Win32Exception) { return false; }
        if (launched == null) return false;

        using (launched)
        {
            var clock = Stopwatch.StartNew();
            var checkedOwners = new Dictionary<int, WindowOwner>();
            while (clock.ElapsedMilliseconds < WindowWaitMilliseconds)
            {
                foreach (var handle in BrowserWindows())
                {
                    if (existing.Contains(handle)) continue;
                    int processId;
                    GetWindowThreadProcessId(handle, out processId);
                    WindowOwner owner;
                    if (!checkedOwners.TryGetValue(processId, out owner))
                    {
                        owner = Identify(handle, new[] { browser });
                        checkedOwners.Add(processId, owner);
                    }
                    else if (owner != null)
                    {
                        owner = owner.ForWindow(handle);
                    }
                    if (owner == null || !owner.IsCurrent()) continue;
                    if (!SetProp(handle, marker, new IntPtr(1)) || !SetProp(handle, addressMarker, new IntPtr(1)))
                    {
                        // The verified app window is already visible even if Windows blocks property writes.
                        SetForegroundWindow(handle);
                        return true;
                    }
                    if (owner.IsCurrent() && Marked(handle, marker)) SetTaskbarIdentity(handle);
                    Activate(owner, marker);
                    return true;
                }

                // Chromium may exit after handing off to the existing profile process or relaunching after an update.
                Thread.Sleep(70);
            }
        }
        return false;
    }

    private static void ClosePrevious(WindowOwner owner, string marker)
    {
        if (!owner.IsCurrent() || !Marked(owner.Handle, marker)) return;
        PostMessage(owner.Handle, 0x0010, IntPtr.Zero, IntPtr.Zero); // WM_CLOSE
        var clock = Stopwatch.StartNew();
        while (owner.IsCurrent() && Marked(owner.Handle, marker))
        {
            if (clock.ElapsedMilliseconds >= 2500)
                throw new InvalidOperationException("Close the previous Camp Atlas map window and try Open Map again.");
            Thread.Sleep(50);
        }
    }

    private static bool Activate(WindowOwner owner, string marker)
    {
        if (!owner.IsCurrent() || !Marked(owner.Handle, marker)) return false;
        if (IsIconic(owner.Handle))
        {
            ShowWindowAsync(owner.Handle, 9); // SW_RESTORE
            var clock = Stopwatch.StartNew();
            while (IsIconic(owner.Handle) && clock.ElapsedMilliseconds < 250) Thread.Sleep(20);
        }
        if (!owner.IsCurrent() || !Marked(owner.Handle, marker)) return false;
        SetForegroundWindow(owner.Handle);
        return true;
    }

    private static bool Marked(IntPtr handle, string marker)
    {
        return GetProp(handle, marker) == new IntPtr(1);
    }

    private static WindowOwner Identify(IntPtr handle, Browser[] browsers)
    {
        int processId;
        uint threadId = GetWindowThreadProcessId(handle, out processId);
        if (threadId == 0) return null;
        try
        {
            using (var process = Process.GetProcessById(processId))
            {
                string name = process.ProcessName;
                if (!String.Equals(name, "msedge", StringComparison.OrdinalIgnoreCase) &&
                    !String.Equals(name, "chrome", StringComparison.OrdinalIgnoreCase)) return null;
                long started = process.StartTime.ToUniversalTime().Ticks;
                string image = process.MainModule.FileName;
                var browser = browsers.FirstOrDefault(candidate => EqualPath(candidate.Executable, image));
                if (browser == null || (!OwnsProfileWindow(processId, browser.Profile) && !UsesProfile(processId, browser.Profile)))
                    return null;
                var owner = new WindowOwner(handle, browser, processId, threadId, started);
                return owner.IsCurrent() ? owner : null;
            }
        }
        catch (ArgumentException) { return null; }
        catch (InvalidOperationException) { return null; }
        catch (Win32Exception) { return null; }
        catch (ManagementException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
        catch (COMException) { return null; }
    }

    private static bool OwnsProfileWindow(int processId, string profile)
    {
        // Chromium names its message-only singleton by the actual user-data directory.
        // The visible window still has to match the singleton's browser process and lifetime.
        IntPtr singleton = FindWindowEx(new IntPtr(-3), IntPtr.Zero, "Chrome_MessageWindow", profile); // HWND_MESSAGE
        int owner;
        return singleton != IntPtr.Zero && GetWindowThreadProcessId(singleton, out owner) != 0 && owner == processId;
    }

    private static bool UsesProfile(int processId, string profile)
    {
        var scope = new ManagementScope(@"\\.\root\CIMV2");
        var select = new SelectQuery("Win32_Process", "ProcessId=" + processId.ToString(CultureInfo.InvariantCulture),
            new[] { "CommandLine" });
        using (var query = new ManagementObjectSearcher(scope, select,
            new EnumerationOptions { Timeout = TimeSpan.FromMilliseconds(750), Rewindable = false }))
        using (var processes = query.Get())
        {
            foreach (ManagementObject process in processes)
            using (process)
            {
                string command = process["CommandLine"] as string;
                if (String.IsNullOrEmpty(command)) return false;
                int count;
                IntPtr args = CommandLineToArgvW(command, out count);
                if (args == IntPtr.Zero) return false;
                try
                {
                    const string prefix = "--user-data-dir=";
                    string userData = null;
                    for (int i = 1; i < count; i++)
                    {
                        string arg = Marshal.PtrToStringUni(Marshal.ReadIntPtr(args, i * IntPtr.Size));
                        if (arg == "--") break;
                        if (arg.StartsWith("--type=", StringComparison.OrdinalIgnoreCase)) return false;
                        if (arg.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) userData = arg.Substring(prefix.Length);
                    }
                    return EqualPath(userData, profile);
                }
                finally { LocalFree(args); }
            }
        }
        return false;
    }

    private static List<IntPtr> BrowserWindows()
    {
        var windows = new List<IntPtr>();
        var className = new StringBuilder(64);
        EnumWindows((handle, data) =>
        {
            if (IsWindowVisible(handle) && GetWindow(handle, 4) == IntPtr.Zero && // GW_OWNER
                GetClassName(handle, className, className.Capacity) > 0 && className.ToString() == "Chrome_WidgetWin_1")
                windows.Add(handle);
            return true;
        }, IntPtr.Zero);
        return windows;
    }

    private static IEnumerable<Browser> InstalledBrowsers(string profileRoot)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var browser in new[] { new Browser("msedge.exe", "Microsoft\\Edge", profileRoot, "Edge"),
                                        new Browser("chrome.exe", "Google\\Chrome", profileRoot, "Chrome") })
        foreach (string path in browser.InstalledPaths())
        {
            if (seen.Add(path)) yield return new Browser(path, browser.Profile);
        }
    }

    private static bool EqualPath(string first, string second)
    {
        return String.Equals(first, second, StringComparison.OrdinalIgnoreCase);
    }

    private static string Digest(string value)
    {
        using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(value))).Replace("-", "");
    }

    private sealed class Browser
    {
        internal readonly string Executable;
        internal readonly string Profile;
        private readonly string application;

        internal Browser(string executable, string application, string profileRoot, string profileName)
            : this(executable, Path.Combine(profileRoot, profileName))
        {
            this.application = application;
        }

        internal Browser(string executable, string profile)
        {
            Executable = executable;
            Profile = profile;
        }

        internal IEnumerable<string> InstalledPaths()
        {
            foreach (var root in new[] { Registry.CurrentUser, Registry.LocalMachine })
            {
                using (var policy = root.OpenSubKey(@"SOFTWARE\Policies\" + application))
                {
                    string forcedProfile = policy == null ? null : policy.GetValue("UserDataDir") as string;
                    if (!String.IsNullOrEmpty(forcedProfile) && !EqualPath(forcedProfile, Profile)) yield break;
                }
            }
            foreach (var root in new[] { Registry.CurrentUser, Registry.LocalMachine })
            {
                string value = null;
                try
                {
                    using (var key = root.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\" + Executable))
                        if (key != null) value = key.GetValue(null) as string;
                }
                catch (System.Security.SecurityException) { }
                if (IsExecutable(value)) yield return Path.GetFullPath(value);
            }
            foreach (var folder in new[] { Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.ProgramFiles,
                                           Environment.SpecialFolder.LocalApplicationData })
            {
                string root = Environment.GetFolderPath(folder);
                if (String.IsNullOrEmpty(root)) continue;
                string path = Path.Combine(root, application, "Application", Executable);
                if (IsExecutable(path)) yield return path;
            }
        }

        private bool IsExecutable(string path)
        {
            return !String.IsNullOrEmpty(path) && path.IndexOfAny(Path.GetInvalidPathChars()) < 0 &&
                Path.IsPathRooted(path) && EqualPath(Path.GetFileName(path), Executable) && File.Exists(path);
        }
    }

    private sealed class WindowOwner
    {
        internal readonly IntPtr Handle;
        internal readonly Browser Browser;
        private readonly int processId;
        private readonly uint threadId;
        private readonly long started;

        internal WindowOwner(IntPtr handle, Browser browser, int processId, uint threadId, long started)
        {
            Handle = handle;
            Browser = browser;
            this.processId = processId;
            this.threadId = threadId;
            this.started = started;
        }

        internal WindowOwner ForWindow(IntPtr handle)
        {
            int ownerId;
            uint windowThread = GetWindowThreadProcessId(handle, out ownerId);
            return windowThread != 0 && ownerId == processId ? new WindowOwner(handle, Browser, ownerId, windowThread, started) : null;
        }

        internal bool IsCurrent()
        {
            int ownerId;
            if (GetWindowThreadProcessId(Handle, out ownerId) != threadId || ownerId != processId) return false;
            try
            {
                using (var process = Process.GetProcessById(processId))
                    return process.StartTime.ToUniversalTime().Ticks == started;
            }
            catch (ArgumentException) { return false; }
            catch (InvalidOperationException) { return false; }
            catch (Win32Exception) { return false; }
        }
    }

    private static void SetTaskbarIdentity(IntPtr handle)
    {
        Guid id = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        if (SHGetPropertyStoreForWindow(handle, ref id, out store) < 0 || store == null) return;
        try { SetAppId(store); }
        catch (COMException) { }
        finally { Marshal.ReleaseComObject(store); }
    }

    internal static void SetShortcutAppId(string file)
    {
        var link = Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046")));
        try
        {
            var persist = (IPersistFile)link;
            persist.Load(file, 2); // STGM_READWRITE
            var store = (IPropertyStore)link;
            Marshal.ThrowExceptionForHR(SetAppId(store));
            Marshal.ThrowExceptionForHR(store.Commit());
            persist.Save(file, true);
        }
        finally { Marshal.ReleaseComObject(link); }
    }

    private static int SetAppId(IPropertyStore store)
    {
        var key = new PropertyKey { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 };
        var value = new PropertyValue { Type = 31, Text = Marshal.StringToCoTaskMemUni(AppUserModelId) }; // VT_LPWSTR
        try { return store.SetValue(ref key, ref value); }
        finally { Marshal.FreeCoTaskMem(value.Text); }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PropertyKey { internal Guid Format; internal uint Id; }

    [StructLayout(LayoutKind.Explicit, Size = 24)]
    private struct PropertyValue
    {
        [FieldOffset(0)] internal ushort Type;
        [FieldOffset(8)] internal IntPtr Text;
    }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out PropertyKey key);
        [PreserveSig] int GetValue(ref PropertyKey key, out PropertyValue value);
        [PreserveSig] int SetValue(ref PropertyKey key, ref PropertyValue value);
        [PreserveSig] int Commit();
    }

    private delegate bool WindowCallback(IntPtr handle, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr data);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr handle);
    [DllImport("user32.dll")] private static extern bool ShowWindowAsync(IntPtr handle, int show);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr handle);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr handle, uint command);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr handle, StringBuilder name, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string type, string name);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr handle, out int processId);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr GetProp(IntPtr handle, string name);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool SetProp(IntPtr handle, string name, IntPtr value);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool PostMessage(IntPtr handle, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("shell32.dll", ExactSpelling = true)] private static extern IntPtr CommandLineToArgvW([MarshalAs(UnmanagedType.LPWStr)] string command, out int count);
    [DllImport("shell32.dll")] private static extern int SHGetPropertyStoreForWindow(IntPtr handle, ref Guid id, out IPropertyStore store);
    [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr memory);
}
