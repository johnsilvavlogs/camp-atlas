using System.Reflection;
using System.Text.Json;
using System.Text.RegularExpressions;
using LSLib.LS;
using LSLib.LS.Save;
using LSLib.LS.Story;
using LSLib.VirtualTextures;

internal static class GameData
{
    private static readonly HashSet<string> RosterNames = new(StringComparer.InvariantCultureIgnoreCase)
    {
        "DB_PartOfTheTeam", "DB_InCamp", "DB_PartyMembers", "DB_Origins", "DB_Hirelings_Hired", "DB_Avatars"
    };

    internal static void Probe(Assembly library, string directory)
    {
        _ = new PackageReader();
        _ = library.GetType("LSLib.VirtualTextures.VirtualTileSet", throwOnError: true);
        _ = library.GetType("LSLib.LS.Save.SavegameHelpers", throwOnError: true);
        var native = Assembly.LoadFrom(Path.Combine(directory, "LSLibNative.dll"));
        var fastLz = native.GetType("LSLib.Native.FastLZCompressor", throwOnError: true)!;
        var bytes = new byte[128];
        var compressed = (byte[])fastLz.GetMethod("Compress")!.Invoke(null, new object[] { bytes, 1 })!;
        var restored = (byte[])fastLz.GetMethod("Decompress")!.Invoke(null, new object[] { compressed, bytes.Length })!;
        if (!bytes.AsSpan().SequenceEqual(restored))
            throw new InvalidDataException("The LSLib native compression probe returned incorrect bytes.");
    }

    internal static void ExtractMembers(string planPath)
    {
        using var plan = JsonDocument.Parse(File.ReadAllText(planPath));
        var reader = new PackageReader();
        foreach (var group in plan.RootElement.EnumerateArray())
        {
            string package = group.GetProperty("package").GetString()!;
            using var archive = reader.Read(package);
            var members = new Dictionary<string, PackagedFileInfo>(StringComparer.OrdinalIgnoreCase);
            foreach (var file in archive.Files)
            {
                if (!file.IsDeletion())
                    members[file.Name] = file;
            }
            foreach (var entry in group.GetProperty("members").EnumerateArray())
            {
                string name = entry.GetProperty("member").GetString()!;
                if (!members.TryGetValue(name, out var member))
                    throw new InvalidDataException($"Missing member {name} in {package}");
                CopyMember(member, entry.GetProperty("destination").GetString()!);
            }
        }
    }

    private static void CopyMember(PackagedFileInfo member, string destination)
    {
        using var source = member.CreateContentReader();
        using var output = File.Create(destination);
        source.CopyTo(output);
    }

