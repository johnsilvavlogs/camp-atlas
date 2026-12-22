const records = value => Array.isArray(value) ? value.filter(Boolean) : [];
const text = value => typeof value === "string" ? value.trim() : "";
const rank = value => Number.isInteger(value) && value >= 0 ? value : null;
const byName = new Intl.Collator(undefined, { sensitivity: "base", numeric: true }).compare;
const views = new WeakMap();
const actionKeys = ["action", "bonus", "reaction", "free", "other"];
const actionLabels = {
  action: "Action",
  bonus: "Bonus action",
  reaction: "Reaction",
  free: "No action cost",
  mixed: "Mixed costs",
  other: "Other or unknown cost"
};
const sourceLabels = {
  equipment: "Equipment",
  natural: "Common ability",
  race: "Ancestry",
  background: "Background",
  feat: "Feat",
  weapon: "Weapon",
  boost: "Character bonus",
  status: "Condition",
  summon: "Summon",
  progression: "Granted by progression",
  character: "Character grant",
  unknown: "Source unknown"
};
const selectionLabels = {
  chosen: "Selected",
  selected: "Selected",
  learned: "Learned",
  "always-prepared": "Always prepared"
};
const titles = {
  spells: "Spells", abilities: "Actions & abilities", choices: "Choices", observed: "Observed spellbook"
};
const useRequirements = "Resources, equipment, conditions, and other game requirements may limit use.";
const resources = {
  ActionPoint: "Action", BonusActionPoint: "Bonus action", ReactionActionPoint: "Reaction",
  BardicInspiration: "Bardic Inspiration", ChannelDivinity: "Channel Divinity", ChannelOath: "Channel Oath",
  KiPoint: "Ki", LayOnHandsCharge: "Lay on Hands", Rage: "Rage", SorceryPoint: "Sorcery points",
  SuperiorityDie: "Superiority dice", WildShape: "Wild Shape"
};
const turnResources = {ActionPoint: "action", BonusActionPoint: "bonus", ReactionActionPoint: "reaction"};
let nextId = 0;

function element(tag, className, label) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (label) node.textContent = label;
  return node;
}

