local DETAIL_PATH = "BG3Companion/details.json"
local DETAIL_BYTES_LIMIT = 2097152
local WORK_BUDGET_MS = 2
local WORK_ITEMS_PER_TICK = 12
local FIRST_SCAN_ITEMS = 96
local FIRST_SCAN_US = 900
local SCAN_PAUSE_MS = 400
local INVENTORY_LIMIT = 2048
local INVENTORY_VISIT_LIMIT = 4096
local INVENTORY_DEPTH_LIMIT = 16
local INVENTORY_CONTAINER_LIMIT = 256
local STATUS_VISIT_LIMIT = 384
local STATUS_LIMIT = 64
local PREPARED_VISIT_LIMIT = 512
local SPELL_VISIT_LIMIT = 4096
local SPELL_LIMIT = 1024
local COMPACT_SPELL_LIMIT = 256
local NIL_GUID = "00000000-0000-0000-0000-000000000000"
local GUID_SUFFIX = "(%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x)$"
local injectedInventory = ...
local inventoryMetadata = type(injectedInventory) == "table" and injectedInventory
    or Ext.Require("InventoryMetadata.lua")
local getStat, statAttribute = inventoryMetadata.getStat, inventoryMetadata.statAttribute
local INVENTORY_UI_PATH = "BG3Companion/inventory-ui.json"

local EQUIPMENT_SLOTS = {
    { "Helmet", "Head" }, { "Cloak", "Cloak" }, { "Breast", "Chest" },
    { "Gloves", "Hands" }, { "Boots", "Feet" }, { "Amulet", "Amulet" },
    { "Ring", "Ring 1" }, { "Ring2", "Ring 2" },
    { "Melee Main Weapon", "Melee main hand" }, { "Melee Offhand Weapon", "Melee off hand" },
    { "Ranged Main Weapon", "Ranged main hand" }, { "Ranged Offhand Weapon", "Ranged off hand" },
    { "VanityBody", "Camp clothes" }, { "VanityBoots", "Camp shoes" }, { "Underwear", "Underwear" },
    { "MusicalInstrument", "Instrument" },
}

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

local function sheetLabel(definition, attributes)
    local display = statAttribute(definition, attributes, "DisplayName")
    if type(display) == "string" and display:match("^h[%xg]+[;]?%d*$") then
        local handle = display:match("^([^;]+)")
        return nonempty(optional(Ext.Loca.GetTranslatedString, handle, ""))
    end
    return translate(display)
end

local function portraitVisible(flags)
    if type(flags) == "string" then
        return not flags:find("DisablePortraitIndicator", 1, true)
    end
    for _, flag in pairs(flags or {}) do
        if tostring(flag) == "DisablePortraitIndicator" then return false end
    end
    return true
end

