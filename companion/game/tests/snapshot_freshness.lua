-- Run with Lua 5.4, passing the path to SnapshotFreshness.lua.
local lease, now, failure, latestReceipt, wallClock
local epoch = 1800000000
local leaseReads = 0
local files, writes = {}, {}
Ext = {
    Timer = { ClockEpoch = function() return wallClock or epoch + math.floor(now / 1000) end },
    Json = { Stringify = function(value)
        latestReceipt = value
        return '{"freshness":true}'
    end },
    IO = {
        LoadFile = function(path)
            if path:match("%.reseed$") then return files[path] end
            leaseReads = leaseReads + 1
            if lease == false then error("simulated capability read failure") end
            return lease
        end,
        SaveFile = function(path, value)
            if failure == path then error("simulated file lock") end
            files[path] = value
            writes[#writes + 1] = path
            return true
        end,
    },
}

local freshness = assert(loadfile(arg[1]))()
local statePath, detailsPath = "BG3Companion/state.json", "BG3Companion/details.json"
local stateReceipt = "BG3Companion/state.freshness.json"
local detailReceipt = "BG3Companion/details.freshness.json"
local position = freshness.newWriter(statePath, 2 * 1024 * 1024, false)
local details = freshness.newWriter(detailsPath, 2 * 1024 * 1024, true)
local full = '{"ordinary":true}'
local function encode() return full end
local function metadata(sequence, session) return { sessionId = session or "first", sequence = sequence } end
local function row(id, x, epochValue)
    return { content = {
        id = id, sampleSequence = 1, sampleEpoch = epochValue,
        inventory = {{ id = "item", weight = x }},
    } }
end
local function published(path)
    assert(writes[#writes] == path, "unexpected output: " .. tostring(writes[#writes]))
end

now = 0
assert(position(now, metadata(1), {{ id = "left", x = 0.0 }}, encode))
assert(files[statePath] == full)
lease, now = "1800000005", 500
assert(position(now, metadata(2), {{ id = "left", x = 0.0 }}, encode))
assert(files[statePath]:find('"campAtlasFreshnessBase":2', 1, true))
assert(details(now, metadata(2), { row("left", 1, 1800000000.25), row("right", 5, 1800000000.5) }, encode))
published(detailsPath)

now = 1000
assert(position(now, metadata(3), {{ x = 0.0, id = "left" }}, encode))
published(stateReceipt)
assert(latestReceipt.base == 2 and latestReceipt.serial == 3 and latestReceipt.sequence == 3)
assert(latestReceipt.baseBytes == #files[statePath])
assert(not latestReceipt.party)
assert(details(now, metadata(3), { row("left", 1, 1800000001.5), row("right", 5, nil) }, encode))
published(detailReceipt)
assert(latestReceipt.party[1][2] == 1800000001.5)
assert(#latestReceipt.party[2] == 1)
assert(leaseReads == 2, "position and details share the active lease cache")

assert(position(now, metadata(4), {{ id = "left", x = -0.0 }}, encode))
published(statePath)
assert(position(now, metadata(5), {{ id = "left", x = 0 }}, encode))
published(statePath)
assert(details(now, metadata(3), { row("left", 1.0), row("right", 5) }, encode))
published(detailsPath)
assert(details(now, metadata(3), { row("right", 5), row("left", 1.0) }, encode))
published(detailsPath)
assert(details(now, metadata(1, "second"), { row("right", 5), row("left", 1.0) }, encode))
published(detailsPath)

failure = stateReceipt
assert(position(now, metadata(6), {{ id = "left", x = 0 }}, encode))
published(statePath)
assert(files[statePath] == full)
failure = nil
assert(position(now, metadata(7), {{ id = "left", x = 0 }}, encode))
assert(files[statePath]:find('"campAtlasFreshnessBase":7', 1, true))
files["BG3Companion/state.reseed"] = "another:7"
now = 1500
assert(position(now, metadata(8), {{ id = "left", x = 0 }}, encode))
published(stateReceipt)
files[statePath] = nil
files["BG3Companion/state.reseed"] = "first:7"
now = 2000
assert(position(now, metadata(9), {{ id = "left", x = 0 }}, encode))
published(statePath)
assert(files[statePath]:find('"campAtlasFreshnessBase":9', 1, true))
assert(leaseReads == 2, "the reseed probe still runs during a cached lease")
lease, now = "1800000065", 60000
assert(position(now, metadata(10), {{ id = "left", x = 0 }}, encode))
published(stateReceipt)
lease, now = "1800000307", 302000
assert(position(now, metadata(11), {{ id = "left", x = 0 }}, encode))
published(statePath)
assert(files[statePath]:find('"campAtlasFreshnessBase":11', 1, true))
now = 307000
assert(position(now, metadata(12), {{ id = "left", x = 0 }}, encode))
assert(files[statePath] == full)
assert(leaseReads == 5, "an expiring lease causes one reprobe for all writers")

local function newLeaseTest()
    position = assert(loadfile(arg[1]))().newWriter(statePath, 1024, false)
    leaseReads, wallClock = 0, epoch
    files["BG3Companion/state.reseed"] = nil
end

local function tick(at)
    now = at
    assert(position(now, metadata(at + 1), {{ id = "left", x = 0 }}, encode))
end

local function expectOrdinary()
    published(statePath)
    assert(files[statePath] == full)
end

local function expectTagged()
    published(statePath)
    assert(files[statePath]:find('"campAtlasFreshnessBase":', 1, true))
end

newLeaseTest()
for index, invalid in ipairs({ false, "180000000", "180000000501", "180000000x", "1800000007", "1800000000" }) do
    lease = invalid
    tick((index - 1) * 500)
    expectOrdinary()
end
lease = nil
tick(3000)
expectOrdinary()
assert(leaseReads == 7)
lease = "1800000005"
tick(3250)
expectOrdinary()
assert(leaseReads == 7, "a missing lease keeps the regular retry interval")
tick(3500)
expectTagged()

newLeaseTest()
lease = "1800000005"
tick(0)
expectTagged()
tick(4750)
published(stateReceipt)
assert(leaseReads == 1)
tick(5000)
expectOrdinary()
tick(5500)
expectOrdinary()
assert(leaseReads == 3, "a frozen wall clock cannot renew the same lease")

newLeaseTest()
lease = "1800000005"
tick(0)
wallClock = math.huge
tick(1250)
expectOrdinary()
wallClock, lease = epoch, "1800000004"
tick(1750)
expectOrdinary()
lease = "1800000005"
tick(5000)
expectOrdinary()
assert(leaseReads == 3, "alternating old expiries cannot extend the original deadline")

newLeaseTest()
lease = "1800000005"
tick(0)
wallClock = epoch + 1
tick(1000)
published(stateReceipt)
wallClock = epoch - 7200
tick(1250)
expectOrdinary()
tick(1750)
expectOrdinary()
assert(leaseReads == 2, "the old lease is too far in the future after a backward correction")
lease = tostring(wallClock + 5)
tick(2000)
expectOrdinary()
tick(2250)
expectTagged()
tick(7249)
published(stateReceipt)
tick(7250)
expectOrdinary()
tick(7750)
expectOrdinary()
assert(leaseReads == 5, "the corrected lease can be used once at its original horizon")

newLeaseTest()
lease = "1800000005"
tick(0)
wallClock = epoch + 2
tick(2000)
published(stateReceipt)
wallClock = epoch + 1
tick(2250)
expectOrdinary()
tick(2750)
expectTagged()
tick(5000)
expectOrdinary()
assert(leaseReads == 3, "a small backward correction cannot extend the offered lease")
print("Lua snapshot freshness checks passed")
