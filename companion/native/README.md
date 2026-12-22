# Camp Atlas game data helper

The Windows viewer uses this x64 .NET 10 helper to read game data through LSLib 1.20.4. The C# source, project and runtime configuration are checked in. The DLL is a build product.

From the repository root, follow the [reference build instructions](../../BUILDING.md#2-reproduce-the-application-package). Adding `--prepare-tests` puts the verified DLL beside the runtime configuration for the local tests. The project also checks the SHA-256 of its compile-time LSLib reference.

[Game data reader](GameData.cs) · [Entry point](Program.cs) · [Optional tablet certificate support](TabletCertificates.cs)
