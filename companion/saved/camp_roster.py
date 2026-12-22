"""Read recruited reserves from the Osiris databases in one local BG3 save."""

import json
from pathlib import Path
import subprocess
from uuid import UUID

from companion import game_tools

LSLIB = Path(__file__).resolve().parents[2] / "tools" / "Packed" / "Tools" / "LSLib.dll"


def _character_ids(databases, name):
    ids = set()
    for row in databases.get(name, ()):
        if not isinstance(row, str):
            continue
        try:
            character_id = UUID(row[-36:])
        except ValueError:
            continue
        if character_id.int:
            ids.add(str(character_id))
    return ids


def story_roster_ids(save, library=LSLIB):
    """Return the sets of recruited camp reserves and avatars from one story read."""
    process = subprocess.run(
        game_tools.command(library, "roster", save.resolve()),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    if process.returncode:
        raise ValueError(f"Could not read camp membership: {process.stderr.strip() or process.returncode}")

    databases = json.loads(process.stdout)
    team = _character_ids(databases, "DB_PartOfTheTeam")
    camp = _character_ids(databases, "DB_InCamp")
    active = _character_ids(databases, "DB_PartyMembers")
    origins = _character_ids(databases, "DB_Origins")
    hirelings = _character_ids(databases, "DB_Hirelings_Hired")
    if not active:
        raise ValueError("The saved story has no active party membership")
    reserves = (team & camp & (origins | hirelings)) - active
    return reserves, _character_ids(databases, "DB_Avatars")
