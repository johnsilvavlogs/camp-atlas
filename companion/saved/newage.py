"""Read the documented fields of BG3's saved entity-component store."""

from base64 import b64decode
from collections import defaultdict
from functools import cached_property
import struct
from uuid import UUID


HEADER = struct.Struct("<4sIQQQIHHQ")
TYPE = struct.Struct("<QIIQIIQQ")
EMPTY = (1 << 64) - 1
ABILITIES = ("STR", "DEX", "CON", "INT", "WIS", "CHA")
SLOTS = {
    0: "Helmet", 1: "Breast", 2: "Cloak", 3: "Melee Main Hand",
    4: "Melee Off Hand", 5: "Ranged Main Hand", 6: "Ranged Off Hand",
    7: "Ring", 8: "Underwear", 9: "Boots", 10: "Gloves", 11: "Amulet",
    12: "Ring 2", 13: "Wings", 14: "Horns", 15: "Overhead",
    16: "Instrument", 17: "Camp Clothes", 18: "Camp Footwear",
}


def guid(data):
    # LSMF uses the Windows GUID byte order with four extra pair swaps.
    tail = b"".join(data[i:i + 2][::-1] for i in (8, 10, 12, 14))
    return str(UUID(bytes_le=data[:8] + tail))


def owner_links(records):
    """Map saved character entity ownership to unambiguous active-roster IDs."""
    canonical = []
    for entity, actor, owner in records:
        try:
            entity_id, actor_id = UUID(entity), UUID(actor)
            if not entity_id.int or not actor_id.int:
                continue
        except (AttributeError, TypeError, ValueError):
            continue
        try:
            owner_id = UUID(owner)
        except (AttributeError, TypeError, ValueError):
            owner_id = None
        canonical.append((entity_id, actor_id, owner_id))

    entities = defaultdict(list)
    actors = defaultdict(list)
    for entity, actor, _ in canonical:
        entities[entity].append(actor)
        actors[actor].append(entity)
    unique = {entity: actor for entity, actor, _ in canonical
              if len(entities[entity]) == len(actors[actor]) == 1}
    links = {actor: unique[owner] for entity, actor, owner in canonical
             if entity in unique and owner in unique and owner != entity}

    verified = {}
    for actor, owner in links.items():
        current, seen = owner, {actor}
        while current in links and current not in seen:
            seen.add(current)
            current = links[current]
        if current not in seen:
            verified[str(actor)] = str(owner)
    return verified