function button(className, label, onClick) {
  const node = element("button", className, label);
  node.type = "button";
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

function isVisibleName(row) {
  // Legacy snapshots can contain unresolved localization IDs.
  return text(row.name) && !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(row.name);
}

function legacyRecords(spells) {
  const rows = records(spells).filter(isVisibleName);
  const signature = (row, id) => JSON.stringify([id, row.name, row.icon || "", row.level]);
  const bySignature = new Map(rows.map(row => [signature(row, row.id), { ...row, variants: [] }]));
  for (const row of rows) {
    const id = text(row.id);
    const base = id.replace(/_[2-9]$/, "");
    if (base === id) continue;
    const root = bySignature.get(signature(row, base));
    if (!root) continue;
    // A matching engine prototype and display definition establish a family in older saves.
    // The numeric suffix alone does not establish what the variant costs to cast.
    root.variants.push({ ...row, kind: "variant" });
    bySignature.delete(signature(row, id));
  }
  return [...bySignature.values()];
}

function groupRows(rows) {
  const distinct = new Map(records(rows).filter(isVisibleName).map(row => [sameRowKey(row), row]));
  return [...distinct.values()].sort((a, b) =>
    (rank(a.level) ?? Infinity) - (rank(b.level) ?? Infinity) || byName(a.name, b.name) || byName(text(a.id), text(b.id))
  );
}

function actionTypes(row) {
  return [...new Set(records(row.actionTypes).filter(type => actionKeys.includes(type)))];
}

function baseActionTypes(row) {
  if (typeof row.useCosts !== "string") return actionTypes(row);
  if (!row.useCosts.trim()) return ["free"];
  const types = row.useCosts.split(";").flatMap(cost => {
    const [resource, amount] = cost.trim().split(":");
    return turnResources[resource] && Number(amount) !== 0 ? [turnResources[resource]] : [];
  });
  return types.length ? [...new Set(types)] : ["other"];
}

function actionCategory(row) {
  const primary = actionTypes(row);
  const known = new Set([...primary, ...records(row.variants).flatMap(actionTypes)]);
  if (known.size > 1) return "mixed";
  return primary[0] || "other";
}

function individualAction(types) {
  return (types.length ? types : ["other"]).map(type => actionLabels[type]).join(" + ");
}

function levelLabel(row, isSpell) {
  const level = rank(row.level);
  if (!isSpell || level === null) return "";
  if (row.kind === "upcast") return "Level " + level + " slot";
  return level > 0 ? "Level " + level : "Cantrip";
}

function originLabel(row) {
  return text(row.sourceClass) || sourceLabels[row.source] || (row.source === "class" ? "Class" : "");
}

function normalizeQuery(value) {
  return value.normalize("NFKD").replace(/\p{Diacritic}/gu, "").toLocaleLowerCase();
}

const searchText=new WeakMap();
const actionFilters=new WeakMap();

function searchMatches(row, terms) {
  if (!terms.length) return true;
  if (!searchText.has(row)) searchText.set(row, normalizeQuery([row.name, originLabel(row), ...records(row.variants).map(item => item.name)].join(" ")));
  const haystack = searchText.get(row);
  return terms.every(term => haystack.includes(term));
}

function costMatches(row, filter) {
  if (filter === "all") return true;
  if (!actionFilters.has(row)) {
    const types=new Set();
    for (const entry of [row, ...records(row.variants)]) {
      const actions=baseActionTypes(entry);
      if (!actions.length)types.add("other");
      for(const action of actions)types.add(action);
    }
    actionFilters.set(row,types);
  }
  return actionFilters.get(row).has(filter);
}

function resourceCosts(row) {
  return text(row.useCosts).split(";").map(cost => {
    const [type, amount, , slotRank] = cost.trim().split(":");
    if (!/^\d+$/.test(amount || "") || Number(amount) <= 0) return "";
    if (type === "SpellSlotsGroup" && /^[1-9]$/.test(slotRank || "")) {
      return amount + " × Level " + slotRank + " spell slot";
    }
    if (resources[type]) return amount + " × " + resources[type];
    return "";
  }).filter(Boolean);
}

function sameRowKey(row) {
  return row.key || JSON.stringify([row.id || row.name, row.origin, row.source, row.sourceClass, row.classId, row.level,
    row.sourceId, row.selection]);
}

function arcaneShot(row) {
  return row.kind === "ability" && row.sourceClass === "Arcane Archer" &&
    /^[a-z][a-z0-9]*_ArcaneShot_/i.test(text(row.origin) || text(row.id));
}

function replacementNote(row, owner, kind) {
  const level = rank(row.exchangeAtClassLevel ?? owner?.exchangeAtClassLevel);
  const limit = rank(row.exchangeLimit ?? owner?.exchangeLimit);
  const className = text(owner?.name) || text(row.sourceClass) || "Class";
  const when = level > 0 ? className + " level " + level : "Qualifying class level-up";
  const singular = {spell: "known spell", technique: "selected technique", ability: "selected ability"}[kind];
  const plural = {spell: "known spells", technique: "selected techniques", ability: "selected abilities"}[kind];
  const replacement = limit > 0 ? "Replace up to " + limit + " " + (limit === 1 ? singular : plural) : "Replace " + plural;
  return when + " · " + replacement;
}

function choicesByClass(groups, classes) {
  const classById = new Map(records(classes).map(entry => [entry.id, entry]));
  const sections = new Map();
  for (const mode of ["exchange", "prepare"]) {
    for (const row of groupRows(groups[mode])) {
      const owner = row.classId ? classById.get(row.classId) : null;
      const source = text(row.sourceClass) || text(owner?.name);
      const kind = row.kind === "spell" || mode === "prepare" ? "spell" : arcaneShot(row) ? "technique" : "ability";
      const id = JSON.stringify([mode, row.classId || "", source, kind, row.exchangeAtClassLevel, row.exchangeLimit]);
      if (!sections.has(id)) {
        let label;
        let caption;
        if (mode === "exchange") {
          label = kind === "technique" ? "Arcane Shot techniques" :
            [source, kind === "spell" ? "spell replacements" : "ability replacements"].filter(Boolean).join(" ");
          if (!source && kind !== "technique") label = label[0].toUpperCase() + label.slice(1);
          caption = replacementNote(row, owner, kind);
        } else {
          label = source ? source + " preparation" : "Prepare spells";
          const limit = rank(owner?.prepareLimit);
          caption = limit > 0 ? "Outside combat · Up to " + limit + " prepared spells" : "Change prepared spells outside combat";
        }
        sections.set(id, {id, label, caption, rows: [], open: false});
      }
      sections.get(id).rows.push(row);
    }
  }
  return [...sections.values()];
}

function model(member) {
  const detail = member.repertoire;
  const groups = detail?.groups;
  const richerData = groups && detail.coverage !== "unavailable";
  if (!richerData) {
    const observed = legacyRecords(member.spells);
    const sections = observed.length ? [{
      id: "observed", label: "Recorded entries", rows: groupRows(observed), open: true
    }] : [];
    return { views: { observed: sections }, notes: [], partial: member.spellsTruncated === true, usesObservedSpells: true };
  }
  const grants = ["actions", "bonus", "reactions", "other"].flatMap(key => records(groups[key]));
  const distinctGrants = [...new Map(grants.map(row => [sameRowKey(row), row])).values()];
  const spells = [
    {id: "known", label: "Known & selected", rows: groupRows(groups.known), open: true},
    {id: "prepared", label: "Prepared", rows: groupRows(groups.prepared), open: true},
    {id: "granted", label: "Granted spells", rows: groupRows(distinctGrants.filter(row =>
      row.kind === "spell" && row.selection !== "unknown"))},
    {id: "unclassified", label: "Preparation unconfirmed", rows: groupRows(distinctGrants.filter(row =>
      row.kind === "spell" && row.selection === "unknown")),
      note: "The game reported these spells without enough information to confirm their preparation."}
  ];
  const nonSpells = groupRows(distinctGrants.filter(row => row.kind !== "spell"));
  const chosen = nonSpells.filter(row => row.selection === "chosen" || row.selection === "selected");
  const remainder = nonSpells.filter(row => row.selection !== "chosen" && row.selection !== "selected");
  const abilities = [
    {id: "techniques", label: "Selected techniques", rows: chosen.filter(arcaneShot), open: true},
    {id: "selected", label: "Selected abilities", rows: chosen.filter(row => !arcaneShot(row)), open: true},
    ...["action", "bonus", "reaction", "free", "mixed", "other"].map((key, index) => ({
      id: key, label: actionLabels[key], rows: remainder.filter(row => actionCategory(row) === key),
      open: index < 2
    }))
  ];
  const usesObservedSpells = !spells.some(section => section.rows.length) && !nonSpells.length;
  const observed = usesObservedSpells ? legacyRecords(member.spells) : [];
  return {
    views: {
      spells, abilities,
      choices: choicesByClass(groups, detail.classes),
      ...(observed.length ? {observed: [{id: "observed", label: "Recorded entries", rows: groupRows(observed), open: true}]} : {})
    },
    notes: records(detail.notes).map(text).filter(Boolean),
    partial: detail.coverage !== "complete" || member.spellsTruncated === true,
    usesObservedSpells
  };
}

function total(sections) {
  return sections.reduce((sum, section) => sum + section.rows.length, 0);
}

function image(url, className) {
  if (!url) return null;
  const icon = element("img", className);
  icon.alt = "";
  icon.loading = "lazy";
  icon.decoding = "async";
  icon.src = url;
  return icon;
}

function sampleLabel(stamp) {
  const date = new Date(stamp || "");
  if (!Number.isFinite(date.getTime())) return "Last observed";
  return "Last observed · " + date.toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"
  });
}

