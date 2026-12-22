import {artImage, assetRevision, portraitURL} from "./sheet.js";

const rosters = new WeakMap();
const rails = new WeakMap();
let nextRosterId = 0;
const finite = Number.isFinite;
const nameOf = member => member.name || "Unnamed character";
const humanize = value => String(value).replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ").trim();

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function describe(button, ids) {
  const value = ids.filter(Boolean).join(" ");
  if (button.getAttribute("aria-describedby") === (value || null)) return;
  if (value) button.setAttribute("aria-describedby", value);
  else button.removeAttribute("aria-describedby");
}

function rootOwner(member, membersById) {
  const seen = new Set([member.id]);
  let owner = member;
  while (owner.ownerId && membersById.has(owner.ownerId)) {
    if (seen.has(owner.ownerId)) return member.id;
    seen.add(owner.ownerId);
    owner = membersById.get(owner.ownerId);
  }
  return owner.id;
}

function groupByOwner(members) {
  const membersById = new Map(members.map(member => [member.id, member]));
  const branches = new Map([...membersById.keys()].map(id => [id, []]));
  for (const member of membersById.values()) {
    const ownerId = rootOwner(member, membersById);
    if (ownerId !== member.id) branches.get(ownerId).push(member);
    else branches.get(member.id).unshift(member);
  }
  return [...branches.values()].filter(branch => branch.length);
}

function memberPortrait(member) {
  const portrait = element("span", "party-frame");
  portrait.setAttribute("aria-hidden", "true");
  const image = artImage(portraitURL(member), "party-image");
  const initial = element("span", "party-initial", Array.from(nameOf(member))[0]);
  initial.hidden = !!image;
  if (image) {
    image.addEventListener("error", () => {
      image.hidden = true;
      initial.hidden = false;
    }, {once: true});
    portrait.append(image);
  }
  portrait.append(initial);
  return portrait;
}

function memberHealth(member) {
  if (!finite(member.hp)) return {label: "HP unavailable"};
  if (!finite(member.maxHp) || member.maxHp <= 0) return {label: `${member.hp} HP`};
  return {
    label: `${member.hp}/${member.maxHp} HP`,
    fraction: Math.max(0, Math.min(1, member.hp / member.maxHp)),
  };
}

function healthState(fraction, hp) {
  if (hp <= 0 && finite(hp)) return "critical";
  if (fraction === undefined) return "unknown";
  if (fraction < .3) return "critical";
  if (fraction < .6) return "wounded";
  return "ready";
}

export function renderPartyRail(container, members, selectedId, {campaign, session, onSelect, players}) {
  if (!rails.has(container)) rails.set(container, {});
  const view = rails.get(container);
  view.onSelect = onSelect;
  const key = JSON.stringify([campaign, session, players?.map(p=>p.members), assetRevision(), members.map(member => [
    member.id, member.ownerId, member.name, member.portraitIcon,
  ])]);
  if (view.key !== key) {
    const focusedId = container.contains(document.activeElement) && document.activeElement.dataset.id;
    let previous;
    view.rows = groupByOwner(members).map(([owner, ...followers]) => {
      const player = players?.find(p => p.members.includes(owner.id));
      const separator = previous && player?.id !== previous;
      previous = player?.id;
      const button = element("button", "party-rail-member");
      button.type = "button";
      button.dataset.id = owner.id;
      if (separator) button.classList.add("party-rail-divider");
      button.addEventListener("click", () => view.onSelect(owner.id));
      const portrait = memberPortrait(owner);
      const hp = element("span", "party-rail-hp");
      const meter = element("span", "party-rail-meter");
      meter.setAttribute("aria-hidden", "true");
      hp.setAttribute("aria-hidden", "true");
      button.append(portrait, hp, meter);
      return {owner, followers, button, hp, meter};
    });
    container.replaceChildren(...view.rows.map(row => row.button));
    view.rows.find(row => row.owner.id === focusedId)?.button.focus({preventScroll: true});
    view.key = key;
  }

  const byId = new Map(members.map(member => [member.id, member]));
  for (const row of view.rows) {
    const {owner, followers, button, hp, meter} = row;
    const member = byId.get(owner.id);
    const selectedFollower = followers.find(follower => follower.id === selectedId);
    const selected = String(owner.id === selectedId || !!selectedFollower);
    if (button.getAttribute("aria-pressed") !== selected) button.setAttribute("aria-pressed", selected);

    const health = memberHealth(member);
    const healthText = finite(member.hp) ? `${member.hp} HP` : "—";
    if (hp.textContent !== healthText) hp.textContent = healthText;
    const state = healthState(health.fraction, member.hp);
    if (button.dataset.health !== state) button.dataset.health = state;
    if (row.fraction !== health.fraction) {
      meter.style.setProperty("--party-hp-fill", `${100 * (health.fraction ?? 0)}%`);
      row.fraction = health.fraction;
    }
    const count = `${followers.length} ${followers.length === 1 ? "follower" : "followers"}`;
    const detail = [nameOf(owner), health.label, count];
    if (selectedFollower) detail.push(`${nameOf(selectedFollower)} selected`);
    const label = detail.join(", ");
    if (button.title !== label) {
      button.title = label;
      button.setAttribute("aria-label", `Select ${label}`);
    }
  }
}