    internal static void ExtractTexture(string package, string index, string texture, int mip,
        string destination, string textureDirectory, int stripHeight)
    {
        if (!Regex.IsMatch(texture, "\\A[0-9a-fA-F]{32}\\z"))
            throw new ArgumentException($"Invalid texture name: {texture}");
        ArgumentOutOfRangeException.ThrowIfNegative(stripHeight);
        ArgumentOutOfRangeException.ThrowIfGreaterThan(stripHeight, 512);

        using var tiles = new VirtualTileSet(index);
        var matches = tiles.FourCCMetadata.ExtractTextureMetadata()
            .Where(rect => string.Equals(rect.Name, texture, StringComparison.InvariantCulture)).ToArray();
        if (matches.Length != 1)
            throw new InvalidDataException($"Expected a unique GTS record for {texture}, found {matches.Length}");
        if (mip < 0 || mip >= tiles.TileSetLevels.Length)
            throw new InvalidDataException($"Mip {mip} is absent from {index}");

        var rect = matches[0];
        int border = tiles.Header.TileBorder;
        int innerWidth = tiles.Header.TileWidth - 2 * border;
        int innerHeight = tiles.Header.TileHeight - 2 * border;
        if (border != 8 || innerWidth <= 0 || innerHeight <= 0)
            throw new InvalidDataException("Unsupported GTS tile geometry for the LSLib BC3 stitcher");

        double scale = Math.Pow(2, mip);
        double pixelLeft = rect.X / scale;
        double pixelTop = rect.Y / scale;
        double pixelWidth = rect.Width / scale;
        double pixelHeight = rect.Height / scale;
        if (new[] { pixelLeft, pixelTop, pixelWidth, pixelHeight }.Any(pixel => pixel != Math.Floor(pixel)))
            throw new InvalidDataException($"Native mip {mip} boundary cuts through a pixel for {texture}");

        int left = (int)Math.Floor(pixelLeft / innerWidth);
        int top = (int)Math.Floor(pixelTop / innerHeight);
        int right = (int)Math.Ceiling((pixelLeft + pixelWidth) / innerWidth) - 1;
        int bottom = (int)Math.Ceiling((pixelTop + pixelHeight) / innerHeight) - 1;
        var level = tiles.TileSetLevels[mip];
        if (left < 0 || top < 0 || right >= level.Width || bottom >= level.Height)
            throw new InvalidDataException($"Texture {texture} is outside the GTS bounds at mip {mip}");

        var pageIndices = new HashSet<int>();
        GTSFlatTileInfo tile = new();
        for (int y = top; y <= bottom; y++)
        {
            for (int x = left; x <= right; x++)
            {
                if (!tiles.GetTileInfo(mip, 0, x, y, ref tile))
                    throw new InvalidDataException($"Missing mip {mip} color tile ({x}, {y}) for {texture}");
                pageIndices.Add(tile.PageFileIndex);
            }
        }

        using var archive = new PackageReader().Read(package);
        string directory = Path.GetDirectoryName(index)!;
        foreach (int pageIndex in pageIndices)
        {
            string name = tiles.PageFileInfos[pageIndex].FileName;
            if (!string.Equals(Path.GetFileName(name), name, StringComparison.InvariantCulture))
                throw new InvalidDataException($"Unsafe GTS page basename: {name}");

            string memberName = $"{textureDirectory}/{name}";
            var member = archive.Files.Find(entry => entry.Name.Equals(memberName, StringComparison.OrdinalIgnoreCase));
            if (member is null)
                throw new InvalidDataException($"Missing native page {name} in {package}");

            string localPage = Path.Combine(directory, name);
            if (!File.Exists(localPage))
                CopyMember(member, localPage);
        }

        var receipt = new Dictionary<string, long>
        {
            ["width"] = rect.Width,
            ["height"] = rect.Height,
            ["offsetX"] = (long)(pixelLeft - left * innerWidth),
            ["tileCount"] = (right - left + 1) * (bottom - top + 1),
            ["pageCount"] = pageIndices.Count
        };
        if (stripHeight == 0)
        {
            tiles.ExtractTexture(mip, 0, left, top, right, bottom).SaveDDS(destination);
            receipt["offsetY"] = (long)(pixelTop - top * innerHeight);
            Program.WriteJson(receipt);
            return;
        }

        // Align strips to the BC3 tiles, including the adjacent texel needed by the gutter.
        for (int start = 0; start < pixelHeight; start += stripHeight)
        {
            double end = Math.Min(start + stripHeight, pixelHeight);
            int firstRow = (int)Math.Floor((pixelTop + Math.Max(0, start - 1)) / innerHeight);
            int lastRow = (int)Math.Floor((pixelTop + Math.Min(pixelHeight - 1, end)) / innerHeight);
            tiles.ExtractTexture(mip, 0, left, firstRow, right, lastRow).SaveDDS(destination);
            receipt["offsetY"] = (long)(pixelTop + start - firstRow * innerHeight);
            receipt["start"] = start;
            Program.WriteJson(receipt);
            if (!string.Equals(Console.ReadLine(), "next", StringComparison.InvariantCulture))
                throw new InvalidDataException($"Detail strip consumer stopped at row {start} of {texture} (mip {mip})");
        }
    }

    private static Story LoadStory(string path)
    {
        using var reader = new SavegameHelpers(path);
        return reader.LoadStory();
    }

    internal static Dictionary<string, string?[]> ReadRoster(string save)
    {
        var rows = new Dictionary<string, string?[]>(StringComparer.OrdinalIgnoreCase);
        foreach (var database in LoadStory(save).Databases.Values)
        {
            string name = database.OwnerNode.Name;
            if (database.OwnerNode.NumParams == 1 && RosterNames.Contains(name))
                rows[name] = database.Facts.Select(fact => fact.Columns[0].StringValue).ToArray();
        }
        return rows;
    }

    internal static Dictionary<string, object> ReadMarkers(string save, string[] markers)
    {
        var rows = new Dictionary<string, object>();
        // Match the legacy PowerShell script's case-sensitive membership check.
        var wanted = new HashSet<string>(markers, StringComparer.InvariantCulture);
        foreach (var database in LoadStory(save).Databases.Values)
        {
            string name = database.OwnerNode.Name;
            int arity = database.OwnerNode.NumParams;
            if (arity == 1 && string.Equals(name, "DB_PartyMembers", StringComparison.InvariantCultureIgnoreCase))
            {
                if (rows.ContainsKey("party"))
                    throw new InvalidDataException("Duplicate story party database");
                rows["party"] = database.Facts.Select(fact => fact.Columns[0].StringValue).ToArray();
            }
            if (arity == 2 && string.Equals(name, "DB_ActivePlayerMarker", StringComparison.InvariantCultureIgnoreCase))
            {
                if (rows.ContainsKey("grants"))
                    throw new InvalidDataException("Duplicate story marker database");
                var grants = database.Facts.Where(fact => wanted.Contains(fact.Columns[1].StringValue))
                    .Select(fact => new { marker = fact.Columns[1].StringValue, target = fact.Columns[0].StringValue });
                rows["grants"] = grants.ToArray();
            }
            if (arity == 2 && string.Equals(name, "DB_WaypointUnlocked", StringComparison.InvariantCultureIgnoreCase))
            {
                if (rows.ContainsKey("waypoints"))
                    throw new InvalidDataException("Duplicate story waypoint database");
                rows["waypoints"] = database.Facts.Select(fact => new
                {
                    waypoint = fact.Columns[0].StringValue,
                    target = fact.Columns[1].StringValue
                }).ToArray();
            }
        }
        return rows;
    }
}
