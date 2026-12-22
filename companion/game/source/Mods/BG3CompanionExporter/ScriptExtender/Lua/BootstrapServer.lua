local STATE_PATH = "BG3Companion/state.json"
local POSITION_INTERVAL_MS = 250
local BEACON_INTERVAL_MS = 1000
local SOLO_PLAYER_PROBE_MS = 1000
local STANDBY_RELATIONS_MS = 4000
local SHEET_INTERVAL_MS = 2000
local ERROR_BACKOFF_MS = 5000
local RICH_SCAN_BUDGET_MS = 2
-- A first scan can use otherwise empty time in this tick. Both collectors
-- share a single high-resolution deadline, including any spare turn.
local CATCH_UP_US = 1350
local micros = Ext.Timer.MicrosecTime

local NIL_GUID = "00000000-0000-0000-0000-000000000000"
local GUID_SUFFIX = "(%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x)$"

-- ECS array indices are one-based and include the engine's None slot first.
local ABILITIES = { "STR", "DEX", "CON", "INT", "WIS", "CHA" }
local EQUIPMENT_SLOTS = {
    { "Helmet", "Head" }, { "Cloak", "Cloak" }, { "Breast", "Chest" },
    { "Gloves", "Hands" }, { "Boots", "Feet" }, { "Amulet", "Amulet" },
    { "Ring", "Ring 1" }, { "Ring2", "Ring 2" },
    { "Melee Main Weapon", "Melee main hand" }, { "Melee Offhand Weapon", "Melee off hand" },
    { "Ranged Main Weapon", "Ranged main hand" }, { "Ranged Offhand Weapon", "Ranged off hand" },
    { "VanityBody", "Camp clothes" }, { "VanityBoots", "Camp shoes" }, { "Underwear", "Underwear" },
    { "MusicalInstrument", "Instrument" },
}

local sessionId
local sequence = 0
local nextSample = 0
local nextPlayerProbe = 0
local sheets = {}
local warned = false
local latestFrame, latestFrameAt
local refreshSequence = 1

local function loadCollector(path, ...)
    local ready, library = pcall(Ext.Require, path)
    if ready and type(library) == "table" and type(library.newCollector) == "function" then
        local started, step, restart = pcall(library.newCollector, ...)
        if started and type(step) == "function" then return step, restart end
    end
end

local freshnessLoaded, freshness = pcall(Ext.Require, "SnapshotFreshness.lua")
local newWriter = freshnessLoaded and type(freshness) == "table" and freshness.newWriter or nil
local leaseProtocol = newWriter and freshness.leaseProtocol
local shouldCollect = newWriter and freshness.shouldCollect
local encodeStableMember = newWriter and freshness.encodeStableMember
local memberJson = newWriter and freshness.memberJson
local positionWriter = newWriter and newWriter(STATE_PATH, 2 * 1024 * 1024, false)
local details, restartDetails = loadCollector("PartyDetails.lua", false, newWriter, true, encodeStableMember, memberJson)
local relations = loadCollector("PartyRelations.lua")
local repertoire, restartRepertoire = loadCollector("Repertoire.lua", newWriter, true, encodeStableMember, memberJson)
local waypoints = loadCollector("Waypoints.lua")

local function encodePosition(frame)
    return Ext.Json.Stringify(frame, { Beautify = false })
end

local function guid(value)
    if type(value) == "string" then
        local id = value:lower():match(GUID_SUFFIX)
        if id ~= NIL_GUID then return id end
    end
end

local function nonempty(value)
    if type(value) == "string" and value:match("%S") then return value end
end

local function finite(value)
    if type(value) == "number" and value > -math.huge and value < math.huge then return value end
end

-- Isolate missing components, localized strings and queries from the rest of the snapshot.
local function optional(read, ...)
    local ok, a, b, c = pcall(read, ...)
    if ok then return a, b, c end
    return nil
end

local function invokeQuery(name, ...)
    return Osi[name](...)
end

local function getField(object, key)
    return object[key]
end

local function field(object, key)
    if object == nil then return nil end
    return optional(getField, object, key)
end

local function translate(value)
    if type(value) == "string" then return nonempty(value) end
    if value ~= nil then
        return nonempty(optional(function() return value:Get() end))
    end
end

local function nameOf(entity)
    local custom = field(entity, "CustomName")
    local display = field(entity, "DisplayName")
    return nonempty(field(custom, "Name"))
        or translate(field(display, "Name"))
        or translate(field(display, "NameKey"))
end

local function className(id)
    local description = optional(Ext.StaticData.Get, id, "ClassDescription")
    return translate(field(description, "DisplayName")) or nonempty(field(description, "Name"))
end

