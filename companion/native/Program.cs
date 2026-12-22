using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Loader;
using System.Text;
using System.Text.Json;

internal static class Program
{
    public static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        Console.InputEncoding = new UTF8Encoding(false);
        try
        {
            if (args.Length < 2)
                throw new ArgumentException("Expected an LSLib directory and an operation.");

            string operation = args[1];
            if (operation == "tablet-certificates")
            {
                if (!OperatingSystem.IsWindows() || args[0] != "-")
                    throw new ArgumentException("Tablet certificates require Windows and the '-' tool directory.");
                return TabletCertificates.Run(args[2..]);
            }

            int required = operation switch
            {
                "probe" => 2,
                "members" or "roster" or "markers" => 3,
                "gtex" => 9,
                _ => throw new ArgumentException($"Unknown operation: {operation}")
            };
            if (args.Length != required)
                throw new ArgumentException($"Wrong number of arguments for {operation}.");

            string directory = Path.GetFullPath(args[0]);
            var library = LoadLibrary(directory);
            switch (operation)
            {
                case "probe":
                    GameData.Probe(library, directory);
                    WriteJson(new { ready = true });
                    break;
                case "members":
                    GameData.ExtractMembers(args[2]);
                    break;
                case "gtex":
                    GameData.ExtractTexture(args[2], args[3], args[4], int.Parse(args[5], CultureInfo.InvariantCulture),
                        args[6], args[7], int.Parse(args[8], CultureInfo.InvariantCulture));
                    break;
                case "roster":
                    WriteJson(GameData.ReadRoster(args[2]));
                    break;
                case "markers":
                    var markers = JsonSerializer.Deserialize<string[]>(Console.In.ReadToEnd())
                        ?? throw new ArgumentException("Expected a JSON array of marker names on stdin.");
                    WriteJson(GameData.ReadMarkers(args[2], markers));
                    break;
            }
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex.GetBaseException().Message);
            return 1;
        }
    }

    private static Assembly LoadLibrary(string directory)
    {
        // LSLibNative is a mixed-mode assembly. Its native imports must find their
        // dependencies in the validated tool directory before using the system path.
        if (OperatingSystem.IsWindows() && !SetDllDirectory(directory))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        var context = AssemblyLoadContext.Default;
        context.Resolving += (_, name) =>
        {
            string path = Path.Combine(directory, name.Name + ".dll");
            return File.Exists(path) ? context.LoadFromAssemblyPath(path) : null;
        };
        return context.LoadFromAssemblyPath(Path.Combine(directory, "LSLib.dll"));
    }

    [DllImport("kernel32.dll", EntryPoint = "SetDllDirectoryW", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetDllDirectory(string path);

    internal static void WriteJson<T>(T value)
    {
        Console.Out.WriteLine(JsonSerializer.Serialize(value));
        Console.Out.Flush();
    }
}