function memberButton(member, follower, uid, onSelect) {
  const name = nameOf(member);
  const button = element("button", "party-member" + (follower ? " party-follower" : ""));
  button.type = "button";
  button.dataset.id = member.id;
  button.setAttribute("aria-label", "Select " + name);
  button.addEventListener("click", () => onSelect(member.id));

  const portrait = memberPortrait(member);
  const details = element("span", "party-member-text");
  const nameText = element("span", "party-member-name", name);
  nameText.title = name;
  const health = element("span", "party-member-health");
  const hp = element("span", "party-member-hp");
  const meter = element("span", "party-member-meter");
  hp.setAttribute("aria-hidden", "true");
  meter.setAttribute("aria-hidden", "true");
  const hpId = `${uid}-hp`;
  const hpDetail = element("span", "");
  hpDetail.id = hpId;
  hpDetail.hidden = true;
  health.append(hp, meter, hpDetail);
  details.append(nameText, health);
  if (!follower) {
    const classes = Array.isArray(member.classes) ? member.classes.filter(row => row?.name).map(row => humanize(row.name)) : [];
    const meta = [finite(member.level) ? `Lv. ${member.level}` : "", classes.join(" / ")].filter(Boolean).join(" · ");
    if (meta) details.append(element("span", "party-member-meta", meta));
  }
  const location = element("span", "party-member-location");
  const locationDetail = element("span", "");
  locationDetail.id = `${uid}-location`;
  location.hidden = locationDetail.hidden = true;
  details.append(location, locationDetail);
  button.append(portrait, details);
  return {button, hp, meter, hpDetail, location, locationDetail};
}

function updateMemberHealth(row, member) {
  const {label, fraction} = memberHealth(member);
  if (row.hpDetail.textContent === label) return;

  row.hp.textContent = finite(member.hp) ? label : "— HP";
  row.hp.title = label;
  row.hpDetail.textContent = label;
  row.button.dataset.health = healthState(fraction, member.hp);
  row.meter.hidden = fraction === undefined;
  if (fraction !== undefined) {
    row.meter.style.setProperty("--party-hp-fill", `${100 * fraction}%`);
  } else {
    row.meter.style.removeProperty("--party-hp-fill");
  }
}

function showBranchNotes(row) {
  const selection = row.followers.hidden && !!row.selection.textContent;
  const location = row.followers.hidden && !!row.split.textContent;
  row.selection.hidden = !selection;
  row.split.hidden = !location;
  row.notes.hidden = !selection && !location;
  describe(row.toggle, [selection && row.selection.id, location && row.splitDetail.id]);
  const label = row.toggle.getAttribute("aria-label");
  const title = location ? `${label}\n${row.splitDetail.textContent}` : label;
  if (row.toggle.title !== title) row.toggle.title = title;
}

function placeGroups(rows, locations) {
  const runs = [];
  for (const id of rows.keys()) {
    const place = locations?.get(id);
    const known = place?.kind !== "unknown" && place?.areaKey && place.areaName;
    const kind = known && place.label === place.areaName ? place.kind : null;
    const run = runs.at(-1);
    if (known && run?.area === place.areaKey && run.name === place.areaName) {
      run.ids.push(id);
      run.kind ??= kind;
    } else {
      runs.push({ids: [id], area: known ? place.areaKey : null, name: place?.areaName, kind});
    }
  }
  return runs.filter(run => run.kind && run.ids.length > 1);
}

function layoutPlaces(view, locations, rebuild) {
  // An avatar and a companion can be assigned together while in separate
  // regions. Keep their locations on the rows instead of grouping by place.
  const groups = view.controllers || (view.showPlaceHeadings ? placeGroups(view.rows, locations) : []);
  const shared = new Map(groups.flatMap(group => group.ids.map(id => [id, group])));
  const key = JSON.stringify(groups);
  if (!rebuild && view.placeKey === key) return shared;

  const {container} = view;
  const active = !rebuild && container.contains(document.activeElement) ? document.activeElement : null;
  const children = [];
  for (const [id, row] of view.rows) {
    const group = shared.get(id);
    if (!group) {
      children.push(row.container);
    } else if (group.ids[0] === id) {
      const heading = element("h3", "party-branch-place", group.name);
      heading.id = `${row.uid}-place`;
      heading.dataset.kind = group.kind;
      const area = element("div", "party-place");
      area.setAttribute("role", "group");
      area.setAttribute("aria-labelledby", heading.id);
      area.style.setProperty("--party-place-size", group.ids.length);
      area.append(heading, ...group.ids.map(memberId => view.rows.get(memberId).container));
      children.push(area);
    }
  }
  container.replaceChildren(...children);
  view.placeKey = key;
  active?.focus({preventScroll: true});
  return shared;
}