local function classOf(class)
    local id = guid(class.ClassUUID)
    local name = id and className(id)
    local level = finite(class.Level)
    if name and level then
        local subclassId = guid(class.SubClassUUID)
        return { name = name, level = level, subclass = subclassId and className(subclassId) }
    end
end

local function classesOf(entity)
    local rows = field(field(entity, "Classes"), "Classes")
    if not rows then return nil end
    local classes = {}
    for _, class in ipairs(rows) do
        local entry = optional(classOf, class)
        if entry then classes[#classes + 1] = entry end
    end
    if #classes > 0 then return classes end
end

local function abilitiesOf(entity)
    local scores = field(field(entity, "Stats"), "Abilities")
    if not scores then return nil end
    local abilities = {}
    for i, label in ipairs(ABILITIES) do
        abilities[label] = finite(field(scores, i + 1))
    end
    if next(abilities) then return abilities end
end

local function equippedName(id, slot)
    local itemId = guid(Osi.GetEquippedItem(id, slot))
    local item = itemId and Ext.Entity.Get(itemId)
    return item and nameOf(item)
end

local function equipmentOf(id)
    local equipment = {}
    for _, slot in ipairs(EQUIPMENT_SLOTS) do
        local name = optional(equippedName, id, slot[1])
        if name then
            equipment[#equipment + 1] = { slot = slot[2], name = name }
        end
    end
    if #equipment > 0 then return equipment end
end

local function readVitals(entity)
    local health = field(entity, "Health")
    local resistances = field(entity, "Resistances")
    local portrait = nonempty(field(field(entity, "Icon"), "Icon"))
    return {
        name = nameOf(entity),
        portraitIcon = portrait ~= "CustomIconSet" and portrait or nil,
        hp = finite(field(health, "Hp")),
        maxHp = finite(field(health, "MaxHp")),
        ac = finite(field(resistances, "AC")),
    }
end

local function readSheet(id)
    local entity = optional(Ext.Entity.Get, id)
    local row = readVitals(entity)
    row.level = finite(optional(invokeQuery, "GetLevel", id))
    row.classes = optional(classesOf, entity)
    row.abilities = abilitiesOf(entity)
    row.equipment = equipmentOf(id)
    return row
end

local function reservedUserOf(id)
    local user = optional(invokeQuery, "GetReservedUserID", id)
    local integer = type(user) == "number" and math.tointeger(user)
    if integer and integer > 0 and integer <= 0x7fffffff then return integer end
end

local function currentActorOf(user)
    if user then return guid(optional(invokeQuery, "GetCurrentCharacter", user)) end
end

local function isAvatar(id)
    local entity = Ext.Entity.Get(id)
    if entity then return entity.Avatar ~= nil end
end

local function sameRoster(left, right)
    if #left ~= #right then return false end
    for index, member in ipairs(left) do
        if member.id ~= right[index].id then return false end
    end
    return true
end

local function playersOf(now, party, hostId, hostUser, hostCurrentId)
    if #party < 2 then return end
    if now < nextPlayerProbe and latestFrame and sameRoster(party, latestFrame.party) then return end
    local avatarByActor, resolvedCount, avatarCount = {}, 0, 0
    for _, member in ipairs(party) do
        local avatar = optional(isAvatar, member.id)
        if avatar ~= nil then
            avatarByActor[member.id] = avatar
            resolvedCount = resolvedCount + 1
            if avatar then avatarCount = avatarCount + 1 end
        end
    end
    -- Probe a stable solo roster less often. An incomplete roster can recover on
    -- the next position sample, and a changed roster always bypasses this delay.
    nextPlayerProbe = avatarCount < 2 and resolvedCount == #party and now + SOLO_PLAYER_PROBE_MS or now
    if avatarCount < 2 then return end

    local groups, groupByActor = {}, {}
    for _, member in ipairs(party) do
        local id, avatar = member.id, avatarByActor[member.id]
        local user
        if avatar ~= nil then
            user = hostUser
            if id ~= hostId then user = reservedUserOf(id) end
        end
        -- BG3 packs the peer into the upper 16 bits of UserId. Peer 1 is local.
        -- Resolve these volatile IDs within this sample only.
        if user and user >> 16 == 1 then
            local group = groups[user]
            if not group then
                group = { members = {} }
                groups[user] = group
            end
            group.members[#group.members + 1] = id
            groupByActor[id] = group
            if avatar then
                if group.id == nil then group.id = id else group.id = false end
            end
        end
    end

    local players = {}
    for user, group in pairs(groups) do
        if group.id then
            local currentId = hostCurrentId
            if user ~= hostUser then currentId = currentActorOf(user) end
            -- During reassignment the current actor query can still refer to
            -- another controller's character. Fall back within this group.
            group.activeId = groupByActor[currentId] == group and currentId or group.id
            players[#players + 1] = group
        end
    end
    if #players < 2 then return end
    table.sort(players, function(a, b) return a.id < b.id end)
    return players
end

local function sample(now, beaconOnly)
    local party, byId, refreshedSheets = {}, {}, {}
    for _, row in ipairs(Osi.DB_PartyMembers:Get(nil)) do
        local id = guid(row[1])
        if id and not byId[id] and optional(invokeQuery, "IsPartyMember", id, 0) == 1 then
            local member = { id = id, region = nonempty(optional(invokeQuery, "GetRegion", id)) }
            local x, y, z = optional(invokeQuery, "GetPosition", id)
            if member.region and finite(x) and finite(y) and finite(z) then
                member.x, member.y, member.z = x, y, z
            end

            local sheet = sheets[id]
            if beaconOnly or not sheet then
                local fields = readVitals(optional(Ext.Entity.Get, id))
                if sheet then
                    local prior = sheet.fields
                    fields.level, fields.classes = prior.level, prior.classes
                    fields.abilities, fields.equipment = prior.abilities, prior.equipment
                    fields.sheetSequence, fields.sheetEpoch = prior.sheetSequence, prior.sheetEpoch
                end
                sheet = { due = sheet and sheet.due or 0, fields = fields }
            end
            for key, value in pairs(sheet.fields) do member[key] = value end
            party[#party + 1] = member
            byId[id] = member
            refreshedSheets[id] = sheet
        end
    end
    sheets = refreshedSheets
    if #party == 0 then return end

    table.sort(party, function(a, b) return a.id < b.id end)
    local hostId = guid(optional(invokeQuery, "GetHostCharacter"))
    local userId = hostId and reservedUserOf(hostId)
    local currentId = currentActorOf(userId)
    local focus, focusSource = byId[currentId], "current-character"
    if not (focus and focus.region) then focus, focusSource = byId[hostId], "host" end
    if not (focus and focus.region) then
        for _, member in ipairs(party) do
            if member.region then
                focus, focusSource = member, "party"
                break
            end
        end
    end
    if not (focus and focus.region) then return end

    sessionId = sessionId or Ext.Utils.GenerateGuid()
    local payload = {
        schemaVersion = 1,
        campAtlasLeaseProtocol = leaseProtocol,
        sheetProtocol = 1,
        refreshSequence = refreshSequence,
        powerSaving = beaconOnly or nil,
        detailsProtocol = details and 1 or nil,
        relationsProtocol = relations and 1 or nil,
        repertoireProtocol = repertoire and 1 or nil,
        sessionId = sessionId,
        sequence = sequence + 1,
        region = focus.region,
        focusId = focus.id,
        focusSource = focusSource,
        party = party,
        players = playersOf(now, party, hostId, userId, currentId),
    }

    local written
    if positionWriter then
        written = positionWriter(now, payload, party, encodePosition)
    else
        written = Ext.IO.SaveFile(STATE_PATH, encodePosition(payload))
    end
    if not written then
        error("could not write " .. STATE_PATH)
    end
    sequence = payload.sequence
    latestFrame, latestFrameAt = payload, now
end

local function refreshSheet(now, frame)
    local selected
    local focus = sheets[frame.focusId]
    if focus and focus.due == 0 then selected = frame.focusId end
    for _, member in ipairs(frame.party) do
        local candidate = sheets[member.id]
        if candidate and candidate.due <= now and (not selected or candidate.due < sheets[selected].due) then
            selected = member.id
        end
    end
    if not selected then return end
    local fields = optional(readSheet, selected)
    if fields then
        fields.sheetSequence = frame.sequence
        fields.sheetEpoch = optional(Ext.Timer.ClockEpoch)
        sheets[selected] = { fields = fields, due = now + SHEET_INTERVAL_MS }
    else
        sheets[selected].due = now + POSITION_INTERVAL_MS
    end
    return nil, nil, true
end

local detailCollector = { name = "Party details", step = details }
local repertoireCollector = { name = "Repertoire", step = repertoire }
local relationCollector = { name = "Party relations", step = relations }
local waypointCollector = { name = "Waypoints", step = waypoints }
local collectors = { { name = "Basic sheet", step = refreshSheet } }
for _, collector in ipairs({
    detailCollector,
    relationCollector,
    repertoireCollector,
    waypointCollector,
}) do
    if collector.step then collectors[#collectors + 1] = collector end
end
local nextCollector = 1
local spareSinceSample = true
local nextConsumerProbe, nextStandbyRelations = 0, 0
local collectRich = true

local function runCollector(collector, now, deadline, scanOnly, finishUs)
    if collector.retryAt and now < collector.retryAt then return end
    local ok, result, message, worked, scanned = pcall(collector.step, now, latestFrame, deadline, scanOnly, finishUs)
    if not ok or message then
        collector.retryAt = now + ERROR_BACKOFF_MS
        if not collector.warned then
            Ext.Utils.PrintWarning("[BG3 Companion Exporter] " .. collector.name .. ": " .. tostring(message or result))
            collector.warned = true
        end
        return true
    end
    return worked, scanned
end

local function resumeScan(collector, deadline, finishUs)
    if not collector.step then return end
    local now = Ext.Timer.MonotonicTime()
    if now < deadline and (not finishUs or micros() < finishUs) then
        runCollector(collector, now, deadline, true, finishUs)
    end
end

-- These callbacks only reset Lua state. The story and entities are read from a running tick.
local function resetSession()
    sessionId = nil
    latestFrame, latestFrameAt = nil, nil
    sequence = 0
    nextSample = 0
    nextPlayerProbe = 0
    sheets = {}
    nextCollector = 1
    spareSinceSample = true
    refreshSequence, nextConsumerProbe, nextStandbyRelations = 1, 0, 0
    collectRich = true
    if shouldCollect and freshness.resetActivity then freshness.resetActivity() end
    for _, collector in ipairs(collectors) do
        collector.retryAt, collector.warned = nil, nil
    end
    warned = false
end

Ext.Events.SessionLoading:Subscribe(resetSession)
Ext.Events.SessionLoaded:Subscribe(resetSession)

Ext.Events.Tick:Subscribe(function()
    local now = Ext.Timer.MonotonicTime()
    local positionDue = now >= nextSample
    local consumerDue = shouldCollect and (positionDue or (not collectRich and now >= nextConsumerProbe))
    local ownerDue = not collectRich and relations and latestFrame and now >= nextStandbyRelations
    local frameReady = collectRich and latestFrame and now - latestFrameAt < 3000
    if not (positionDue or consumerDue or frameReady or ownerDue) then return end
    if tostring(Ext.Utils.GetGameState()) ~= "Running" then return end

    if consumerDue then
        nextConsumerProbe = now + POSITION_INTERVAL_MS
        local ok, ready = pcall(shouldCollect, now)
        if not ok then ready = true end
        if ready ~= collectRich then
            collectRich, positionDue = ready, true
            if ready then
                -- Cached rows remain visible with their original clocks. Only
                -- samples taken after this boundary can be called live again.
                refreshSequence, nextCollector = sequence + 1, 1
                for _, sheet in pairs(sheets) do sheet.due = 0 end
            else
                nextStandbyRelations = now
                if restartDetails then restartDetails() end
                if restartRepertoire then restartRepertoire() end
            end
        end
    end

    if positionDue then
        nextSample = now + (collectRich and POSITION_INTERVAL_MS or BEACON_INTERVAL_MS)
        local noSpareTick = not spareSinceSample
        spareSinceSample = false
        local ok, message = pcall(sample, now, not collectRich)
        if not ok then
            spareSinceSample = true
            nextSample = now + ERROR_BACKOFF_MS
            if not warned then
                Ext.Utils.PrintWarning("[BG3 Companion Exporter] " .. tostring(message))
                warned = true
            end
        end
        -- If every tick is a position tick, a successful position sample also gives
        -- one collector a turn. The normal cadence leaves those turns separate.
        if not collectRich or latestFrameAt ~= now or not noSpareTick then return end
        now = Ext.Timer.MonotonicTime()
    elseif ownerDue then
        -- Keep the tiny ownership graph warm so followers stay grouped on
        -- first open, even while inventory and spell scanning are suspended.
        nextStandbyRelations = now + STANDBY_RELATIONS_MS
        if now - latestFrameAt < 3000 then
            runCollector(relationCollector, now, now + RICH_SCAN_BUDGET_MS, false)
        end
        return
    elseif frameReady then
        spareSinceSample = true
    else
        return
    end

    -- Idle collectors yield. An active scan can use the remainder of a cheap tick.
    local deadline = now + RICH_SCAN_BUDGET_MS
    local usec = not positionDue and type(micros) == "function" and micros()
    local finishUs = type(usec) == "number" and usec >= 0 and usec < math.huge and usec + CATCH_UP_US or nil
    for _ = 1, #collectors do
        local collector = collectors[nextCollector]
        nextCollector = nextCollector % #collectors + 1
        local worked, scanned
        if not positionDue or collector ~= waypointCollector then
            worked, scanned = runCollector(collector, now, deadline, false, finishUs)
        end
        if worked then
            if not positionDue then
                if collector ~= detailCollector then
                    resumeScan(detailCollector, deadline, finishUs)
                elseif scanned then
                    resumeScan(repertoireCollector, deadline, finishUs)
                end
            end
            return
        end
    end
end)
