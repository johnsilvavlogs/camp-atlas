import assert from "node:assert/strict";
import test from "node:test";
import {renderPartyRail, renderPartyRoster} from "./web/roster.js";
import {loadGameAssets} from "./web/sheet.js";

const hasClass = (node, name) => node.className.split(" ").includes(name);

class RosterNode extends EventTarget {
  className = "";
  textContent = "";
  children = [];
  dataset = {};
  attributes = new Map();
  style = new Map();
  clientWidth = 390;
  scrollWidth = 390;

  constructor() {
    super();
    this.style.setProperty = (key, value) => this.style.set(key, value);
    this.style.removeProperty = key => this.style.delete(key);
  }

  classList = {
    add: name => { this.className += " " + name; },
    toggle: (name, force) => {
      this.className = this.className.split(" ").filter(existing => existing !== name).join(" ");
      if (force) this.classList.add(name);
    },
  };

  append(...nodes) {
    for (const node of nodes) {
      if (node.parent) {
        const siblings = node.parent.children;
        siblings.splice(siblings.indexOf(node), 1);
      }
      node.parent = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }
  setAttribute(key, value) { this.attributes.set(key, value); }
  getAttribute(key) { return this.attributes.get(key) ?? null; }
  removeAttribute(key) { this.attributes.delete(key); }
  descendants() { return this.children.flatMap(node => [node, ...node.descendants()]); }
  contains(node) { return node === this || this.descendants().includes(node); }
  querySelector(selector) { return this.descendants().find(node => hasClass(node, selector.slice(1))); }
  closest(selector) {
    if (selector === "[hidden]" ? this.hidden : hasClass(this, selector.slice(1))) return this;
    return this.parent?.closest(selector);
  }
  focus() { document.activeElement = this; }
  click() { this.dispatchEvent(new Event("click")); }
}

function setupDOM(t) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, "document");
  globalThis.document = {createElement: () => new RosterNode(), activeElement: null};
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "document", previous);
    else delete globalThis.document;
  });
}

test("location polls update the same focused rows and report confirmed split followers", t => {
  setupDOM(t);
  const roster = new RosterNode();
  const members = [
    {id: "owner", name: "Owner", hp: 30},
    {id: "bird", name: "Raven", ownerId: "owner"},
    {id: "cat", name: "Cat", ownerId: "owner"},
  ];
  const locations = new Map([
    ["owner", {areaKey: "keep", detail: "Keep, Ground Floor", kind: "here"}],
    ["bird", {areaKey: "roof", areaName: "Roof", label: "Roof", detail: "Keep, Roof", kind: "away"}],
    ["cat", {areaKey: "uncertain", label: "Position unavailable", kind: "unknown"}],
  ]);
  const render = () => renderPartyRoster(roster, members, "owner", {group: "party", onSelect() {}, locations});
  render();

  const owner = roster.descendants().find(node => node.dataset.id === "owner");
  const bird = roster.descendants().find(node => node.dataset.id === "bird");
  const toggle = roster.querySelector(".party-followers-toggle");
  const note = roster.querySelector(".party-followers-location");
  assert.equal(owner.querySelector(".party-member-location").hidden, true);
  assert.equal(owner.title, "Keep, Ground Floor");
  assert.match(owner.getAttribute("aria-describedby"), /-hp .*?-location$/);
  assert.equal(note.textContent, "Raven · Roof");
  assert.equal(note.hidden, false);
  assert.match(toggle.getAttribute("aria-describedby"), /-split-location$/);

  toggle.click();
  bird.focus();
  locations.set("bird", {areaKey: "bridge", areaName: "Bridge", label: "Bridge", kind: "other"});
  render();
  assert.equal(document.activeElement, bird);
  assert.ok(roster.contains(bird));
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(note.hidden, true);
  assert.equal(bird.querySelector(".party-member-location").textContent, "Bridge");

  toggle.click();
  assert.equal(note.textContent, "Raven · Bridge");
  locations.set("bird", {areaKey: "keep", kind: "here"});
  render();
  assert.equal(note.hidden, true);
  assert.equal(toggle.getAttribute("aria-describedby"), null);
});

