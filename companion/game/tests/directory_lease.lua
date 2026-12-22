-- Run with Lua 5.4, passing the path to SnapshotFreshness.lua.
local STATE = "BG3Companion/state.json"
local RECEIPT = "BG3Companion/state.freshness.json"
local V1 = "BG3Companion/camp-atlas-freshness-v1.json"
local EPOCH = 1800000000
local wall, names, v1, reseed, readError, clockAfterList
local listings, opens, lastPath, lastWire, writer

local function begin(oldExtender)
    wall, listings, opens = EPOCH, 0, 0
    names, v1, reseed, readError, clockAfterList = {}, nil, nil, nil, nil
    Ext = {
        IO = {
            LoadFile = function(path)
                if path:match("%.reseed$") then return reseed end
                assert(path == V1, "Exporter opened a marker")
                opens = opens + 1
                return v1
            end,
            SaveFile = function(path, wire) lastPath, lastWire = path, wire; return true end,
        },
        Timer = { ClockEpoch = function() return wall end },
        Json = { Stringify = function() return "{}" end },
    }
    if not oldExtender then
        Ext.IO.FindFiles = function(directory, glob, context, recursive, packed)
            assert(directory == "Script Extender/BG3Companion" and glob == "camp-atlas-*"
                and context == "user" and recursive == false and packed == false)
            listings = listings + 1
            if clockAfterList then wall, clockAfterList = clockAfterList, nil end
            if readError then error("directory unavailable") end
            return names
        end
    end
    local freshness = assert(loadfile(arg[1]))()
    assert(freshness.leaseProtocol == (not oldExtender and 2 or nil))
    writer = freshness.newWriter(STATE, 1024, false)
end

local function sample(now, sequence, x)
    assert(writer(now, { sessionId = "first", sequence = sequence }, { { id = "a", x = x or 0 } },
                  function() return '{"full":true}' end))
end

local function tagged(serial)
    assert(lastPath == STATE and lastWire:find('"campAtlasFreshnessBase":' .. serial, 1, true))
end

local function full()
    assert(lastPath == STATE and lastWire == '{"full":true}')
end

begin()
names = { "camp-atlas-ready-1800000004.lease", "camp-atlas-ready-1800000100.lease",
    "camp-atlas-ready-1800000005.lease" }
sample(0, 1)
tagged(1)
assert(listings == 1 and opens == 0)

sample(250, 2, 1)
tagged(2)
assert(listings == 1 and opens == 0, "Movement must publish immediately using the cached lease")
wall, reseed = EPOCH + 1, "first:2"
sample(1000, 3, 1)
tagged(3)
assert(listings == 1 and opens == 0, "Reseed must remain independent of lease probing")

wall, reseed, names = EPOCH + 4, nil, { "camp-atlas-ready-1800000010.lease" }
sample(4250, 4, 1)
assert(lastPath == RECEIPT and listings == 1 and opens == 0, "Newest valid lease must stay cached")
wall = EPOCH + 5
sample(5000, 5, 1)
assert(lastPath == RECEIPT and listings == 2 and opens == 0, "V2 renewal must not open V1")
wall, names = EPOCH + 10, {}
sample(10000, 6, 1)
full()
assert(listings == 3 and opens == 0, "a missing legacy file should not be opened")
names = { "camp-atlas-ready-1800000015.lease" }
sample(10250, 7, 1)
full()
sample(10500, 8, 1)
tagged(8)
assert(listings == 4 and opens == 0, "Inactive probing must resume after 500ms")

begin(true)
v1 = "1800000005"
sample(0, 1)
tagged(1)
assert(listings == 0 and opens == 1)

begin()
readError, v1 = true, "1800000005"
sample(0, 1)
tagged(1)
assert(listings == 1 and opens == 1)

begin()
names = { "other/camp-atlas-ready-1800000005.lease", "C:/camp-atlas-ready-1800000005.lease",
    "CAMP-ATLAS-READY-1800000005.LEASE", "camp-atlas-ready-1800000005.lease ",
    "camp-atlas-ready-180000005.lease", "camp-atlas-ready-+180000005.lease",
    "camp-atlas-ready-１８０００００００５.lease", "camp-atlas-ready-1799999999.lease" }
sample(0, 1)
full()
assert(listings == 1 and opens == 0)

begin()
names, v1 = { "camp-atlas-freshness-v1.json" }, "1800000005"
sample(0, 1)
tagged(1)
assert(listings == 1 and opens == 1, "V1 must still wake a reader with directory support")

begin()
for index = 1, 9 do names[index] = "camp-atlas-ready-1800000005.lease" end
v1 = "1800000005"
sample(0, 1)
tagged(1)
assert(listings == 1 and opens == 1, "An overfull result must fall back to V1")

begin()
names, clockAfterList = { "camp-atlas-ready-1800000005.lease" }, EPOCH + 5
sample(0, 1)
full()
assert(listings == 1 and opens == 0, "Validate expiry after enumeration")

begin()
names = { "camp-atlas-ready-1800000005.lease" }
sample(0, 1)
wall = EPOCH + 2
sample(2000, 2)
assert(lastPath == RECEIPT)
wall = EPOCH + 1
sample(2250, 3)
full()
assert(listings == 1 and opens == 0)

begin()
names = { "camp-atlas-ready-1800000005.lease" }
sample(0, 1)
sample(4750, 2)
assert(lastPath == RECEIPT)
sample(5000, 3)
full()
assert(listings == 2 and opens == 0, "The same marker cannot extend the original monotonic limit")

begin()
names = { "camp-atlas-ready-1800000005.lease" }
sample(0, 1)
sample(1000, 2)
sample(500, 3)
full()
assert(listings == 1 and opens == 0)
print("Directory lease compatibility, movement, renewal, validation, and clock guards passed")
