using System.Net;
using System.Net.Sockets;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

[SupportedOSPlatform("windows")]
internal static class TabletCertificates
{
    private const string AuthorityFile = "camp-atlas.cer";
    private const string CertificateFile = "server.pem";
    private const string PrivateKeyFile = "server-key.pem";
    private const string ServerAuthentication = "1.3.6.1.5.5.7.3.1";
    private const X509KeyUsageFlags ServerKeyUsage =
        X509KeyUsageFlags.DigitalSignature | X509KeyUsageFlags.KeyEncipherment;
    private static readonly SecurityIdentifier LocalSystem = new(WellKnownSidType.LocalSystemSid, null);

    public static int Run(string[] args)
    {
        if (args.Length is < 2 or > 3 || (args.Length == 3 && args[2] != "renew"))
        {
            throw new ArgumentException("Supply the PC address, certificate directory, and optionally renew.");
        }

        IPAddress address = GetPrivateAddress(args[0]);
        string directory = Path.TrimEndingDirectorySeparator(Path.GetFullPath(args[1]));
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        SecurityIdentifier owner = identity.User ??
            throw new InvalidOperationException("Camp Atlas could not identify the Windows certificate owner.");
        EnsurePrivateDirectory(directory, owner);
        string scope = Path.Combine(directory, address.ToString());
        EnsurePrivateDirectory(scope, owner);

        string lockPath = Path.Combine(scope, "prepare.lock");
        ConfirmPlainPath(lockPath);
        using var preparation = new FileStream(lockPath, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        string pointer = Path.Combine(scope, "active.txt");
        ConfirmPlainPath(pointer);
        if (args.Length == 2 && File.Exists(pointer))
        {
            string current = File.ReadAllText(pointer).Trim();
            if (!Regex.IsMatch(current, @"\Acert-[a-f0-9]{12}\z"))
            {
                throw new InvalidDataException("Invalid active certificate inventory.");
            }

            Console.WriteLine(JsonSerializer.Serialize(ReadCertificate(Path.Combine(scope, current), address, owner)));
            return 0;
        }

        string label = Guid.NewGuid().ToString("N")[..12];
        string generation = $"cert-{label}";
        string folder = Path.Combine(scope, generation);
        CreateCertificate(folder, address, label, owner);
        var summary = ReadCertificate(folder, address, owner);
        string pending = Path.Combine(scope, $"{generation}.active.tmp");
        using (var file = new StreamWriter(new FileStream(pending, FileMode.CreateNew, FileAccess.Write, FileShare.None)))
        {
            file.Write(generation + "\n");
        }

        File.Move(pending, pointer, overwrite: true);
        Console.WriteLine(JsonSerializer.Serialize(summary));
        return 0;
    }

    private static IPAddress GetPrivateAddress(string value)
    {
        if (!IPAddress.TryParse(value, out IPAddress? address) ||
            address.AddressFamily != AddressFamily.InterNetwork || address.ToString() != value)
        {
            throw new ArgumentException("Supply the PC address as a dotted IPv4 address.");
        }

        byte[] octets = address.GetAddressBytes();
        if (!(octets[0] == 10 || (octets[0] == 172 && octets[1] is >= 16 and <= 31) ||
            (octets[0] == 192 && octets[1] == 168)))
        {
            throw new ArgumentException("Use the PC private IPv4 address on the shared Wi-Fi network.");
        }

        return address;
    }

    private static void ConfirmPlainPath(string path)
    {
        string? parent = Path.GetDirectoryName(path);
        if (parent is not null)
        {
            ConfirmPlainPath(parent);
        }

        FileAttributes attributes;
        try
        {
            attributes = File.GetAttributes(path);
        }
        catch (FileNotFoundException)
        {
            return;
        }
        catch (DirectoryNotFoundException)
        {
            return;
        }

        if (attributes.HasFlag(FileAttributes.ReparsePoint))
        {
            throw new IOException($"Certificate paths cannot use symbolic links or junctions ({path}).");
        }
    }

    private static void EnsurePrivateDirectory(string path, SecurityIdentifier owner)
    {
        ConfirmPlainPath(path);
        var directory = new DirectoryInfo(path);
        if (!directory.Exists)
        {
            var access = new DirectorySecurity();
            access.SetOwner(owner);
            access.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
            const InheritanceFlags inherit = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
            access.AddAccessRule(FullControl(owner, inherit));
            access.AddAccessRule(FullControl(LocalSystem, inherit));
            directory.Create(access);
        }

        ConfirmPrivateAccess(path, owner, directory: true);
    }

    private static FileSystemAccessRule FullControl(SecurityIdentifier principal, InheritanceFlags inheritance) =>
        new(principal, FileSystemRights.FullControl, inheritance, PropagationFlags.None, AccessControlType.Allow);

    private static void ConfirmPrivateAccess(string path, SecurityIdentifier owner, bool directory)
    {
        ConfirmPlainPath(path);
        FileSystemSecurity access = directory ? new DirectoryInfo(path).GetAccessControl() :
            new FileInfo(path).GetAccessControl();
        var allowed = access.GetAccessRules(includeExplicit: true, includeInherited: true, typeof(SecurityIdentifier))
            .OfType<FileSystemAccessRule>()
            .Where(rule => rule.AccessControlType == AccessControlType.Allow)
            .Select(rule => (SecurityIdentifier)rule.IdentityReference).ToHashSet();
        SecurityIdentifier[] trusted = directory ? [owner, LocalSystem] : [owner];
        if (!owner.Equals(access.GetOwner(typeof(SecurityIdentifier))) ||
            !access.AreAccessRulesProtected || !allowed.SetEquals(trusted))
        {
            throw new UnauthorizedAccessException($"Certificate storage requires private Windows permissions ({path}).");
        }
    }

    private static object ReadCertificate(string folder, IPAddress address, SecurityIdentifier owner)
    {
        ConfirmPrivateAccess(folder, owner, directory: true);
        string leafPath = Path.Combine(folder, CertificateFile);
        string keyPath = Path.Combine(folder, PrivateKeyFile);
        string authorityPath = Path.Combine(folder, AuthorityFile);
        ConfirmPlainPath(leafPath);
        ConfirmPlainPath(authorityPath);
        ConfirmPrivateAccess(keyPath, owner, directory: false);

        using X509Certificate2 leaf = X509Certificate2.CreateFromPemFile(leafPath, keyPath);
        byte[] authorityBytes = File.ReadAllBytes(authorityPath);
        using X509Certificate2 authority = X509CertificateLoader.LoadCertificate(authorityBytes);
        DateTime now = DateTime.UtcNow;
        if (!leaf.HasPrivateKey || authority.HasPrivateKey ||
            !authorityBytes.AsSpan().SequenceEqual(authority.RawData) ||
            leaf.NotBefore.ToUniversalTime() > now || leaf.NotAfter.ToUniversalTime() <= now ||
            authority.NotBefore.ToUniversalTime() > now || authority.NotAfter.ToUniversalTime() <= now ||
            authority.NotAfter.ToUniversalTime() > now.AddDays(7).AddSeconds(15) ||
            leaf.NotAfter.ToUniversalTime() > authority.NotAfter.ToUniversalTime() ||
            leaf.NotBefore.ToUniversalTime() < authority.NotBefore.ToUniversalTime())
        {
            throw new InvalidDataException("Certificate is expired or does not match the selected local TLS scope. Use -Renew deliberately.");
        }

        var names = new SubjectAlternativeNameBuilder();
        names.AddIpAddress(address);
        if (leaf.Extensions["2.5.29.17"] is not { } actualNames ||
            !actualNames.RawData.AsSpan().SequenceEqual(names.Build().RawData))
        {
            throw new InvalidDataException("Certificate does not identify this exact PC address. Use -Renew deliberately.");
        }

        var leafRole = leaf.Extensions.OfType<X509BasicConstraintsExtension>().SingleOrDefault();
        var authorityRole = authority.Extensions.OfType<X509BasicConstraintsExtension>().SingleOrDefault();
        var usage = leaf.Extensions.OfType<X509EnhancedKeyUsageExtension>().SingleOrDefault()?.EnhancedKeyUsages;
        if (leafRole is not { CertificateAuthority: false } ||
            authorityRole is not { CertificateAuthority: true, HasPathLengthConstraint: true, PathLengthConstraint: 0 } ||
            usage is not { Count: 1 } || usage[0].Value != ServerAuthentication ||
            leaf.Extensions.OfType<X509KeyUsageExtension>().SingleOrDefault()?.KeyUsages != ServerKeyUsage ||
            authority.Extensions.OfType<X509KeyUsageExtension>().SingleOrDefault()?.KeyUsages != X509KeyUsageFlags.KeyCertSign ||
            !authority.SubjectName.RawData.AsSpan().SequenceEqual(authority.IssuerName.RawData))
        {
            throw new InvalidDataException("Certificate roles do not match the local single-leaf TLS scope.");
        }

        using var chain = new X509Chain();
        chain.ChainPolicy.TrustMode = X509ChainTrustMode.CustomRootTrust;
        chain.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
        chain.ChainPolicy.DisableCertificateDownloads = true;
        chain.ChainPolicy.ApplicationPolicy.Add(new Oid(ServerAuthentication));
        chain.ChainPolicy.CustomTrustStore.Add(authority);
        if (!chain.Build(leaf) || chain.ChainElements.Count != 2 ||
            !chain.ChainElements[1].Certificate.RawData.AsSpan().SequenceEqual(authorityBytes))
        {
            throw new InvalidDataException("Local TLS certificate chain failed validation.");
        }

        return new
        {
            bind = address.ToString(),
            tlsDir = folder,
            publicCertificate = authorityPath,
            caSha256 = Convert.ToHexStringLower(SHA256.HashData(authorityBytes)),
            leafSha256 = Convert.ToHexStringLower(SHA256.HashData(leaf.RawData)),
            expiresUtc = leaf.NotAfter.ToUniversalTime().ToString("o"),
            serverAddress = $"https://{address}:48744/",
        };
    }

    private static void CreateCertificate(string folder, IPAddress address, string label, SecurityIdentifier owner)
    {
        EnsurePrivateDirectory(folder, owner);
        using RSA authorityKey = RSA.Create(3072);
        using RSA serverKey = RSA.Create(2048);
        var authorityRequest = new CertificateRequest($"CN=Camp Atlas Wi-Fi {address} {label}", authorityKey,
            HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        authorityRequest.CertificateExtensions.Add(new X509BasicConstraintsExtension(true, true, 0, true));
        authorityRequest.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.KeyCertSign, true));
        authorityRequest.CertificateExtensions.Add(new X509SubjectKeyIdentifierExtension(authorityRequest.PublicKey, false));
        DateTimeOffset now = DateTimeOffset.UtcNow;
        DateTimeOffset start = now.AddMinutes(-2);
        DateTimeOffset end = now.AddDays(7);
        using X509Certificate2 authority = authorityRequest.CreateSelfSigned(start, end);

        var leafRequest = new CertificateRequest($"CN=Camp Atlas {address}", serverKey,
            HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        leafRequest.CertificateExtensions.Add(new X509BasicConstraintsExtension(false, false, 0, true));
        leafRequest.CertificateExtensions.Add(new X509KeyUsageExtension(ServerKeyUsage, true));
        var usage = new OidCollection { new Oid(ServerAuthentication) };
        leafRequest.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(usage, true));
        var names = new SubjectAlternativeNameBuilder();
        names.AddIpAddress(address);
        leafRequest.CertificateExtensions.Add(names.Build());
        byte[] serial = RandomNumberGenerator.GetBytes(16);
        serial[0] = (byte)((serial[0] & 0x7f) | 1);
        using X509Certificate2 leaf = leafRequest.Create(authority, start, end.AddSeconds(-1), serial);

        File.WriteAllBytes(Path.Combine(folder, AuthorityFile), authority.RawData);
        File.WriteAllText(Path.Combine(folder, CertificateFile), leaf.ExportCertificatePem() + "\n");
        var privateAccess = new FileSecurity();
        privateAccess.SetOwner(owner);
        privateAccess.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
        privateAccess.AddAccessRule(FullControl(owner, InheritanceFlags.None));
        var keyFile = new FileInfo(Path.Combine(folder, PrivateKeyFile));
        using var key = new StreamWriter(keyFile.Create(FileMode.CreateNew, FileSystemRights.Write, FileShare.None,
            4096, FileOptions.None, privateAccess), Encoding.ASCII);
        key.Write(serverKey.ExportPkcs8PrivateKeyPem() + "\n");
    }
}