const party = [
  {id: "arlen", name: "Tal’en Rae", level: 12, hp: 80, maxHp: 80, classes: [{name: "WildMagic"}]},
  {id: "raven", name: "Raven", ownerId: "arlen", hp: 13, maxHp: 20},
  {id: "cat", name: "Cat", ownerId: "raven"},
  {id: "gale", name: "Gale", hp: 29, maxHp: 70},
  {id: "elemental", name: "Elemental", ownerId: "gale"},
  {id: "wyll", name: "Wyll", hp: 0, maxHp: 77},
  {id: "scratch", name: "Scratch", ownerId: "wyll"},
  {id: "shadowheart", name: "Shadowheart", hp: null, maxHp: 75},
];

test("the compact rail keeps one native portrait per owner and updates health in place", async t => {
  setupDOM(t);
  const rail = new RosterNode();
  const portrait = "6".repeat(32) + ".webp";
  t.mock.method(globalThis, "fetch", async () => ({
    ok: true,
    json: async () => ({version: 1, portraits: {arlen: portrait, gale: portrait}, icons: {}}),
  }));
  await loadGameAssets({view: "map"});
  let selected;
  const options = {campaign: "campaign", session: "live", onSelect: id => { selected = id; }};
  renderPartyRail(rail, party, "cat", options);

  assert.deepEqual(rail.children.map(button => button.dataset.id), ["arlen", "gale", "wyll", "shadowheart"]);
  const [arlen, gale, wyll, shadowheart] = rail.children;
  assert.equal(arlen.querySelector(".party-image").src, "/assets/" + portrait);
  assert.equal(arlen.getAttribute("aria-pressed"), "true");
  assert.equal(arlen.getAttribute("aria-label"), "Select Tal’en Rae, 80/80 HP, 2 followers, Cat selected");
  assert.equal(gale.dataset.health, "wounded");
  assert.equal(gale.getAttribute("aria-label"), "Select Gale, 29/70 HP, 1 follower");
  assert.equal(wyll.dataset.health, "critical");
  assert.equal(wyll.querySelector(".party-rail-hp").textContent, "0 HP");
  assert.equal(wyll.querySelector(".party-rail-meter").style.get("--party-hp-fill"), "0%");
  assert.equal(shadowheart.dataset.health, "unknown");
  assert.equal(shadowheart.getAttribute("aria-label"), "Select Shadowheart, HP unavailable, 0 followers");
  assert.equal(shadowheart.querySelector(".party-initial").hidden, false);
  gale.querySelector(".party-image").dispatchEvent(new Event("error"));
  assert.equal(gale.querySelector(".party-image").hidden, true);
  assert.equal(gale.querySelector(".party-initial").hidden, false);

  gale.focus();
  const moving = party.map(member => ({...member, x: 30, z: 50}));
  renderPartyRail(rail, moving, "gale", options);
  assert.equal(rail.children[1], gale);
  assert.equal(document.activeElement, gale);
  assert.equal(arlen.getAttribute("aria-pressed"), "false");
  assert.equal(gale.getAttribute("aria-pressed"), "true");
  moving[3].hp = 15;
  renderPartyRail(rail, moving, "gale", options);
  assert.equal(rail.children[1], gale);
  assert.equal(gale.dataset.health, "critical");
  assert.equal(gale.querySelector(".party-rail-hp").textContent, "15 HP");
  arlen.click();
  assert.equal(selected, "arlen");

  const additions = Array.from({length: 8}, (_, index) => ({id: `mod-${index}`, name: `Mod companion ${index}`}));
  renderPartyRail(rail, [...moving, ...additions], "gale", options);
  assert.equal(rail.children.length, 12);
  assert.equal(document.activeElement, rail.children[1]);
});