class RepertoireView {
  constructor(container) {
    this.container = container;
    this.id = "repertoire-" + (++nextId);
    const panel = element("section", "repertoire");
    const heading = element("h2", "", "Spellbook & actions");
    heading.id = this.id;
    panel.setAttribute("aria-labelledby", this.id);
    this.source = element("span", "repertoire-source");
    const head = element("header", "repertoire-header");
    head.append(heading, this.source);
    this.tabs = element("div", "repertoire-tabs");
    this.tabs.setAttribute("role", "group");
    this.tabs.setAttribute("aria-label", "Spellbook views");
    this.buttons = new Map(Object.entries(titles).map(([key, label]) => {
      const tab = button("repertoire-tab", "", () => this.select(key));
      tab.setAttribute("aria-controls", this.id + "-results");
      tab.append(element("span", "", key === "abilities" ? "Abilities" : label));
      this.tabs.append(tab);
      return [key, tab];
    }));
    this.intro = element("p", "repertoire-intro");
    this.search = element("input", "repertoire-search");
    this.search.type = "search";
    this.search.addEventListener("input", () => this.filter());
    this.cost = element("select", "repertoire-cost");
    this.cost.setAttribute("aria-label", "Filter by action cost");
    for (const [value, label] of [["all", "Any action cost"], ...actionKeys.map(key => [key, actionLabels[key]])]) {
      const option = element("option", "", label);
      option.value = value;
      this.cost.append(option);
    }
    this.cost.addEventListener("change", () => this.filter());
    this.clear = button("repertoire-clear", "Clear filters", () => {
      this.search.value = "";
      this.cost.value = "all";
      this.filter();
      this.search.focus();
    });
    this.tools = element("div", "repertoire-tools");
    this.tools.append(this.search, this.cost);
    this.filterStatus = element("div", "repertoire-filter-status");
    this.count = element("span", "repertoire-count");
    this.count.setAttribute("role", "status");
    this.filterStatus.append(this.count, this.clear);
    this.results = element("div", "repertoire-results bg3-scrollport");
    this.resultGroups = element("div", "repertoire-groups");
    this.results.id = this.id + "-results";
    this.results.setAttribute("role", "region");
    this.results.tabIndex = 0;
    this.results.addEventListener("scroll", () => this.rememberPosition(), {passive: true});
    this.resultsResize = new ResizeObserver(() => {
      if (this.results.clientHeight) this.restorePosition();
    });
    this.notes = element("details", "repertoire-coverage");
    this.notes.append(element("summary", "", "Data coverage"));
    this.noteList = element("ul", "");
    this.notes.append(this.noteList);
    this.results.append(this.resultGroups, this.notes);
    panel.append(head, this.tabs, this.intro, this.tools, this.filterStatus, this.results);
    container.replaceChildren(panel);
  }