local function collectStatus(job, status)
    local id = nonempty(field(status, "StatusId"))
    local def, attributes = getStat(id)
    local name = sheetLabel(def, attributes)
    local icon = nonempty(statAttribute(def, attributes, "Icon"))
    if not (name and icon and optional(portraitVisible, statAttribute(def, attributes, "StatusPropertyFlags"))) then return end
    local key = table.concat({ id, name, icon }, "\31")
    if job.sheetSeen[key] then return end
    job.sheetSeen[key] = true
    job.statuses[#job.statuses + 1] = { id = id, name = name, icon = icon }
end

local function preparationKey(spell)
    local origin = nonempty(field(spell, "OriginatorPrototype"))
    local source = nonempty(field(spell, "Source"))
    if origin and source then return origin .. "\31" .. source end
end

local function collectPrepared(job, spell)
    local key = preparationKey(spell)
    if key then job.prepared[key] = true end
end

-- A high-level caster can have hundreds of raw upcasts. Keep immutable,
-- display rows only while they are referenced. Recheck stat values each scan
-- because a mod can change them. Never cache a game handle or a prepared bit.
local function collectSpell(job, spell)
    local identity = field(spell, "Id")
    local id = nonempty(field(identity, "Prototype"))
    if not id then return end
    local def, attributes = getStat(id)
    local name = sheetLabel(def, attributes)
    if not name then return end
    local icon = nonempty(statAttribute(def, attributes, "Icon"))
    local level = finite(tonumber((statAttribute(def, attributes, "Level"))))
    local row = job.labels[id]
    if not row or row.name ~= name or row.icon ~= icon or row.level ~= level then
        row = { id = id, name = name, icon = icon, level = level }
        job.labels[id] = row
    end
    local index = job.spellSeen[id]
    if not index then
        index = #job.spells + 1
        job.spellSeen[id], job.spells[index] = index, row
    end
    if not job.spells[index].prepared and job.prepared[preparationKey(identity)] then
        job.spells[index] = { id = id, name = row.name, icon = row.icon, level = row.level, prepared = true }
    end
end

local function sheetRows(entity, phase)
    if phase == 1 then
        return field(field(field(entity, "ServerCharacter"), "StatusManager"), "Statuses")
    elseif phase == 2 then
        return field(field(entity, "SpellBookPrepares"), "PreparedSpells")
    end
    return field(field(entity, "SpellBook"), "Spells")
end

-- The scope lasts one tick. Read a fresh view if the scan resumes on a later tick.
local function stepSheet(job, scope)
    local phase = job.sheetPhase
    if scope.phase ~= phase then
        local rows = sheetRows(scope.entity, phase)
        scope.phase, scope.rows = phase, rows
        scope.size = rows and optional(function() return #rows end)
    end
    local record, visitLimit, resultLimit, collected, truncated
    if phase == 1 then
        record, visitLimit, resultLimit = collectStatus, STATUS_VISIT_LIMIT, STATUS_LIMIT
        collected, truncated = #job.statuses, "statusesTruncated"
    elseif phase == 2 then
        record, visitLimit, resultLimit = collectPrepared, PREPARED_VISIT_LIMIT, math.huge
        collected, truncated = 0, "spellsTruncated"
    else
        record, visitLimit, resultLimit = collectSpell, SPELL_VISIT_LIMIT, SPELL_LIMIT
        collected, truncated = #job.spells, "spellsTruncated"
    end
    local size = scope.size
    if not size or job.sheetIndex > size then
        job.sheetPhase, job.sheetIndex = job.sheetPhase + 1, 1
    elseif job.sheetIndex > visitLimit or collected >= resultLimit then
        job.detail[truncated] = true
        job.sheetPhase, job.sheetIndex = job.sheetPhase + 1, 1
    else
        local entry = field(scope.rows, job.sheetIndex)
        job.sheetIndex = job.sheetIndex + 1
        if entry then optional(record, job, entry) end
    end
end

local function itemTemplate(item)
    return field(field(item, "ServerItem"), "Template")
end

local function itemIcon(item, template)
    local icon = nonempty(field(field(item, "Icon"), "Icon"))
    if icon then return icon end
    local icons = field(field(item, "ServerIconList"), "Icons")
    local first = icons and nonempty(field(field(icons, 1), "Icon"))
    if first and not field(icons, 2) then return first end
    return nonempty(field(template, "Icon"))
end

local function describeItem(item, id, location)
    local template = itemTemplate(item)
    local count = finite(optional(invokeQuery, "GetStackAmount", id))
    local statsId = nonempty(field(field(item, "Data"), "StatsId"))
    local templateId = guid(optional(invokeQuery, "GetTemplate", id)) or guid(field(template, "Id"))
    local name = nameOf(item)
    if not statsId and not templateId and not name then return nil end
    local stats, attributes = getStat(statsId)
    local entry = {
        id = id,
        templateId = templateId,
        statsId = statsId,
        icon = optional(itemIcon, item, template),
        name = name,
        count = count and count >= 1 and count or nil,
        rarity = nonempty(statAttribute(stats, attributes, "Rarity")),
    }
    local children
    if location then
        children = optional(inventoryMetadata.itemFacts, item, id, entry, stats, attributes, location)
    end
    return entry, children
end


local function primarySlots(owner)
    return inventoryMetadata.primarySlots(owner)
end

local function newJob(id, inventoryOnly)
    local entity = optional(Ext.Entity.Get, id)
    local detail = { id = id }
    if not inventoryOnly then
        detail.classes = optional(classesOf, entity)
        local portrait = nonempty(field(field(entity, "Icon"), "Icon"))
        if portrait ~= "CustomIconSet" then detail.portraitIcon = portrait end
    end
    return {
        detail = detail, gear = {}, items = {}, seen = {}, visits = 0, equipIndex = 1,
        sheetPhase = inventoryOnly and 4 or 1, sheetIndex = 1,
        statuses = {}, spells = {}, prepared = {}, sheetSeen = {}, spellSeen = {},
        inventories = { { id = id, depth = 0, visited = 0 } }, inventoryIndex = 1,
        inventoryOnly = inventoryOnly,
    }
end

local function readEquipment(job)
    local slot = EQUIPMENT_SLOTS[job.equipIndex]
    local itemId = guid(optional(invokeQuery, "GetEquippedItem", job.detail.id, slot[1]))
    job.equipIndex = job.equipIndex + 1
    if not itemId or job.seen[itemId] then return end
    job.seen[itemId] = true
    if job.inventoryOnly then return end
    local item = optional(Ext.Entity.Get, itemId)
    local entry = optional(describeItem, item, itemId) or { id = itemId }
    entry.slot = slot[2]
    job.gear[#job.gear + 1] = entry
end

local function truncate(job, reason)
    job.detail.inventoryTruncated = true
    job.detail.inventoryCoverage = job.detail.inventoryCoverage or reason
end

local function beginContainer(job, container)
    local owner = optional(Ext.Entity.Get, container.id)
    local slots = owner and optional(primarySlots, owner)
    if not slots then
        if container.depth ~= 0 then truncate(job, "Inventory changed during scan") end
        return nil
    end
    if container.depth == 0 then job.detail.inventoryAvailable = true end
    local size = optional(function() return #slots end)
    if type(size) == "number" then
        container.expected = container.expected or size
        if container.expected ~= size then
            truncate(job, "Inventory changed during scan")
        end
    end
    return pairs(slots)
end

local function describeInventoryFacts(item, id, location)
    local statsId = nonempty(field(field(item, "Data"), "StatsId"))
    local stats, attributes = getStat(statsId)
    local count = finite(optional(invokeQuery, "GetStackAmount", id))
    local row = {
        id = id, statsId = statsId, count = count and count >= 1 and count or nil,
        rarity = nonempty(statAttribute(stats, attributes, "Rarity")),
    }
    local children = optional(inventoryMetadata.itemFacts, item, id, row, stats, attributes, location)
    return row, children
end

local function collectEntry(job, container, entry)
    local entity = field(entry, "Item")
    local id = guid(field(field(entity, "Uuid"), "EntityUuid"))
    if not id or job.seen[id] then return end
    job.seen[id] = true
    local describe = job.inventoryOnly and describeInventoryFacts or describeItem
    local item, children = optional(describe, entity, id, entry)
    if item then
        item.containerId = container.depth > 0 and container.id or nil
        job.items[#job.items + 1] = item
    end
    if children or (field(entity, "InventoryOwner") and optional(primarySlots, entity)) then
        if #job.inventories < INVENTORY_CONTAINER_LIMIT and container.depth < INVENTORY_DEPTH_LIMIT then
            job.inventories[#job.inventories + 1] = { id = id, depth = container.depth + 1, visited = 0 }
        else
            truncate(job, "Container limit reached")
        end
    end
end

local function stepJob(job, now, deadline, finishUs)
    local expires = math.min(deadline or math.huge, now + (job.inventoryOnly and 1 or WORK_BUDGET_MS))
    local scope, iterator, proxy
    local sheet
    local bookOnly = job.sheetPhase == 3 and not job.firstScan
    local first = finishUs and (job.firstScan or bookOnly)
    local micros = Ext.Timer.MicrosecTime
    if first then finishUs = math.min(finishUs, micros() + FIRST_SCAN_US) end
    for _ = 1, (first and FIRST_SCAN_ITEMS or job.inventoryOnly and 6 or WORK_ITEMS_PER_TICK) do
        if first then
            if micros() >= finishUs then return false end
        elseif Ext.Timer.MonotonicTime() >= expires then
            return false
        end
        if job.equipIndex <= #EQUIPMENT_SLOTS then
            readEquipment(job)
        elseif job.sheetPhase <= 3 then
            sheet = sheet or { entity = optional(Ext.Entity.Get, job.detail.id) }
            stepSheet(job, sheet)
            if bookOnly and job.sheetPhase ~= 3 then return false end
        else
            local container = job.inventories[job.inventoryIndex]
            if not container then return true end
            if job.visits >= INVENTORY_VISIT_LIMIT or #job.items >= INVENTORY_LIMIT then
                truncate(job, "Item limit reached")
                return true
            end
            if scope ~= container then
                scope = container
                iterator, proxy = beginContainer(job, container)
            end
            local ok, key, entry
            if iterator then ok, key, entry = pcall(iterator, proxy, container.cursor) end
            if key == nil then
                if iterator and (not ok or (container.expected and container.visited ~= container.expected)) then
                    truncate(job, "Inventory changed during scan")
                end
                job.inventoryIndex = job.inventoryIndex + 1
            else
                container.cursor = key
                container.visited = container.visited + 1
                job.visits = job.visits + 1
                collectEntry(job, container, entry)
            end
        end
    end
    return false
end

local function completed(job, sequence)
    local detail = job.detail
    detail.sampleSequence = sequence
    local epoch = Ext.Timer.ClockEpoch()
    if type(epoch) == "number" then
        detail.sampleEpoch = epoch
    end
    if job.inventoryOnly then
        return {id = detail.id, sampleEpoch = detail.sampleEpoch, sampleSequence = sequence, items = job.items}
    end
    if #job.gear > 0 then detail.equipment = job.gear end
    if #job.statuses > 0 then detail.statuses = job.statuses end
    if #job.spells > 0 then detail.spells = job.spells end
    if detail.inventoryAvailable then detail.inventory = job.items end
    if detail.inventoryAvailable and not detail.inventoryCoverage then
        detail.inventoryCoverage = "complete"
        detail.inventoryTruncated = false
    end
    return detail
end

-- Extra compatibility spell rows must never displace another member's
-- equipment or bag. Use the old per-member allowance only under byte pressure.
local function compactSpellList(entry)
    if entry.compact then return entry.compact end
    local content = entry.content
    if not content or not content.spells or #content.spells <= COMPACT_SPELL_LIMIT then return entry end
    local short = {}
    for key, value in pairs(content) do short[key] = value end
    short.spells, short.spellsTruncated = {}, true
    for index = 1, COMPACT_SPELL_LIMIT do short.spells[index] = content.spells[index] end
    local encoded = Ext.Json.Stringify(short, { Beautify = false })
    entry.compact = { content = short, encoded = encoded, bytes = #encoded,
        sampleEpoch = entry.sampleEpoch, sampleSequence = entry.sampleSequence }
    return entry.compact
end

local function prepare(frame, members, inventoryOnly)
    local party, retained = {}, {}
    local bytes, total = 256, 256
    for _, member in ipairs(frame.party) do
        local entry = members[member.id]
        if entry then total = total + entry.bytes + 1 end
    end
    for _, member in ipairs(frame.party) do
        local entry = members[member.id]
        if entry then
            retained[member.id] = entry
            if not inventoryOnly and total > DETAIL_BYTES_LIMIT then
                local smaller = compactSpellList(entry)
                total = total - entry.bytes + smaller.bytes
                entry = smaller
            end
            if bytes + entry.bytes <= DETAIL_BYTES_LIMIT then
                party[#party + 1] = entry
                bytes = bytes + entry.bytes + 1
            elseif not inventoryOnly then
                local partial = {
                    id = member.id, sampleSequence = entry.sampleSequence,
                    sampleEpoch = entry.sampleEpoch, inventoryTruncated = true,
                    inventoryCoverage = "Snapshot size limit reached",
                }
                party[#party + 1] = {
                    content = partial, encoded = Ext.Json.Stringify(partial, { Beautify = false }),
                }
                bytes = bytes + 180
            end
        end
    end
    local payload = { schemaVersion = 1, sessionId = frame.sessionId, sequence = frame.sequence }
    if not inventoryOnly then payload.inventoryMetadataVersion = 1 end
    return payload, party, retained
end

local function encode(payload, party, memberJson)
    if #party == 0 then
        payload.party = party
        return Ext.Json.Stringify(payload, { Beautify = false })
    end
    -- Keep complete member JSON assembly on the full-publication path.
    local rows = {}
    for index, member in ipairs(party) do rows[index] = member.encoded or memberJson(member) end
    local header = Ext.Json.Stringify(payload, { Beautify = false })
    return header:sub(1, -2) .. ',"party":[' .. table.concat(rows, ",") .. "]}"
end

local function newCollector(inventoryOnly, newWriter, stagePublication, encodeStableMember, memberJson)
    local publish = newWriter and newWriter(DETAIL_PATH, DETAIL_BYTES_LIMIT, true)
    local session, focus, job
    local index, nextScan = 0, 0
    local members, labels

    local function encodeDetail(detail, now)
        local entry
        if encodeStableMember then
            entry = encodeStableMember(detail, members[detail.id])
        else
            local encoded = Ext.Json.Stringify(detail, { Beautify = false })
            entry = { encoded = encoded, bytes = #encoded, content = detail }
        end
        entry.id, entry.when = detail.id, now
        entry.sampleSequence, entry.sampleEpoch = detail.sampleSequence, detail.sampleEpoch
        return entry
    end

    local function encodeFrame(payload, party)
        return encode(payload, party, memberJson)
    end

    local function publishDetail(now, frame, entry)
        members[job.detail.id] = entry
        job, nextScan = nil, now + (inventoryOnly and 950 or SCAN_PAUSE_MS)
        if stagePublication then
            for _, member in ipairs(frame.party) do
                local prior = members[member.id]
                if not prior or prior.sampleSequence < (frame.refreshSequence or 1) then
                    nextScan = now
                    break
                end
            end
        end
        local payload, party, retained = prepare(frame, members, inventoryOnly)
        members = retained
        if publish then
            if not publish(now, payload, party, encodeFrame) then return nil, "Detail snapshot could not be written", true end
        else
            local json = encodeFrame(payload, party)
            if #json > DETAIL_BYTES_LIMIT then return nil, "Detail snapshot exceeds local limit", true end
            local path = inventoryOnly and INVENTORY_UI_PATH or DETAIL_PATH
            if not Ext.IO.SaveFile(path, json) then return nil, "Detail snapshot could not be written", true end
        end
        return #party, nil, true
    end

    local function step(now, frame, deadline, scanOnly, finishUs)
        if session ~= frame.sessionId then
            session, focus, job = frame.sessionId, nil, nil
            index, nextScan, members, labels = 0, 0, {}, setmetatable({}, { __mode = "v" })
        end
        if #frame.party == 0 then return end
        if job then
            local active = false
            for _, member in ipairs(frame.party) do
                if member.id == job.detail.id then active = true; break end
            end
            if not active then job = nil end
        end
        if not job then
            if scanOnly or now < nextScan then return end
            local selected
            if focus ~= frame.focusId then
                focus = frame.focusId
                selected = focus
            end
            if not selected and stagePublication then
                local oldest
                for _, member in ipairs(frame.party) do
                    local prior = members[member.id]
                    if not prior then selected = member.id; break end
                    if not oldest or prior.when < oldest.when then oldest = prior end
                end
                selected = selected or oldest.id
            end
            if not selected then
                index = index % #frame.party + 1
                selected = frame.party[index].id
            end
            job = newJob(selected, inventoryOnly)
            job.labels = labels
            local prior = members[selected]
            job.firstScan = stagePublication and not inventoryOnly
                and (not prior or prior.sampleSequence < (frame.refreshSequence or 1))
        end
        if scanOnly and job.complete then return end
        if job.encoded then return publishDetail(now, frame, job.encoded) end
        if job.complete then
            job.encoded = encodeDetail(job.complete, job.completedAt)
            return nil, nil, true
        end
        if not stepJob(job, now, deadline, finishUs) then return nil, nil, true, true end
        local detail = completed(job, frame.sequence)
        if stagePublication then
            job.complete = detail
            job.completedAt = now
            return nil, nil, true, true
        end
        return publishDetail(now, frame, encodeDetail(detail, now))
    end

    local function restartScan()
        job, focus, nextScan = nil, nil, 0
    end
    return step, restartScan
end

local TEMP_OWNER = "CampAtlasDetailsOnly"
local INVENTORY_UI_OWNER = "CampAtlasInventoryUI"

local function readFrame(expectedAvatar)
    local raw = Ext.IO.LoadFile("BG3Companion/state.json")
    local frame = raw and Ext.Json.Parse(raw)
    if type(frame) ~= "table" or frame.schemaVersion ~= 1
        or type(frame.sessionId) ~= "string" or type(frame.sequence) ~= "number"
        or type(frame.party) ~= "table" then return nil end
    for _, member in ipairs(frame.party) do
        if member.id == expectedAvatar then return frame end
    end
end

local function running()
    return tostring(Ext.Utils.GetGameState()) == "Running"
end

local function temporaryStatus(key)
    local owner = _G[key]
    if not owner then return { active = false } end
    return {
        active = true, sessionId = owner.session, sequence = owner.sequence,
        memberCount = owner.memberCount, lastError = owner.lastError,
    }
end

local function startTemporary(expectedAvatar, expectedSession)
    local inventoryOnly = expectedSession ~= nil
    local key = inventoryOnly and INVENTORY_UI_OWNER or TEMP_OWNER
    if not Ext.IsServer() or not running() or not guid(expectedAvatar)
        or Osi.IsPartyMember(expectedAvatar, 0) ~= 1 then
        return { active = false, reason = "Expected running party required" }
    end
    if _G[key] then return temporaryStatus(key) end
    local first = readFrame(expectedAvatar)
    if not first then return { active = false, reason = "Matching exporter frame required" } end
    if inventoryOnly then
        if first.sessionId ~= expectedSession or first.detailsProtocol ~= 1 then
            return { active = false, reason = "Matching older detail exporter required" }
        end
        local raw = Ext.IO.LoadFile(DETAIL_PATH)
        local prior = raw and Ext.Json.Parse(raw)
        if not prior or prior.sessionId ~= expectedSession or prior.inventoryMetadataVersion then
            return { active = false, reason = "Existing detail snapshot already has inventory metadata or is stale" }
        end
    elseif first.detailsProtocol == 1 then
        return { active = false, reason = "Packaged details already enabled" }
    end
    local owner = { session = first.sessionId }
    local step = newCollector(inventoryOnly)
    local frame, lastAdvance, nextRead = first, Ext.Timer.MonotonicTime(), 0
    function owner.stop()
        if owner.tick then Ext.Events.Tick:Unsubscribe(owner.tick) end
        if owner.loading then Ext.Events.SessionLoading:Unsubscribe(owner.loading) end
        if _G[key] == owner then _G[key] = nil end
    end

    local ok, reason = pcall(function()
        owner.loading = Ext.Events.SessionLoading:Subscribe(owner.stop)
        owner.tick = Ext.Events.Tick:Subscribe(function()
            local now = Ext.Timer.MonotonicTime()
            if not running() then return end
            local success, count, writeError = pcall(function()
                if now >= nextRead then
                    nextRead = now + (inventoryOnly and 350 or 125)
                    local latest = readFrame(expectedAvatar)
                    if latest and latest.sessionId ~= owner.session then owner.stop(); return end
                    if latest and latest.sequence > frame.sequence then
                        frame, lastAdvance = latest, now
                    end
                end
                if now - lastAdvance >= 3000 then return end
                local result, failure = step(now, frame)
                if result then owner.sequence = frame.sequence end
                return result, failure
            end)
            if success and count then owner.memberCount = count end
            owner.lastError = success and writeError or (not success and tostring(count) or nil)
        end)
    end)
    if not ok then owner.stop(); error(reason) end
    _G[key] = owner
    return temporaryStatus(key)
end

return {
    newCollector = newCollector,
    startTemporary = startTemporary,
    inventoryTemporaryStatus = function() return temporaryStatus(INVENTORY_UI_OWNER) end,
    stopInventoryTemporary = function(expectedSession)
        local owner = _G[INVENTORY_UI_OWNER]
        if owner and owner.session == expectedSession then owner.stop() end
        return temporaryStatus(INVENTORY_UI_OWNER)
    end,
}