test("atlas drawer groups consecutive places without losing distances or follower details", t => {
  setupDOM(t);
  const roster = new RosterNode();
  const keep = {areaKey: "keep", areaName: "Keep", label: "Keep", detail: "Keep", kind: "here"};
  const roof = {areaKey: "roof", areaName: "Roof", label: "Roof", detail: "Roof", kind: "other"};
  const distant = {areaKey: "keep", areaName: "Keep", label: "43 m E", detail: "43 m E of Tal’en Rae · Keep", kind: "away"};
  const unavailable = {areaKey: "", label: "Position unavailable", kind: "unknown"};
  const locations = new Map([
    ["arlen", keep], ["raven", roof], ["cat", unavailable], ["gale", distant],
    ["elemental", keep], ["wyll", roof], ["scratch", roof], ["shadowheart", roof],
  ]);
  let selected;
  const render = (selectedId, group = "party", members = party) => renderPartyRoster(roster, members, selectedId, {
    campaign: "campaign", session: "live", group, locations, showPlaceHeadings: true,
    onSelect: id => { selected = id; },
  });
  const member = id => roster.descendants().find(node => node.dataset.id === id);
  const location = id => member(id).querySelector(".party-member-location");
  const headings = () => roster.descendants().filter(node => hasClass(node, "party-branch-place"))
    .map(heading => heading.textContent);
  render("arlen");

  const ownerIds = node => node.descendants().filter(row => hasClass(row, "party-branch"))
    .map(row => row.querySelector(".party-member").dataset.id);
  assert.deepEqual(ownerIds(roster),
    ["arlen", "gale", "wyll", "shadowheart"]);
  assert.deepEqual(headings(), ["Keep", "Roof"]);
  assert.deepEqual(roster.children.map(ownerIds), [["arlen", "gale"], ["wyll", "shadowheart"]]);
  const keepGroup = roster.children[0];
  assert.equal(keepGroup.getAttribute("role"), "group");
  assert.equal(keepGroup.getAttribute("aria-labelledby"), keepGroup.children[0].id);
  assert.equal(location("arlen").hidden, true);
  assert.equal(location("gale").textContent, "43 m E");
  assert.equal(member("gale").title, distant.detail);
  assert.equal(location("wyll").hidden, true);
  assert.equal(location("shadowheart").hidden, true);
  assert.equal(member("shadowheart").title, "Roof");
  assert.equal(member("arlen").querySelector(".party-member-meta").textContent, "Lv. 12 · Wild Magic");
  assert.equal(member("wyll").querySelector(".party-member-hp").textContent, "0/77 HP");
  assert.equal(member("shadowheart").querySelector(".party-member-hp").textContent, "— HP");
  assert.equal(member("wyll").querySelector(".party-member-meter").style.get("--party-hp-fill"), "0%");
  assert.equal(member("shadowheart").querySelector(".party-member-meter").hidden, true);
  const gale = member("gale");
  gale.focus();
  const wounded = party.map(row => row.id === "gale" ? {...row, hp: 35} : row);
  render("arlen", "party", wounded);
  assert.equal(roster.children[0], keepGroup);
  assert.equal(document.activeElement, gale);
  assert.equal(gale.querySelector(".party-member-hp").textContent, "35/70 HP");
  assert.equal(gale.querySelector(".party-member-meter").style.get("--party-hp-fill"), "50%");
  assert.equal(gale.dataset.health, "wounded");
  const missingMaximum = party.map(row => row.id === "gale" ? {...row, maxHp: null} : row);
  render("arlen", "party", missingMaximum);
  assert.equal(gale.querySelector(".party-member-hp").textContent, "29 HP");
  assert.equal(gale.querySelector(".party-member-meter").hidden, true);
  assert.equal(gale.querySelector(".party-member-meter").style.has("--party-hp-fill"), false);

  const toggle = roster.querySelector(".party-followers-toggle");
  const note = roster.querySelector(".party-followers-location");
  assert.equal(note.textContent, "Raven · Roof");
  toggle.click();
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(note.hidden, true);
  assert.equal(location("raven").textContent, "Roof");
  assert.equal(location("cat").textContent, "Position unavailable");
  const raven = member("raven");
  raven.focus();
  raven.click();
  assert.equal(selected, "raven");
  locations.set("gale", unavailable);
  locations.set("shadowheart", keep);
  render("raven");
  assert.deepEqual(headings(), []);
  assert.equal(location("arlen").textContent, "Keep");
  assert.equal(location("gale").textContent, "Position unavailable");
  assert.equal(document.activeElement, raven);
  assert.equal(member("raven"), raven);
  assert.equal(raven.getAttribute("aria-pressed"), "true");

  render("reserve", "camp", [{id: "reserve", name: "Reserve"}]);
  assert.equal(member("reserve").getAttribute("aria-pressed"), "true");
  render("arlen");
  assert.equal(roster.querySelector(".party-followers-toggle").getAttribute("aria-expanded"), "true");
});