  update(member, options) {
    this.options = options;
    const key = options.key ?? member.id ?? "";
    if (key !== this.key) {
      this.key = key;
      this.active = null;
      this.preferred = null;
      this.positions = new Map();
      this.renderedView = null;
      this.expanded = new Map();
      this.variantOpen = new Set();
      this.filteredDisclosure = new Map();
      this.search.value = "";
      this.cost.value = "all";
      this.notes.open = false;
      this.inputs = null;
    }
    const stamp=options.source==="sampled" ? options.stamp || "" : null;
    if(stamp!==this.sampleStamp){
      this.sampleStamp=stamp;
      this.source.textContent=stamp===null ? "" : sampleLabel(stamp);
      this.source.hidden=stamp===null;
    }
    const pending=options.pending===true, pendingChanged=pending!==this.pending;
    this.pending=pending;
    const saved=options.source==="save", sourceChanged=saved!==this.saved;
    this.saved=saved;
    // The flat spell list supplies only the observed fallback. Native selections and actions have their own data.
    const changed=!this.inputs || member.repertoire!==this.inputs[0] || member.spellsTruncated!==this.inputs[2] ||
      (this.data.usesObservedSpells && member.spells!==this.inputs[1]);
    if(!changed && options.artVersion===this.artVersion){
      if(pendingChanged || sourceChanged)this.renderResults();
      return;
    }
    this.artVersion=options.artVersion;
    if(changed){
      this.data=model(member);
      this.inputs=[member.repertoire,this.data.usesObservedSpells ? member.spells : null,member.spellsTruncated];
      const available=Object.keys(this.data.views);
      this.active=this.data.views[this.preferred] ? this.preferred :
        (this.active!=="observed" && available.includes(this.active) ? this.active :
          available.find(view=>total(this.data.views[view])) || available[0]);
    }
    this.render();
  }