class NewAge:
    def __init__(self, encoded):
        data = b64decode(encoded, validate=True)
        magic, version, _, directory, directory_size, name_size, count, _, _ = HEADER.unpack_from(data)
        if ((magic, version) != (b"LSMF", 0x08000101)
                or directory + directory_size + HEADER.size != len(data)
                or name_size + count * TYPE.size > directory_size):
            raise ValueError("Unsupported NewAge layout")
        self.data = memoryview(data)[HEADER.size:]
        self.types = {}
        for index in range(count):
            offset = directory + name_size + index * TYPE.size
            name, length, _, _, size, _, rows, start = TYPE.unpack(self.span(offset, TYPE.size))
            if name + length > name_size:
                raise ValueError("Invalid NewAge component name")
            name = bytes(self.span(directory + name, length)).decode("ascii")
            self.types[name] = (index, size, rows, start)

        _, size, count, root = self.types["core.v0.Level"]
        if (size, count) != (32, 1):
            raise ValueError("Unexpected NewAge root")
        self.first_entity, entity_end, maps, maps_end = struct.unpack("<4Q", self.span(root, size))
        if ((entity_end - self.first_entity) % 16 or (maps_end - maps) % 32
                or not 0 <= self.first_entity <= entity_end <= len(self.data)):
            raise ValueError("Invalid NewAge entity directory")
        self.entity_count = (entity_end - self.first_entity) // 16
        self.owners = {}
        for begin, end, index, length in struct.iter_unpack("<4Q", self.span(maps, maps_end - maps)):
            if length:
                if end - begin != length * 4 or index in self.owners:
                    raise ValueError("Invalid NewAge owner map")
                owners = tuple(row[0] for row in struct.iter_unpack("<I", self.span(begin, end - begin)))
                if any(owner >= self.entity_count for owner in owners):
                    raise ValueError("Invalid NewAge entity reference")
                self.owners[index] = owners

    def span(self, offset, size):
        if not (0 <= size <= len(self.data) and 0 <= offset <= len(self.data) - size):
            raise ValueError("Out-of-range NewAge data")
        return self.data[offset:offset + size]

    def entity_id(self, entity):
        return guid(bytes(self.span(self.first_entity + entity * 16, 16)))

    def rows(self, name, width):
        index, size, count, start = self.types.get(name, (None, 0, 0, 0))
        owners = self.owners.get(index, ())
        if size != width or count != len(owners) or len(set(owners)) != count:
            return {}
        block = self.span(start, size * count)
        return {owner: block[i * size:(i + 1) * size] for i, owner in enumerate(owners)}

    def string(self, row, offset=0):
        pointer, length = struct.unpack_from("<QI", row, offset)
        if not 0 < length <= 256 or pointer > len(self.data) - length:
            return None
        value = bytes(self.span(pointer, length)).decode("utf-8", errors="replace")
        return value if value.isprintable() and "\ufffd" not in value else None

    def display_handles(self, row):
        if row is None:
            return []
        # Each DisplayNameTS in this range points to a handle string view.
        # A runtime ResStr handle can precede the original English name.
        begin, end = struct.unpack_from("<2Q", row)
        size = end - begin
        if begin == EMPTY or not 0 < size <= 32 * 16 or size % 32:
            return []
        handles = []
        for offset in range(begin, end, 32):
            handle, = struct.unpack_from("<Q", self.span(offset, 32))
            if handle == EMPTY:
                continue
            key = self.string(self.span(handle, 16))
            if key and key.isascii() and key.startswith("h"):
                handles.append(key)
        return handles

    def classes(self, row, names, character_level):
        if row is None:
            return []
        begin, end = struct.unpack("<2Q", row)
        if begin == EMPTY or not 0 < end - begin <= 40 * 30 or (end - begin) % 40:
            return []
        classes = []
        for class_id, subclass_id, level in struct.iter_unpack("<16s16si4x", self.span(begin, end - begin)):
            name = names.get(guid(class_id))
            if not name or not 0 < level <= character_level:
                return []
            item = {"name": name, "level": level}
            if subclass := names.get(guid(subclass_id)):
                item["subclass"] = subclass
            classes.append(item)
        return classes if sum(c["level"] for c in classes) == character_level else []

    @cached_property
    def entity_indices(self):
        return {self.entity_id(entity): entity for entity in range(self.entity_count)}

    def entity_ref(self, offset):
        _, size, count, start = self.types["core.v0.EntityId"]
        if size == 16 and start <= offset < start + count * size and (offset - start) % size == 0:
            return guid(bytes(self.span(offset, size)))
        return None

    def array(self, begin, end, width):
        if 0 <= begin <= end <= len(self.data) and (end - begin) % width == 0:
            return self.span(begin, end - begin)
        return b""

    def icons(self, row):
        if row is None:
            return []
        begin, end = struct.unpack("<2Q", row)
        if not 0 < end - begin <= 24 * 16:
            return []
        view = self.array(begin, end, 24)
        return list(dict.fromkeys(icon for index in range(0, len(view), 24)
                                  if (icon := self.string(view, index))))

    def character_portrait(self, row):
        if row is None:
            return None
        begin, end = struct.unpack("<2Q", row)
        if not 12 < end - begin <= 131072:
            return None
        picture = self.array(begin, end, 1)
        if (len(picture) > 12 and picture[:4] == b"RIFF" and picture[8:12] == b"WEBP"
                and struct.unpack_from("<I", picture, 4)[0] == len(picture) - 8):
            return bytes(picture)
        return None

    def inventory_containers(self):
        # Container indexes by the inventory entity, with its independently
        # saved owning entity as the join. Ignore shadow inventories that are
        # absent from the owner's current inventory list.
        containers = self.rows("game.inventory.v1.ContainerComponent", 32)
        ownership = self.rows("game.inventory.v1.IsOwnedComponent", 8)
        inventories = defaultdict(list)
        for entity, row in self.rows("game.inventory.v0.OwnerComponent", 24).items():
            begin, end, primary_ref = struct.unpack("<3Q", row)
            owner_id = self.entity_id(entity)
            primary_id = self.entity_ref(primary_ref)
            seen = set()
            for offset, in struct.iter_unpack("<Q", self.array(begin, end, 8)):
                container_id = self.entity_ref(offset)
                index = self.entity_indices.get(container_id)
                owner_row = ownership.get(index)
                if container_id in seen or index not in containers or owner_row is None:
                    continue
                if self.entity_ref(struct.unpack("<Q", owner_row)[0]) != owner_id:
                    continue
                seen.add(container_id)
                entries = self.inventory_entries(containers[index])
                inventories[owner_id].append((container_id == primary_id, entries))
        return inventories

    def inventory_entries(self, row):
        first, second, third, fourth = struct.unpack("<4Q", row)
        # One or two entries can be serialized inline; otherwise the two
        # ranges are parallel keys and pointers. The key is the active slot,
        # not the per-container index inside an indirect ContainerSlotData.
        if self.entity_ref(first) or self.entity_ref(third):
            return [(info & 0xFFFF, item) for offset, info in ((first, second), (third, fourth))
                    if (item := self.entity_ref(offset))]
        keys = self.array(first, second, 2)
        values = self.array(third, fourth, 8)
        if len(keys) * 4 != len(values):
            return []
        entries = []
        for (key,), (pointer,) in zip(struct.iter_unpack("<H", keys),
                                       struct.iter_unpack("<Q", values), strict=True):
            if pointer > len(self.data) - 16:
                continue
            item_ref, = struct.unpack_from("<Q", self.span(pointer, 16))
            if item := self.entity_ref(item_ref):
                entries.append((key, item))
        return entries

    def equipment(self, party_entities, containers=None):
        # For normal and vanity slots, read active keys in the non-primary
        # inventory. Check the wearer too when Wielding records one.
        containers = self.inventory_containers() if containers is None else containers
        slots = defaultdict(lambda: defaultdict(list))
        wearing = {self.entity_id(item): self.entity_ref(struct.unpack("<Q", row)[0])
                   for item, row in self.rows("game.inventory.v0.WieldingComponent", 8).items()}
        for character, entity in party_entities.items():
            for primary, entries in containers.get(character, ()):
                if primary:
                    continue
                for slot, item in entries:
                    wearer = wearing.get(item)
                    if slot in SLOTS and (wearer == character or (wearer is None and slot in (8, 17, 18))):
                        item_entity = self.entity_indices.get(item)
                        if item_entity is not None and item_entity not in slots[entity][slot]:
                            slots[entity][slot].append(item_entity)

        # Some older saves only gave us Wielding plus the member slot. Use it
        # for items without an authoritative container entry.
        membership = self.rows("game.inventory.v0.MemberComponent", 8)
        for item, wearer in wearing.items():
            entity = party_entities.get(wearer)
            item_entity = self.entity_indices.get(item)
            row = membership.get(item_entity)
            if entity is None or row is None or any(item_entity in items for items in slots[entity].values()):
                continue
            offset, = struct.unpack("<Q", row)
            if offset > len(self.data) - 16:
                continue
            slot, = struct.unpack_from("<h", self.span(offset, 16), 8)
            if slot in SLOTS and slot not in slots[entity]:
                slots[entity][slot].append(item_entity)
        return slots

    def stack_counts(self):
        counts = {}
        for row in self.rows("game.inventory.v0.NewStackComponent", 8).values():
            pointer, = struct.unpack("<Q", row)
            if pointer > len(self.data) - 32:
                continue
            a, b, c, d = struct.unpack("<4Q", self.span(pointer, 32))
            elements = [self.entity_ref(offset) for offset, in struct.iter_unpack("<Q", self.array(a, b, 8))]
            amounts = defaultdict(int)
            for index, _, count in struct.iter_unpack("<HHI", self.array(c, d, 8)):
                if index < len(elements) and elements[index] and count:
                    amounts[elements[index]] += count
            for item, count in amounts.items():
                # Multiple live groups referring to the same entity obscure
                # the count. Keep single groups and omit ambiguous results.
                counts[item] = count if item not in counts else None
        return counts
