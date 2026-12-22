local SNAPSHOT_PATH = "BG3Companion/repertoire.json"
local FRAME_PATH = "BG3Companion/state.json"
local TEMP_OWNER = "CampAtlasRepertoireOnly"
local BYTE_LIMIT = 1536 * 1024
local BOOK_LIMIT = 4096
local WORK_ITEMS = 16
local FIRST_SCAN_ITEMS = 144
local FIRST_SCAN_US = 900
local BUDGET_MS = 2
local PROGRESSION_WORK_ITEMS = 96
local PROGRESSION_BUDGET_US = 900
local PARTY_REFRESH_MS = 14000
local NIL_GUID = "00000000-0000-0000-0000-000000000000"
local GUID_SUFFIX = "(%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x)$"
local SPELL_RESOURCES = {
    SpellSlot = "d136c5d9-0ff0-43da-acce-a74a07f8d6bf",
    WarlockSpellSlot = "e9127b70-22b7-42a1-b172-d02f828f260a",
}
local BOOK_GROUPS = { "known", "prepared", "prepare", "exchange", "actions", "bonus", "reactions", "other" }
local ACTION_GROUPS = { action = "actions", bonus = "bonus", reaction = "reactions" }
local RESOURCE_TYPES = { ActionPoint = "action", BonusActionPoint = "bonus", ReactionActionPoint = "reaction" }
local SOURCE_NAMES = {
    ProgressionClass = "class", ProgressionSubClass = "class", ProgressionRace = "race",
    ProgressionBackground = "background", Feat = "feat", Item = "equipment",
    WeaponSpell = "weapon", SpellSet = "natural", Osiris = "character", Boost = "boost",
}
local injectedMetadata = ...
local statMetadata = type(injectedMetadata) == "table" and injectedMetadata or Ext.Require("InventoryMetadata.lua")
local getStat, statAttribute = statMetadata.getStat, statMetadata.statAttribute

local function try(fn, ...)
    local ok, value = pcall(fn, ...)
    if ok then return value end
    return nil
end

local function getField(value, key)
    return value[key]
end

local function field(value, key)
    -- A missing optional component must supply an explicit nil to tonumber.
    if value == nil then return nil end
    return try(getField, value, key)
end