  select(active) {
    if (this.active === active) return;
    this.preferred = active;
    this.active = active;
    this.render();
  }

  filter() {
    this.positions.clear();
    this.filteredDisclosure.clear();
    this.renderResults(true);
  }

  render() {
    const mode = this.active;
    const legacy = mode === "observed";
    for (const [name, tab] of this.buttons) {
      const sections = this.data.views[name];
      tab.hidden = !sections;
      if (!sections) continue;
      tab.setAttribute("aria-label", titles[name] + ", " + total(sections) + " entries");
      tab.setAttribute("aria-pressed", String(name === mode));
    }
    this.tabs.hidden = legacy && Object.keys(this.data.views).length === 1;
    const hasRows = total(this.data.views[mode]) > 0;
    this.tools.hidden = !hasRows;
    const searchLabel = {
      spells: "Search spells", abilities: "Search abilities", choices: "Search choices", observed: "Search recorded entries"
    }[mode];
    this.search.placeholder = searchLabel;
    this.search.setAttribute("aria-label", searchLabel);
    this.cost.hidden = legacy;
    this.results.setAttribute("aria-label", titles[mode] + " results");
    this.intro.textContent = {
      choices: hasRows ? "Make changes in Baldur’s Gate 3." : "",
      observed: hasRows ? "The game reported these entries. Spell selections, action costs, and change options could not be confirmed." : ""
    }[mode] || "";
    this.intro.hidden = !this.intro.textContent;
    const notes = [...this.data.notes];
    if (this.data.partial && !notes.length) notes.push("Some entries or selection details may be missing.");
    if (mode === "spells" || mode === "abilities") notes.push(useRequirements);
    this.notes.hidden = !notes.length;
    this.noteList.replaceChildren(...notes.map(note => element("li", "", note)));
    this.renderResults();
  }

  rememberPosition() {
    if (this.renderedView && !this.waitingForLayout && this.results.clientHeight) {
      this.positions.set(this.renderedView, this.results.scrollTop);
    }
  }

  restorePosition() {
    // A live update can rebuild the spellbook while a different sheet section is visible.
    this.waitingForLayout = !this.results.clientHeight;
    if (this.waitingForLayout) {
      this.resultsResize.observe(this.results);
      return;
    }
    this.resultsResize.unobserve(this.results);
    this.results.scrollTop = this.positions.get(this.renderedView) ?? 0;
  }

