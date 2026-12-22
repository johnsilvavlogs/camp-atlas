"""Identify verified Camp Atlas exporter releases when evaluating cache inputs."""

from hashlib import sha256


EXPORTER_UUID = "8740760b-3d14-41cb-ac9d-e39827312168"
EXPORTER_FOLDER = "bg3companionexporter"
EXPORTER_SIZE = 41473
EXPORTER_SHA256 = "2eba8a70636850d36dc4e32dfb079dd50050c20403a3d660a2de6b86c7db4a1c"
BUNDLED_RELEASES = {
    EXPORTER_SIZE: EXPORTER_SHA256,
    37860: "0a97f8dcffc26ca7102bc52c3e1a1402a95e238d48779eb39ac3941cbce7b67d",
    33125: "36efcccc3d1e863b510f990c4547882aceb2847496711467f73a6d620b03c7f6",
    32484: "eb48489a2bf0e9ab14e9552a87006806066386a1b2dd45f49c78c6975909c572",
    31972: "59740e5fd40d473c33889551f2b3581973d2b50e24f16b71b0fa91cbb2872ff4",
    29732: "9423ebef26ba7844161409a48b522eb4d6cff9a2da15d58b172d39c53a157e9a",
}


def exporter_dependency(identities):
    return any(identifier.casefold() == EXPORTER_UUID or folder.casefold() == EXPORTER_FOLDER
               for identifier, folder in identities)


def is_bundled_exporter(path, size):
    expected = BUNDLED_RELEASES.get(size)
    if expected is None:
        return False
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    return len(data) == size and sha256(data).hexdigest() == expected