local function arraySize(values)
    if values ~= nil then return try(function() return #values end) end
end

local function text(value)
    if type(value) == "string" and value:match("%S") then return value end
end

local function guid(value)
    local id = type(value) == "string" and value:lower():match(GUID_SUFFIX)
    if id and id ~= NIL_GUID then return id end
end

local function translation(value)
    if type(value) == "string" then
        local handle = value:match("^(h[%xg]+);?%d*$")
        if handle then return text(try(Ext.Loca.GetTranslatedString, handle, "")) end
        return text(value)
    end
    return value and text(try(function() return value:Get() end))
end

local function hasFlag(flags, name)
    if type(flags) == "string" then return (";" .. flags .. ";"):find(";" .. name .. ";", 1, true) ~= nil end
    for _, value in pairs(flags or {}) do
        if value == name then return true end
    end
    return false
end

local function actionTypes(costs)
    if type(costs) ~= "string" then return {} end
    if costs == "" then return { "free" } end
    local types, seen = {}, {}
    for resource, amount in costs:gmatch("([%a][%w_]+):([^;:]+)") do
        local category = RESOURCE_TYPES[resource]
        if category and tonumber(amount) ~= 0 and not seen[category] then
            seen[category] = true
            types[#types + 1] = category
        end
    end
    return #types > 0 and types or { "other" }
end

local function slotRank(costs)
    if type(costs) ~= "string" then return nil end
    for resource, rank in costs:gmatch("([%a][%w_]+):[^;:]+:[^;:]+:(%d+)") do
        if resource == "SpellSlotsGroup" or SPELL_RESOURCES[resource] then return tonumber(rank), resource end
    end
end

local function slotCapacity(entity)
    local resources = field(field(entity, "ActionResources"), "Resources")
    if not resources then return nil end
    local levels = { SpellSlotsGroup = {} }
    for name, id in pairs(SPELL_RESOURCES) do
        local available = {}
        levels[name] = available
        for _, entry in ipairs(field(resources, id) or {}) do
            local rank = tonumber(field(entry, "Level") or field(entry, "ResourceId"))
            local max = tonumber(field(entry, "MaxAmount"))
            if rank and max and max > 0 then
                available[rank], levels.SpellSlotsGroup[rank] = true, true
            end
        end
    end
    if next(levels.SpellSlotsGroup) then return levels end
end

local function spellMetadata(cache, id)
    if cache[id] ~= nil then return cache[id] or nil end
    local stats, attributes = getStat(id)
    local name = translation(statAttribute(stats, attributes, "DisplayName"))
    if not name then cache[id] = false; return nil end
    local flags = statAttribute(stats, attributes, "SpellFlags")
    local costs = statAttribute(stats, attributes, "UseCosts")
    local result = {
        id = id, name = name, icon = text(statAttribute(stats, attributes, "Icon")),
        level = tonumber(statAttribute(stats, attributes, "Level")) or 0,
        kind = hasFlag(flags, "IsSpell") and "spell" or "ability",
        hidden = hasFlag(flags, "IsHidden") or hasFlag(flags, "Hidden"),
        costs = type(costs) == "string" and costs or nil,
        actionTypes = actionTypes(costs),
        root = text(statAttribute(stats, attributes, "RootSpellID")),
        container = text(statAttribute(stats, attributes, "SpellContainerID")),
        children = text(statAttribute(stats, attributes, "ContainerSpells")),
        powerLevel = tonumber(statAttribute(stats, attributes, "PowerLevel")),
    }
    cache[id] = result
    return result
end

local function spellIdentity(spell)
    local id = text(field(spell, "Prototype"))
    local origin = text(field(spell, "OriginatorPrototype")) or id
    if not origin then return nil end
    local progression = guid(field(spell, "ProgressionSource"))
    local source = guid(field(spell, "Source"))
    local sourceType = field(spell, "SourceType")
    sourceType = sourceType and tostring(sourceType) or ""
    local namespace = table.concat({ progression or "", source or "", sourceType }, "\31")
    return origin .. "\31" .. namespace, id, origin, progression, sourceType, namespace, source
end

local function classInfo(job, entity, id, subclassId, level)
    local class = id and try(Ext.StaticData.Get, id, "ClassDescription")
    local sub = subclassId and try(Ext.StaticData.Get, subclassId, "ClassDescription")
    if not class then return nil end
    local name = translation(field(class, "DisplayName")) or text(field(class, "Name"))
    if not name then return nil end
    local subclass = translation(field(sub, "DisplayName")) or text(field(sub, "Name"))
    local prepare = field(class, "MustPrepareSpells") == true or field(sub, "MustPrepareSpells") == true
    local entry = { id = id, name = name, level = level, subclassId = subclassId, subclass = subclass,
        mode = prepare and "prepare" or "none" }
    job.result.classes[#job.result.classes + 1] = entry
    job.classById[id] = { row = entry, label = name, tableId = guid(field(class, "ProgressionTableUUID")) }
    if subclassId then
        job.classById[subclassId] = { row = entry, label = subclass or name,
            tableId = guid(field(sub, "ProgressionTableUUID")) }
    end
    if prepare then
        local limits = field(field(entity, "SpellBookPrepares"), "ClassPreparedSpellCount")
        local limit = tonumber(field(limits, id))
        if limit and limit > 0 then entry.prepareLimit = limit end
    end
    return entry
end

local function note(job, message)
    local notes = job.result.notes
    if not job.noted[message] then notes[#notes + 1] = message; job.noted[message] = true end
    if job.result.coverage == "complete" then job.result.coverage = "partial" end
end

local function newJob(id, entity)
    local groups = {}
    for _, name in ipairs(BOOK_GROUPS) do groups[name] = {} end
    local result = { coverage = "complete", groups = groups, classes = {}, notes = {} }
    local job = { id = id, result = result, known = {}, prepared = {}, playerPrepared = {}, learned = {},
        families = {}, classById = {}, noted = {}, phase = 1, index = 1, raw = {}, present = {}, exact = {},
        picked = {}, feats = {}, currentlyInClass = {}, exchange = {}, interruptSeen = {},
        slots = slotCapacity(entity) }
    for _, class in ipairs(field(field(entity, "Classes"), "Classes") or {}) do
        classInfo(job, entity, guid(field(class, "ClassUUID")), guid(field(class, "SubClassUUID")), field(class, "Level"))
    end
    return job
end

local function setFor(map, key)
    if not map[key] then map[key] = {} end
    return map[key]
end

local function contains(map, key, id)
    return key and map[key] and map[key][id]
end

local function currentRow(metadata, category, source, class, selection)
    return { id = metadata.id, name = metadata.name, icon = metadata.icon, level = metadata.level,
        kind = metadata.kind, actionTypes = metadata.actionTypes, useCosts = metadata.costs,
        category = category, source = source, sourceClass = class and class.label,
        classId = class and class.row.id, selection = selection }
end

local function familyOf(job, cache, spell)
    local metadata = spell.metadata
    local origin = spellMetadata(cache, spell.origin)
    local container = metadata.container or (origin and origin.container)
    local family = origin or metadata
    local parent = container and spellMetadata(cache, container)
    if parent and parent.children and job.present[container .. "\31" .. spell.namespace] then family = parent end
    if not family.name or family.hidden then family = metadata end
    return family, origin
end

-- A stable per-row namespace distinguishes multiple grants of the same prototype.
-- Do not export the native source UUID, which may identify a save-specific entity.
local function publicKey(key)
    local value = 2166136261
    for index = 1, #key do value = ((value ~ key:byte(index)) * 16777619) & 0xffffffff end
    return ("%08x"):format(value)
end

local function addFamily(job, cache, spell, category, source, class, selection)
    local metadata = spell.metadata
    local family, origin = familyOf(job, cache, spell)
    local key = table.concat({ category, family.id, spell.namespace }, "\31")
    local group = job.result.groups[category]
    local holder = job.families[key]
    if not holder then
        local row = currentRow(family, category, source, class, selection)
        row.key, row.origin = publicKey(key), family.id
        holder = { row = row, seen = {} }
        group[#group + 1] = row
        job.families[key] = holder
    elseif selection == "chosen" or selection == "learned" then
        holder.row.selection = selection
    end
    if metadata.id == family.id or holder.seen[metadata.id] then return end
    holder.seen[metadata.id] = true
    local levelsDiffer = origin and metadata.level > origin.level
    local slot, resource = slotRank(metadata.costs)
    local rank = slot or metadata.powerLevel
    local upcast = spell.id ~= spell.origin and origin and
        (metadata.root == origin.id or not metadata.root) and (levelsDiffer or rank and rank > origin.level)
    if upcast and slot and job.slots and not job.slots[resource][slot] then return end
    local variant = { id = metadata.id, name = metadata.name, icon = metadata.icon,
        level = upcast and (rank or metadata.level) or metadata.level, kind = upcast and "upcast" or "variant",
        actionTypes = metadata.actionTypes, useCosts = metadata.costs }
    local row = holder.row
    row.variants = row.variants or {}
    row.variants[#row.variants + 1] = variant
end

local function indexBook(job, cache, entry)
    local key, id, origin, progression, sourceType, namespace, source = spellIdentity(field(entry, "Id"))
    if not id then return end
    local metadata = spellMetadata(cache, id)
    if not metadata or metadata.hidden then return end
    job.present[key] = true
    job.exact[id .. "\31" .. namespace] = true
    job.raw[#job.raw + 1] = { key = key, id = id, origin = origin, progression = progression,
        sourceType = sourceType, namespace = namespace, metadata = metadata, source = source,
        prepareType = tostring(field(entry, "PrepareType") or field(entry, "field_42") or "") }
end

local function classify(job, cache, spell)
    local class = job.classById[spell.progression]
    local source = SOURCE_NAMES[spell.sourceType] or "unknown"
    local metadata, category, selection = spell.metadata
    local family = familyOf(job, cache, spell)
    local familyKey = family.id .. "\31" .. spell.namespace
    -- Some mods inject AI copies in the book. Suppress a copy only when its
    -- matching player prototype is actually present for the very same grant.
    local playerId = spell.id:match("^(.+)_AI$")
    if playerId and job.exact[playerId .. "\31" .. spell.namespace] then
        local player = spellMetadata(cache, playerId)
        if player and player.name == metadata.name and player.costs == metadata.costs then return end
    end
    local userChoice = source == "class" and contains(job.known, spell.progression, spell.origin)
        or source == "class" and contains(job.known, spell.progression, family.id)
        or source == "feat" and contains(job.feats, spell.source, spell.origin)
    local copied = source == "class" and contains(job.learned, spell.progression, spell.origin)
    if class and source == "class" then
        setFor(job.currentlyInClass, class.row.id)[spell.origin] = true
        if userChoice then setFor(job.picked, spell.progression)[userChoice] = true end
    end
    if spell.prepareType == "RequiresPreparation" and class and source == "class" then
        if job.preparationObserved then
            -- Child choices for a prepared container share its preparation.
            local prepared = job.prepared[spell.key] or job.prepared[familyKey]
            local selected = job.playerPrepared[spell.key] or job.playerPrepared[familyKey]
            category = prepared and "prepared" or "prepare"
            selection = selected and "selected" or (copied and "learned") or category
        else
            note(job, "Current spell preparations could not be read.")
            category, selection = "other", "unknown"
        end
    elseif spell.prepareType == "RequiresPreparation" then
        category, selection = "other", "unknown"
    elseif (userChoice or copied) and metadata.kind == "spell" then
        category, selection = "known", userChoice and "chosen" or "learned"
    else
        category = ACTION_GROUPS[family.actionTypes[1]] or "other"
        selection = userChoice and "chosen" or copied and "learned" or "granted"
    end
    addFamily(job, cache, spell, category, source, class, selection)
end

local function levelChoices(job, row)
    for _, selector in ipairs(field(field(row, "Upgrades"), "Spells") or {}) do
        local classId = guid(field(selector, "Class"))
        local kind = tostring(field(selector, "Type") or "")
        if classId and (job.classById[classId] or kind == "Feat") then
            local selected = setFor(kind == "Feat" and job.feats or job.known, classId)
            local label = field(selector, "SelectorId") or ""
            for _, id in ipairs(field(selector, "Spells") or {}) do
                if text(id) then selected[id] = label end
            end
            for _, change in ipairs(field(selector, "ReplaceSpells") or {}) do
                local from, to = text(field(change, "From")), text(field(change, "To"))
                if from and to then selected[from], selected[to] = nil, label end
            end
        end
    end
end

local function learnedByCopy(job, entity, classId, origin)
    if not classId or not job.classById[classId] then return end
    local component = field(entity, "LearnedSpells")
    local byClass = field(component, "ClassSpells") or field(component, "field_18")
    local spells = field(byClass, classId)
    if field(spells, origin) == true then setFor(job.learned, classId)[origin] = true end
end

local function indexProgression(index, id)
    local definition = try(Ext.StaticData.Get, id, "Progression")
    local tableId = guid(field(definition, "TableUUID"))
    local level = tonumber(field(definition, "Level"))
    if not tableId or not level or level <= 1 then return end
    for _, selector in ipairs(field(definition, "SelectSpells") or {}) do
        local count = tonumber(field(selector, "Arg3"))
        local listId = guid(field(selector, "SpellUUID"))
        local label = field(selector, "SelectorId") or ""
        if count and count > 0 and listId then
            local choices = setFor(setFor(index, tableId), level)
            local key = label .. "\31" .. listId
            choices[key] = { listId = listId, count = count, label = label }
        end
    end
end

local function needsProgressions(job)
    for assetId, picked in pairs(job.picked) do
        local class = job.classById[assetId]
        if class and class.tableId and type(class.row.level) == "number" and next(picked) then return true end
    end
    return false
end

local function progressionsSlice(index, ids, cursor, expires, finishUs)
    local microsec = Ext.Timer.MicrosecTime
    local usec = type(microsec) == "function" and microsec()
    local precise = type(usec) == "number" and usec >= 0 and usec < math.huge
    local last = math.min(#ids, cursor + (precise and PROGRESSION_WORK_ITEMS or WORK_ITEMS) - 1)
    local preciseExpiry = precise and math.min(usec + PROGRESSION_BUDGET_US, finishUs or math.huge)
    for row = cursor, last do
        if Ext.Timer.MonotonicTime() >= expires
            or (preciseExpiry and microsec() >= preciseExpiry) then return row end
        indexProgression(index, ids[row])
    end
    return last + 1
end

local function beginExchange(job, index)
    for assetId, class in pairs(job.classById) do
        local level = class.row.level
        local requested = class.tableId and index[class.tableId]
        if requested and type(level) == "number" then
            local nextLevel = level + 1
            local choices = requested[nextLevel]
            if not choices and requested[level] and class.row.mode == "none" then
                for _, selector in pairs(requested[level]) do
                    if contains(job.picked, assetId, selector.label) then
                        class.row.mode = "unknown"
                        note(job, "A future replacement selection could not be confirmed from class progression.")
                        break
                    end
                end
            end
            for _, selector in pairs(choices or {}) do
                if contains(job.picked, assetId, selector.label) then
                    local lists = {}
                    for _, other in pairs(choices) do
                        if other.label == selector.label then lists[other.listId] = true end
                    end
                    local first = next(lists)
                    if first and next(lists, first) then
                        note(job, "Conflicting active progression entries prevent confirming a replacement list.")
                    else
                        if class.row.mode == "none" then class.row.mode = "exchange" end
                        class.row.exchangeAtClassLevel = nextLevel
                        class.row.exchangeLimit = math.max(class.row.exchangeLimit or 0, selector.count)
                        job.exchange[#job.exchange + 1] = { class = class, listId = selector.listId }
                    end
                end
            end
        end
    end
    for _, queue in ipairs(job.exchange) do queue.index = 0 end
end

local function exchangeStep(job, cache, scope)
    local queue = job.exchange[job.index]
    if not queue then return true end
    -- The iterator and its static proxy belong to this tick only. The numeric
    -- cursor in the job can resume on a freshly acquired proxy next tick.
    if scope.exchangeQueue ~= queue then
        local list = try(Ext.StaticData.Get, queue.listId, "SpellList")
        local merged = guid(field(list, "MergedInto"))
        if merged and merged ~= queue.listId then
            queue.listId, queue.merges = merged, (queue.merges or 0) + 1
            if queue.merges <= 8 then return false end
            list = nil
        end
        local spells = field(list, "Spells")
        if not spells then
            note(job, "An active spell replacement list could not be read.")
            job.index = job.index + 1
            return false
        end
        scope.exchangeQueue = queue
        scope.exchangeNext, scope.exchangeState = pairs(spells)
    end
    local key, spellId = scope.exchangeNext(scope.exchangeState, queue.index > 0 and queue.index or nil)
    if key == nil or queue.index >= BOOK_LIMIT then
        if key ~= nil then note(job, "A replacement list reached the scan limit.") end
        job.index = job.index + 1
        return false
    end
    queue.index = key
    local id = text(spellId)
    if id and not contains(job.currentlyInClass, queue.class.row.id, id) then
        local metadata = spellMetadata(cache, id)
        if metadata and not metadata.hidden then
            local namespace = queue.class.row.id
            addFamily(job, cache, { id = id, origin = id, metadata = metadata, namespace = namespace }, "exchange",
                "class", queue.class, "exchange")
        end
    end
    return false
end

local function readInterrupt(job, cache, handle)
    local data = field(handle, "InterruptData")
    local id = text(field(data, "Interrupt"))
    if not id or job.interruptSeen[id] then return end
    job.interruptSeen[id] = true
    local stats, attributes = getStat(id)
    local name = translation(statAttribute(stats, attributes, "DisplayName"))
    if not name then return end
    local costs = statAttribute(stats, attributes, "Cost")
    local slot, resource = slotRank(costs)
    local spellId = text(field(data, "Spell"))
    local spell = spellId and spellMetadata(cache, spellId)
    local root = spell and spell.root and spellMetadata(cache, spell.root) or spell
    local baseId = id
    if root and root ~= spell then
        local withoutRank = id:gsub("_%d+$", "")
        local rootStats, rootAttributes = getStat(withoutRank)
        if translation(statAttribute(rootStats, rootAttributes, "DisplayName")) == name then baseId = withoutRank end
    end
    if id ~= baseId and slot and job.slots and not job.slots[resource][slot] then return end
    local metadata = { id = id, name = name, icon = text(statAttribute(stats, attributes, "Icon")), costs = costs,
        level = root and root.level or 0, kind = root and root.kind or "ability", actionTypes = actionTypes(costs) }
    if #metadata.actionTypes == 0 then metadata.actionTypes = { "other" } end
    local key = "interrupt\31" .. baseId
    local holder = job.families[key]
    if not holder then
        local row = currentRow(metadata, "reactions", "interrupt", nil, "granted")
        row.key, row.origin = publicKey(key), baseId
        holder = { row = row }
        job.result.groups.reactions[#job.result.groups.reactions + 1] = row
        job.families[key] = holder
    end
    local row = holder.row
    if id == baseId then
        row.id, row.actionTypes, row.useCosts = id, metadata.actionTypes, costs
    elseif root and spell then
        if slot and slot > root.level then
            row.variants = row.variants or {}
            row.variants[#row.variants + 1] = { id = id, name = name, icon = metadata.icon, level = slot,
                kind = "upcast", actionTypes = metadata.actionTypes, useCosts = costs }
        end
    end
end

local function memberRows(job, entity, phase)
    if phase == 1 then
        return field(field(entity, "LevelUp"), "LevelUps")
    elseif phase == 2 then
        local rows = field(field(entity, "SpellBookPrepares"), "PreparedSpells")
        job.preparationObserved = rows ~= nil
        return rows
    elseif phase == 3 then
        return field(field(entity, "PlayerPrepareSpell"), "Spells")
    elseif phase == 4 then
        return field(field(entity, "SpellBook"), "Spells")
    elseif phase == 5 then
        return job.raw
    end
    return field(field(entity, "InterruptContainer"), "Interrupts")
end

local function memberStep(job, cache, index, scope)
    local phase, cursor = job.phase, job.index
    if phase == 7 then
        beginExchange(job, index)
        job.phase, job.index = 8, 1
        return false
    elseif phase == 8 then
        return exchangeStep(job, cache, scope)
    end
    -- The scan only reads these proxies. Reacquire them when the next tick resumes the work.
    if scope.phase ~= phase then
        local rows = memberRows(job, scope.entity, phase)
        scope.phase, scope.rows, scope.count = phase, rows, arraySize(rows)
        if phase == 4 then
            local count = scope.count
            job.result.rawCount = job.result.rawCount or count
            if count ~= job.result.rawCount then return true, "The spellbook changed during sampling." end
            if not count then job.result.coverage = "unavailable" end
        end
    end
    local count = scope.count
    if not count or cursor > count or cursor > BOOK_LIMIT then
        if count and cursor <= count then note(job, "A character list reached the scan limit.") end
        job.phase, job.index = phase + 1, 1
        return false
    end
    local row = field(scope.rows, cursor)
    job.index = cursor + 1
    if not row then return false end
    if phase == 1 then
        levelChoices(job, row)
    elseif phase == 2 or phase == 3 then
        local key = spellIdentity(row)
        if key then (phase == 2 and job.prepared or job.playerPrepared)[key] = true end
    elseif phase == 4 then
        indexBook(job, cache, row)
    elseif phase == 5 then
        learnedByCopy(job, scope.entity, row.progression, row.origin)
        classify(job, cache, row)
    elseif phase == 6 then
        readInterrupt(job, cache, row)
    end
    return false
end

local function rowOrder(a, b)
    if a.level ~= b.level then return a.level < b.level end
    if a.name ~= b.name then return a.name < b.name end
    return a.id < b.id
end

local function buildMember(job, sequence, epoch)
    for _, rows in pairs(job.result.groups) do
        table.sort(rows, rowOrder)
        for _, row in ipairs(rows) do
            if row.variants then table.sort(row.variants, rowOrder) end
        end
    end
    return { id = job.id, repertoire = job.result, sampleSequence = sequence, sampleEpoch = epoch }
end

local function encode(meta, party, memberJson)
    local rows = {}
    for index, member in ipairs(party) do rows[index] = member.encoded or memberJson(member) end
    local header = Ext.Json.Stringify(meta, { Beautify = false })
    return header:sub(1, -2) .. ',"party":[' .. table.concat(rows, ",") .. "]}"
end

local function writeFrame(frame, members, now, publish, encodeFrame)
    local rows, bytes = {}, 1024
    for _, member in ipairs(frame.party) do
        local data = members[member.id]
        if data and bytes + data.bytes + 1 <= BYTE_LIMIT then
            rows[#rows + 1] = data
            bytes = bytes + data.bytes + 1
        end
    end
    local focusSource = frame.focusSource
    if not focusSource then
        local host = try(function() return Osi.GetHostCharacter() end)
        local user = host and try(function() return Osi.GetReservedUserID(host) end)
        local current = user and guid(try(function() return Osi.GetCurrentCharacter(user) end))
        if current and current == frame.focusId then focusSource = "current-character" end
    end
    local meta = { schemaVersion = 1, sessionId = frame.sessionId, sequence = frame.sequence,
        focusId = frame.focusId, focusSource = focusSource }
    local written
    if publish then
        written = publish(now, meta, rows, encodeFrame)
    else
        written = Ext.IO.SaveFile(SNAPSHOT_PATH, encodeFrame(meta, rows))
    end
    if not written then return nil, "Repertoire snapshot could not be written." end
    return #rows
end

local function chooseMember(frame, now, focus, members)
    if frame.focusId ~= focus then
        for _, member in ipairs(frame.party) do
            if member.id == frame.focusId then return member.id end
        end
    end
    local oldest
    for _, member in ipairs(frame.party) do
        local data = members[member.id]
        if not data then return member.id end
        if now - data.when >= PARTY_REFRESH_MS and (not oldest or data.when < oldest.when) then oldest = data end
    end
    return oldest and oldest.id
end

local function newCollector(newWriter, stagePublication, encodeStableMember, memberJson)
    local publish = newWriter and newWriter(SNAPSHOT_PATH, BYTE_LIMIT, true)
    local session, focus, job, ids, cursor, nextAttempt, cache, progressions, members

    local function encodeRow(content)
        if encodeStableMember then return encodeStableMember(content, members[content.id]) end
        local encoded = Ext.Json.Stringify(content, { Beautify = false })
        return { encoded = encoded, bytes = #encoded, content = publish and content or nil }
    end

    local function prepareMember(now, sequence, epoch)
        local content = buildMember(job, sequence, epoch)
        local entry = encodeRow(content)
        if entry.bytes >= BYTE_LIMIT / 4 then
            job.result.groups = {}
            note(job, "The repertoire exceeded the local snapshot size limit.")
            entry = encodeRow(buildMember(job, sequence, epoch))
        end
        entry.id, entry.when, entry.sampleSequence = job.id, now, sequence
        return entry
    end

    local function encodeFrame(meta, party)
        return encode(meta, party, memberJson)
    end

    local function publishMember(now, frame, entry)
        members[job.id] = entry
        job, nextAttempt = nil, now + 250
        if stagePublication then
            for _, member in ipairs(frame.party) do
                local prior = members[member.id]
                if not prior or prior.sampleSequence < (frame.refreshSequence or 1) then
                    nextAttempt = now
                    break
                end
            end
        end
        local count, message = writeFrame(frame, members, now, publish, encodeFrame)
        return count, message, true
    end

    local function step(now, frame, deadline, scanOnly, finishUs)
        if session ~= frame.sessionId then
            session, focus, job = frame.sessionId, nil, nil
            ids, cursor, nextAttempt, cache, progressions, members = nil, 1, 0, {}, {}, {}
        end
        if now < nextAttempt or #frame.party == 0 then return end
        local expires = math.min(deadline or math.huge, now + BUDGET_MS)
        local present = {}
        for _, member in ipairs(frame.party) do present[member.id] = true end
        for id in pairs(members) do if not present[id] then members[id] = nil end end
        if job and not present[job.id] then job = nil end
        if not job then
            if scanOnly then return end
            local selected = chooseMember(frame, now, focus, members)
            focus = frame.focusId
            if not selected then nextAttempt = now + 125; return end
            job = newJob(selected, try(Ext.Entity.Get, selected))
            if #job.result.classes > 0 then
                if not ids then return nil, nil, true end
                if #ids == 0 then note(job, "Active class progressions could not be read.") end
            end
        end
        if not ids and #job.result.classes > 0 then
            if scanOnly then return end
            -- Fetch the definitions separately from member scanning. An empty
            -- table still produces the same warning, before any other notes.
            ids = try(Ext.StaticData.GetAll, "Progression") or {}
            if #ids == 0 then note(job, "Active class progressions could not be read.") end
            return nil, nil, true
        end
        if scanOnly and job.complete then return end
        if job.encoded then return publishMember(now, frame, job.encoded) end
        if job.complete then
            job.encoded = prepareMember(job.complete.when, job.complete.sequence, job.complete.epoch)
            return nil, nil, true
        end
        -- Only an actual class pick can match an exchange selector. Preserve
        -- the shared index for later jobs, even when a member disappears.
        local indexPending = ids and cursor <= #ids
        if job.phase == 7 and job.needsProgressions then
            if indexPending then
                cursor = progressionsSlice(progressions, ids, cursor, expires, finishUs)
                return nil, nil, true, true
            end
            if scanOnly then return end
            -- Refresh the actor once after the initial index. Spells, preparations
            -- and class choices read before the pause may have changed meanwhile.
            job = newJob(job.id, try(Ext.Entity.Get, job.id))
            return nil, nil, true
        end
        local scope = { entity = try(Ext.Entity.Get, job.id) }
        local done, reason
        local prior = members[job.id]
        local first = finishUs and stagePublication and (not prior or prior.sampleSequence < (frame.refreshSequence or 1))
        local micros = Ext.Timer.MicrosecTime
        if first then finishUs = math.min(finishUs, micros() + FIRST_SCAN_US) end
        for _ = 1, (first and FIRST_SCAN_ITEMS or WORK_ITEMS) do
            if first then
                if micros() >= finishUs then break end
            elseif Ext.Timer.MonotonicTime() >= expires then
                break
            end
            done, reason = memberStep(job, cache, progressions, scope)
            if done then break end
            if indexPending and job.phase == 7 then
                job.needsProgressions = needsProgressions(job)
                if job.needsProgressions then break end
            end
        end
        if not done then return nil, nil, true, true end
        if reason then
            job, nextAttempt = nil, now + 400
            return nil, not stagePublication and reason or nil, true, true
        end
        local epoch = Ext.Timer.ClockEpoch()
        if stagePublication then
            job.complete = { when = now, sequence = frame.sequence, epoch = epoch }
            return nil, nil, true, true
        end
        return publishMember(now, frame, prepareMember(now, frame.sequence, epoch))
    end

    local function restartScan()
        job, focus, nextAttempt = nil, nil, 0
    end
    return step, restartScan
end

local function startTemporary(expectedAvatar, expectedSession)
    local function frameForSession()
        local raw = Ext.IO.LoadFile(FRAME_PATH)
        local frame = raw and Ext.Json.Parse(raw)
        if type(frame) ~= "table" or frame.schemaVersion ~= 1
            or type(frame.sequence) ~= "number" or type(frame.party) ~= "table"
            or frame.sessionId ~= expectedSession or frame.repertoireProtocol == 1 then return nil end
        for _, member in ipairs(frame.party) do
            if member.id == expectedAvatar then return frame end
        end
    end
    local function running() return tostring(Ext.Utils.GetGameState()) == "Running" end
    if not Ext.IsServer() or not running() or not guid(expectedAvatar) or not guid(expectedSession)
        or Osi.IsPartyMember(expectedAvatar, 0) ~= 1 then
        return { active = false, reason = "A matching running party is required." }
    end
    if _G[TEMP_OWNER] then return { active = false, reason = "A repertoire owner is already attached." } end
    local frame = try(frameForSession)
    if not frame then return { active = false, reason = "The expected position feed is unavailable." } end
    local owner = { session = expectedSession }
    local advance = newCollector()
    local lastAdvance, nextRead, retryAt = Ext.Timer.MonotonicTime(), 0, 0
    function owner.stop()
        if owner.tick then Ext.Events.Tick:Unsubscribe(owner.tick) end
        if owner.loading then Ext.Events.SessionLoading:Unsubscribe(owner.loading) end
        _G[TEMP_OWNER] = nil
    end
    local ok, failure = pcall(function()
        owner.loading = Ext.Events.SessionLoading:Subscribe(owner.stop)
        owner.tick = Ext.Events.Tick:Subscribe(function()
            local now = Ext.Timer.MonotonicTime()
            if not running() or now < retryAt then return end
            if now >= nextRead then
                nextRead = now + 250
                local latest = try(frameForSession)
                if latest and latest.sequence > frame.sequence then frame, lastAdvance = latest, now end
                if latest and now - lastAdvance >= 5000 then owner.stop(); return end
            end
            if now - lastAdvance >= 3000 then owner.stop(); return end
            local success, count, reason = pcall(advance, now, frame)
            owner.lastError = success and reason or (not success and tostring(count) or nil)
            if success and count then owner.memberCount, owner.sequence = count, frame.sequence end
            if not success then retryAt = now + 5000 end
        end)
    end)
    if not ok then owner.stop(); error(failure) end
    _G[TEMP_OWNER] = owner
    return { active = true, sessionId = expectedSession }
end

return { newCollector = newCollector, startTemporary = startTemporary }