  renderResults(resetPosition = false) {
    if (!resetPosition) this.rememberPosition();
    const activeElement = document.activeElement;
    const focusedKey = this.results.contains(activeElement) && activeElement.dataset.repertoireKey;
    const terms = normalizeQuery(this.search.value.trim()).split(/\s+/).filter(Boolean);
    const cost = this.active === "observed" ? "all" : this.cost.value;
    const sections = this.data.views[this.active];
    const available = total(sections);
    const filtering = available > 0 && (terms.length > 0 || cost !== "all");
    this.filterStatus.hidden = !filtering;
    let shown = 0;
    const nodes = [];
    for (const section of sections) {
      const rows = filtering ? section.rows.filter(row => searchMatches(row, terms) && costMatches(row, cost)) : section.rows;
      if (!rows.length) continue;
      shown += rows.length;
      nodes.push(this.section(section, rows, {filtering, terms, cost}));
    }
    const resultText = filtering ? shown + " of " + available + " entries" : "";
    if (this.count.textContent !== resultText) this.count.textContent = resultText;
    const empty = filtering ? "No entries match your filters." : this.pending ? "Reading spellbook…" : {
      spells: "No confirmed spells were reported for this character.",
      abilities: "No confirmed actions or abilities were reported.",
      choices: "No change options are confirmed for this character.",
      observed: this.saved ? "Load your campaign in Baldur’s Gate 3 to see spells and actions." :
        "No spellbook entries are available for this character."
    }[this.active];
    this.resultGroups.replaceChildren(...(nodes.length ? nodes : [element("p", "repertoire-empty", empty)]));
    this.renderedView = this.active;
    this.restorePosition();
    if (focusedKey) this.restoreFocus(focusedKey);
    this.options.refreshTooltips?.(this.container);
  }

  restoreFocus(key) {
    const restored = [...this.results.querySelectorAll("[data-repertoire-key]")]
      .find(node => node.dataset.repertoireKey === key);
    (restored || (this.tools.hidden ? this.results : this.search)).focus({preventScroll: true});
  }

  section(section, rows, filters) {
    const key = this.active + "/" + section.id;
    const disclosure = filters.filtering ? this.filteredDisclosure : this.expanded;
    const panel = element("details", "repertoire-group");
    let open = disclosure.get(key) ?? Boolean(filters.filtering || section.open);
    panel.open = open;
    const summary = element("summary", "repertoire-group-heading");
    summary.dataset.repertoireKey = key;
    const description = element("span", "repertoire-group-description");
    description.append(element("span", "repertoire-group-title", section.label));
    if (section.caption) description.append(element("span", "repertoire-group-caption", section.caption));
    summary.append(description, element("span", "repertoire-group-count", String(rows.length)));
    panel.append(summary);
    if (section.note) panel.append(element("p", "repertoire-section-note", section.note));
    const list = element("ul", "repertoire-grid");
    panel.append(list);
    const fill = () => {
      if (list.firstChild) return;
      const content = document.createDocumentFragment();
      for (const row of rows) content.append(this.entry(row, key, filters));
      list.append(content);
    };
    panel.addEventListener("toggle", () => {
      if (!panel.isConnected || open === panel.open) return;
      open = panel.open;
      disclosure.set(key, open);
      if (open) fill();
    });
    if (open) fill();
    return panel;
  }

  entry(row, groupKey, {filtering, terms, cost}) {
    const node = element("li", "repertoire-entry");
    const key = groupKey + "/" + sameRowKey(row);
    const header = element("div", "repertoire-entry-heading");
    header.append(this.inspectButton(row, key, groupKey));
    node.append(header);
    const variants = records(row.variants).filter(isVisibleName);
    if (variants.length) {
      const list = element("ul", "repertoire-variants");
      const variantId = this.id + "-variants-" + (++nextId);
      list.id = variantId;
      const toggle = button("repertoire-variant-toggle", variants.length === 1 ? "1 variant" : variants.length + " variants");
      toggle.dataset.repertoireKey = key + "/toggle";
      toggle.setAttribute("aria-controls", variantId);
      toggle.setAttribute("aria-label", toggle.textContent + " of " + row.name);
      if (variants.every(variant => variant.kind === "upcast")) {
        toggle.textContent = variants.length === 1 ? "1 upcast" : variants.length + " upcasts";
        toggle.setAttribute("aria-label", toggle.textContent + " of " + row.name);
      }
      const base = {...row, variants: []};
      const openedByFilter = filtering && (
        !searchMatches(base, terms) || !costMatches(base, cost)
      );
      let open = (filtering ? this.filteredDisclosure.get(key) : undefined) ??
        (this.variantOpen.has(key) || openedByFilter);
      const update = () => {
        toggle.setAttribute("aria-expanded", String(open));
        list.hidden = !open;
        if (!open || list.firstChild) return;
        list.append(...variants.map(variant => {
          const li = element("li", "");
          li.append(this.inspectButton({...variant, sourceClass: variant.sourceClass || row.sourceClass,
            source: variant.source || row.source}, key + "/" + sameRowKey(variant), groupKey, row));
          return li;
        }));
      };
      toggle.addEventListener("click", () => {
        open = !open;
        if (filtering) this.filteredDisclosure.set(key, open);
        else if (open) this.variantOpen.add(key);
        else this.variantOpen.delete(key);
        update();
      });
      update();
      header.append(toggle);
      node.append(list);
    }
    return node;
  }