function updateLocations(view, locations, shared) {
  for (const [id, member] of view.members) {
    const place = locations?.get(id);
    const groupName = view.controllers ? "" : shared.get(id)?.name;
    const label = place?.label === groupName ? "" : place?.label || "";
    const detail = place?.detail || place?.label || groupName || "";
    if (member.location.textContent !== label) {
      member.location.textContent = label;
      member.location.hidden = !label;
    }
    const kind = place?.kind || "";
    if (member.location.dataset.kind !== kind) member.location.dataset.kind = kind;
    if (member.locationDetail.textContent !== detail) {
      member.locationDetail.textContent = detail;
      member.button.title = detail;
    }
    describe(member.button, [member.hpDetail.id, detail && member.locationDetail.id]);
  }
  for (const [ownerId, row] of view.rows) {
    if (!row.toggle) continue;
    const ownerPlace = locations?.get(ownerId);
    const away = [];
    if (ownerPlace?.areaKey && ownerPlace.kind !== "unknown") {
      for (const [id, follower] of row.byId) {
        const place = locations.get(id);
        if (place?.areaKey && place.kind !== "unknown" && place.areaKey !== ownerPlace.areaKey) away.push({follower, place});
      }
    }
    const first = away[0];
    let label = "", detail = "";
    if (first) {
      const subject = away.length === 1 ? nameOf(first.follower) : `${away.length} followers`;
      const area = away.every(({place}) => place.areaKey === first.place.areaKey) && first.place.areaName;
      label = area ? `${subject} · ${area}` : `${subject} elsewhere`;
      detail = away.map(({follower, place}) => `${nameOf(follower)} · ${place.detail || place.areaName || place.label || "Another area"}`).join("\n");
    }
    if (row.split.textContent !== label || row.splitDetail.textContent !== detail) {
      row.split.textContent = label;
      row.splitDetail.textContent = detail;
      showBranchNotes(row);
    }
  }
}

function showFollowers(row, open, selected) {
  row.followers.hidden = !open;
  row.toggle.setAttribute("aria-expanded", String(open));
  row.container.classList.toggle("party-branch-open", open);
  row.selection.textContent = !open && selected ? `${nameOf(selected)} selected` : "";
  const label = `${open ? "Hide" : "Show"} ${row.label}`;
  row.toggle.setAttribute("aria-label", label);
  showBranchNotes(row);
}

function buildBranch(branch, uid, view) {
  const [main, ...followers] = branch;
  const container = element("div", "party-branch");
  const header = element("div", "party-branch-header");
  const onSelect = id => view.onSelect(id);
  const row = {container, uid};
  const mainMember = memberButton(main, false, uid, onSelect);
  header.append(mainMember.button);
  container.append(header);
  row.button = mainMember.button;
  view.members.set(main.id, mainMember);
  if (!followers.length) return row;

  row.label = `${followers.length} ${followers.length === 1 ? "follower" : "followers"} of ${nameOf(main)}`;
  row.toggle = element("button", "party-followers-toggle");
  row.toggle.type = "button";
  row.toggle.dataset.ownerId = main.id;
  const arrow = element("span", "party-followers-arrow");
  const count = element("span", "party-followers-count", String(followers.length));
  arrow.setAttribute("aria-hidden", "true");
  count.setAttribute("aria-hidden", "true");
  row.toggle.append(arrow, count);

  row.followers = element("div", "party-followers");
  row.followers.id = `${uid}-followers`;
  row.followers.setAttribute("role", "group");
  const followersLabel = `Followers of ${nameOf(main)}`;
  row.followers.setAttribute("aria-label", followersLabel);
  const heading = element("span", "party-followers-heading", followersLabel);
  heading.setAttribute("aria-hidden", "true");
  row.followers.append(heading);
  row.toggle.setAttribute("aria-controls", row.followers.id);
  row.notes = element("div", "party-branch-notes");
  row.notes.hidden = true;
  row.selection = element("span", "party-hidden-selection");
  row.selection.id = `${uid}-selection`;
  row.split = element("span", "party-followers-location");
  row.splitDetail = element("span", "");
  row.splitDetail.id = `${uid}-split-location`;
  row.splitDetail.hidden = true;
  row.notes.append(row.selection, row.split, row.splitDetail);
  row.byId = new Map(followers.map(member => [member.id, member]));
  row.toggle.addEventListener("click", () => {
    const open = !view.scope.expanded.has(main.id);
    if (open) view.scope.expanded.add(main.id);
    else view.scope.expanded.delete(main.id);
    showFollowers(row, open, row.byId.get(view.scope.selectedId));
    if (open) revealBranch(view.container, container);
  });
  for (const [index, member] of followers.entries()) {
    const follower = memberButton(member, true, `${uid}-f${index}`, onSelect);
    view.members.set(member.id, follower);
    row.followers.append(follower.button);
  }
  header.append(row.toggle, row.notes);
  container.append(row.followers);
  return row;
}

