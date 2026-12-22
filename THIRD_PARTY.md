# Credits and licensing

Camp Atlas is an independent fan project for Baldur’s Gate 3. It is unaffiliated with Larian Studios and Wizards of the Coast.

The [MIT license](LICENSE) covers the original Camp Atlas source. The game, names, trademarks, extracted fonts, portraits and map artwork belong to their respective owners. The app reads game assets locally from the player’s own installation. This repository does not include those assets, a game save, or an installer.

## Code in the tree

- [Project Nayuki’s QR Code generator](https://www.nayuki.io/page/qr-code-generator-library) is used under the MIT license. Its notice is included in [screen_qr.py](companion/screen_qr.py).
- [Norbyte’s LSLib](https://github.com/Norbyte/lslib) is a build reference and a runtime dependency. The [upstream MIT notice](companion/beta/LSLib-LICENSE.txt) is included. No LSLib binaries are checked in.

## Separate downloads

Setup can retrieve [Python](https://www.python.org/), [Pillow](https://pypi.org/project/pillow/), [Microsoft .NET](https://dotnet.microsoft.com/), [Visual C++](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist), LSLib and [Norbyte’s Script Extender updater](https://github.com/Norbyte/bg3se). Each is distributed by its publisher under its own terms. See [how setup works](SECURITY.md) for versions and verification.

John Silva built Camp Atlas with substantial assistance from OpenAI Codex. AI tools also contributed to the interface and artwork.