  inspectButton(row, key, groupKey, parent) {
    const identified = this.active !== "observed";
    const linked = this.options.resolveDescription?.(row);
    const icon = this.options.resolveIcon?.(row.icon) || linked?.icon;
    const spell = parent?.kind === "spell" || row.kind === "spell";
    const level = levelLabel(row, spell);
    const origin = originLabel(row);
    const individual = identified ? baseActionTypes(row) : [];
    const action = individualAction(individual);
    const turn = parent ? (individual.length > 1 ? "mixed" : individual[0] || "other") : actionCategory(row);
    const cost = identified ? (parent ? action : actionLabels[turn]) : "";
    const selection = !parent && selectionLabels[row.selection];
    const metadata = [level, origin, selection].filter(Boolean);
    const selectedByGroup = selection === "Selected" &&
      ["spells/known", "abilities/selected", "abilities/techniques"].includes(groupKey);
    const rowName = parent && row.kind === "upcast" && level ? level : row.name;
    const inspect = button("repertoire-entry-button");
    inspect.dataset.repertoireKey = key;
    const art = element("span", "repertoire-entry-art");
    const tile = image(icon, "");
    if (tile) art.append(tile);
    const labels = element("span", "repertoire-entry-copy");
    labels.append(element("span", "repertoire-entry-name", rowName));
    const displayedMetadata = [rowName !== level && level, origin, !selectedByGroup && selection].filter(Boolean);
    if (displayedMetadata.length) {
      labels.append(element("span", "repertoire-entry-meta", displayedMetadata.join(" · ")));
    }
    inspect.append(art, labels);
    if (cost) {
      const costLabel = element("span", "repertoire-entry-cost", cost);
      costLabel.dataset.turn = turn;
      inspect.append(costLabel);
    }
    const tags = [...(rowName === level ? metadata.slice(1) : metadata), cost].filter(Boolean);
    const identity = parent ? rowName + " · " + parent.name : row.name;
    if (this.options.bindTooltip) {
      inspect.setAttribute("aria-label", "Inspect " + [identity, ...tags].join(" · "));
      const liveDescription = text(row.description);
      const description = text(linked?.description) ||
        (liveDescription && !/\[\d+\]|\{\d+\}/.test(liveDescription) ? liveDescription : "Game description unavailable.");
      const resources = identified ? resourceCosts(row) : [];
      this.options.bindTooltip(inspect, {
        title: parent && rowName === level ? parent.name + " · " + level : row.name,
        detail: [...metadata, identified ? action : ""].filter(Boolean).join(" · "),
        description: resources.length ? description + "\n\n" + resources.join("\n") : description,
        icon
      }, {
        key, scope: this.container, viewport: this.results,
        fallbackFocus: () => this.tools.hidden ? this.results : this.search
      });
    } else {
      inspect.title = [identity, ...tags, text(row.description) || text(linked?.description)].filter(Boolean).join(" · ");
    }
    return inspect;
  }
}

export function renderRepertoire(container, member = {}, options = {}) {
  let view = views.get(container);
  if (!view) {
    view = new RepertoireView(container);
    views.set(container, view);
  }
  view.update(member, options);
}