function restoreFocus(view, focusId, toggleId, ownerId) {
  const button = view.members.get(focusId || toggleId)?.button;
  const row = view.rows.get(toggleId || ownerId);
  if (toggleId && row?.toggle) return row.toggle.focus({preventScroll: true});
  if (button && !button.closest("[hidden]")) return button.focus({preventScroll: true});
  const visibleOwner = button?.closest(".party-branch")?.querySelector(".party-followers-toggle");
  (visibleOwner || row?.toggle || row?.button)?.focus({preventScroll: true});
}

function revealBranch(container, target) {
  if (!target || container.scrollWidth <= container.clientWidth) return;
  const rail = container.getBoundingClientRect();
  const branch = target.getBoundingClientRect();
  if (branch.left < rail.left) container.scrollLeft += branch.left - rail.left;
  else if (branch.right > rail.right) container.scrollLeft += branch.right - rail.right;
}

export function renderPartyRoster(container, members, selectedId, {campaign, session, group, onSelect, locations, showPlaceHeadings = false, players, myPlayer}) {
  if (!rosters.has(container)) {
    rosters.set(container, {container, scopes: new Map(), id: ++nextRosterId});
    container.classList.add("party-roster");
  }
  const view = rosters.get(container);
  view.onSelect = onSelect;
  view.showPlaceHeadings = showPlaceHeadings;
  const scopeKey = JSON.stringify([campaign, group]);
  const priorScope = view.scopes.get(scopeKey);
  if (!priorScope || priorScope.session !== session) {
    view.scopes.set(scopeKey, {session, expanded: new Set()});
  }
  const scope = view.scopes.get(scopeKey);
  const enteredScope = view.scope !== scope;
  const key = JSON.stringify([scopeKey, session, showPlaceHeadings, myPlayer,
    players?.map(p => [p.id, p.members]), assetRevision(), members.map(member => [
    member.id, member.ownerId, member.name, member.level, member.classes, member.portraitIcon,
  ])]);
  const rebuild = view.key !== key;
  const active = rebuild && container.contains(document.activeElement) ? document.activeElement : null;
  const focusOwnerId = active?.closest(".party-branch")?.querySelector(".party-branch-header [data-id]")?.dataset.id;
  if (rebuild) {
    view.scope = scope;
    view.members = new Map();
    const branches = groupByOwner(members);
    view.rows = new Map(branches.map((branch, index) => [
      branch[0].id, buildBranch(branch, `party-${view.id}-${index}`, view),
    ]));
    view.controllers = players?.length ? players.flatMap(player => {
      const avatar = members.find(m => m.id === player.id);
      const ids = [...view.rows.keys()].filter(id => player.members.includes(id));
      if (!avatar || !ids.length) return [];
      const own = myPlayer === player.id;
      return [{ids, kind:own ? "mine" : "player",
        name:(own ? "Your party" : nameOf(avatar)+"’s party")+" · "+player.members.length}];
    }) : null;
    view.key = key;
  }
  for (const member of members) updateMemberHealth(view.members.get(member.id), member);
  const shared = layoutPlaces(view, locations, rebuild);
  updateLocations(view, locations, shared);
  if (!rebuild && scope.selectedId === selectedId) return;

  const selectedOwner = [...view.rows].find(([, row]) => row.byId?.has(selectedId))?.[0];
  const selectionChanged = scope.selectedId !== selectedId || scope.selectedOwner !== selectedOwner;
  if (selectionChanged && selectedOwner) scope.expanded.add(selectedOwner);
  for (const [id, {button}] of view.members) {
    const selected = String(id === selectedId);
    if (button.getAttribute("aria-pressed") !== selected) button.setAttribute("aria-pressed", selected);
  }
  for (const [ownerId, row] of view.rows) {
    if (row.toggle && (rebuild || ownerId === selectedOwner || ownerId === scope.selectedOwner)) {
      showFollowers(row, scope.expanded.has(ownerId), row.byId.get(selectedId));
    }
  }
  scope.selectedId = selectedId;
  scope.selectedOwner = selectedOwner;
  if (rebuild) {
    if (active) restoreFocus(view, active.dataset.id, active.dataset.ownerId, focusOwnerId);
  }
  if (selectionChanged || enteredScope) revealBranch(container, view.rows.get(selectedOwner || selectedId)?.container);
}
