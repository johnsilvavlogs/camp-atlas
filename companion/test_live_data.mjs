import assert from "node:assert/strict";
import test from "node:test";
import {createLiveReader} from "./web/live-data.js";

globalThis.location = new URL("https://camp-atlas.local/sheet");

const DELTA = "X-Atlas-Delta";
const BASE = "X-Atlas-Base";
const EMPTY = "X-Atlas-Empty";
const REVISION = "X-Atlas-Revision";
const route = "/api/character?id=arlen";
const full = (data, revision) => Response.json(data, {
  headers: revision ? {[REVISION]: revision} : {},
});
const patch = (base, revision, ops) => Response.json({base, revision, ops},
  {headers: {[DELTA]: "1", [REVISION]: revision}});

function replies(...responses) {
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({url, ...options});
    assert.ok(responses.length);
    return responses.shift();
  };
  return calls;
}

test("applies exact typed edits and keeps stationary subtree identities", async () => {
  const payload = {
    sequence: 15, focus: {x: 10, z: 0}, discarded: null, signed: 0, flag: false,
    equipment: [{id: "first", count: 1}, {id: "second", count: 1}],
    repertoire: {spells: [{id: "fireball"}, {id: "heroism"}]},
  };
  const calls = replies(full(payload, "r1"), patch("r1", "r2", [
    ["set", ["sequence"], 16], ["set", ["focus", "x"], -4.75],
    ["remove", ["discarded"]], ["set", ["newNull"], null],
    ["set", ["flag"], 0],
    ["set", ["equipment", 0, "count"], 2], ["truncate", ["equipment"], 1],
    ["set", ["equipment", 1], {id: "third", count: 3}],
  ]), patch("r2", "r2", []), new Response(null, {status: 304, headers: {[REVISION]: "r2"}}));
  const reader = createLiveReader();
  const first = await reader.read(route);
  const second = await reader.read(route);
  const unchanged = await reader.read(route);
  const notModified = await reader.read(route);
  assert.equal(calls[0].headers[DELTA], "1");
  assert.equal(calls[0].headers[BASE], undefined);
  assert.equal(calls[1].headers[BASE], "r1");
  assert.equal(calls[1].redirect, "error");
  assert.deepEqual(second.data.equipment, [{id: "first", count: 2}, {id: "third", count: 3}]);
  assert.deepEqual(first.data, payload);
  assert.equal(second.data.flag, 0);
  assert.equal(second.data.newNull, null);
  assert.equal(Object.hasOwn(second.data, "discarded"), false);
  assert.strictEqual(second.data.repertoire, first.data.repertoire);
  assert.strictEqual(second.data.repertoire.spells, first.data.repertoire.spells);
  assert.throws(() => { first.data.repertoire.spells[0].id = "corrupted baseline"; }, TypeError);
  assert.throws(() => { second.data.equipment.push({id: "forged"}); }, TypeError);
  assert.strictEqual(unchanged.data, second.data);
  assert.strictEqual(notModified.data, second.data);
  assert.equal(unchanged.changed, false);
  assert.equal(notModified.changed, false);
});

test("recovers when a baseline is lost or the server returns legacy full JSON", async () => {
  const payload = {sequence: 1, sheet: {inventory: [{id: "sack", count: 2}]}};
  const calls = replies(full(payload, "r1"), patch("unknown", "r2", []),
    full({...payload, sequence: 2}), full({...payload, sequence: 2}),
    full({...payload, sequence: 3}, "restarted"));
  const reader = createLiveReader();
  const first = await reader.read(route);
  const recovered = await reader.read(route);
  assert.equal(recovered.data.sequence, 2);
  assert.strictEqual(recovered.data.sheet, first.data.sheet);
  assert.deepEqual(calls[2].headers, {});
  const unchanged = await reader.read(route);
  assert.equal(unchanged.changed, false);
  assert.strictEqual(unchanged.data, recovered.data);
  assert.equal(calls[3].headers[BASE], undefined);
  const restarted = await reader.read(route);
  assert.equal(restarted.data.sequence, 3);
  assert.strictEqual(restarted.data.sheet, first.data.sheet);
});

test("uses an empty acknowledgement only for the revision it asked the server to confirm", async () => {
  const noChange = (revision, extra = {}) => new Response(null, {status: 204, headers: {[REVISION]: revision, ...extra}});
  const calls = replies(full({sequence: 1}, "r1"), noChange("r1"), noChange("wrong"), full({sequence: 2}, "r2"),
    noChange("r2", {[DELTA]: "1"}), full({sequence: 3}, "r3"), noChange("r3"), noChange("r3"));
  const reader = createLiveReader();
  const initial = await reader.read(route);
  const unchanged = await reader.read(route);
  assert.equal(unchanged.response.status, 204);
  assert.equal(unchanged.changed, false);
  assert.strictEqual(unchanged.data, initial.data);
  assert.deepEqual(calls[0].headers, {[DELTA]: "1"});
  assert.deepEqual(calls[1].headers, {[DELTA]: "1", [BASE]: "r1", [EMPTY]: "1"});
  assert.equal((await reader.read(route)).data.sequence, 2);
  assert.deepEqual(calls[3].headers, {});
  assert.equal((await reader.read(route)).data.sequence, 3);
  assert.deepEqual(calls[5].headers, {});
  reader.reset();
  await assert.rejects(reader.read(route), /Invalid Atlas inventory or map update/);
  assert.deepEqual(calls[6].headers, {[DELTA]: "1"});
  assert.deepEqual(calls[7].headers, {});
});

test("rejects reserved and inherited patch paths without mutating the old snapshot", async () => {
  const firstPayload = JSON.parse('{"constructor":{"owned":true},"__proto__":{"tag":"safe"},"count":1}');
  const calls = replies(full(firstPayload, "r1"),
    patch("r1", "r2", [["set", ["count"], 3], ["set", ["__proto__", "polluted"], "wrong"]]),
    full(firstPayload, "r3"),
    patch("r3", "r4", [["set", ["constructor", "prototype", "polluted"], "wrong"]]),
    full(firstPayload, "r5"),
    patch("r5", "r6", [["set", ["toString", "x"], "wrong"]]),
    full(firstPayload, "r7"));
  const reader = createLiveReader();
  const first = await reader.read(route);
  for (let index = 0; index < 3; index++) {
    const recovered = await reader.read(route);
    assert.strictEqual(first.data, recovered.data);
    assert.equal(recovered.data.count, 1);
  }
  assert.equal(calls.length, 7);
  assert.equal(Object.getPrototypeOf(first.data), Object.prototype);
  assert.equal(Object.hasOwn(first.data, "__proto__"), true);
  assert.equal(first.data.__proto__.tag, "safe");
  assert.equal({}.polluted, undefined);
});

test("handles missing 304 baseline and isolates URLs and resets", async () => {
  const calls = replies(new Response(null, {status: 304}), full({sequence: 1}, "one"),
    full({sequence: 2}, "two"), full({sequence: 3}, "three"));
  const reader = createLiveReader();
  assert.equal((await reader.read(route)).data.sequence, 1);
  assert.equal((await reader.read("/api/character?id=kestrel")).data.sequence, 2);
  reader.reset();
  assert.equal((await reader.read(route)).data.sequence, 3);
  assert.deepEqual(calls.map(({headers}) => headers[BASE]), [undefined, undefined, undefined, undefined]);
  await assert.rejects(reader.read("https://network.example/api/character"), TypeError);
  await assert.rejects(reader.read("https://name@camp-atlas.local/api/character"), TypeError);
  assert.equal(calls.length, 4);
});

test("keeps only eight URL baselines and clears authorization failures", async () => {
  const reader = createLiveReader();
  const ids = Array.from({length: 9}, (_, i) => `/api/character?id=${i}`);
  const calls = replies(...ids.map((_, i) => full({sequence: i}, `r${i}`)),
    full({sequence: 10}, "r10"), new Response(null, {status: 401}), full({}, "r11"));
  for (const url of ids) await reader.read(url);
  await reader.read(ids[0]);
  assert.equal(calls[9].headers[BASE], undefined);
  assert.equal((await reader.read(ids[8])).response.status, 401);
  assert.equal(calls[10].headers[BASE], "r8");
  await reader.read(ids[8]);
  assert.equal(calls[11].headers[BASE], undefined);
});

test("superseded, aborted and reset operations cannot commit a stale baseline", async () => {
  const requested = [];
  globalThis.fetch = (url, options) => new Promise(resolve => requested.push({url, options, resolve}));
  const reader = createLiveReader();
  const old = reader.read(route);
  const current = reader.read(route);
  requested[1].resolve(full({sequence: 2}, "r2"));
  assert.equal((await current).data.sequence, 2);
  requested[0].resolve(full({sequence: 1}, "r1"));
  await assert.rejects(old, {name: "AbortError"});

  const abort = new AbortController();
  const pending = reader.read(route, {signal: abort.signal});
  assert.equal(requested[2].options.headers[BASE], "r2");
  abort.abort();
  requested[2].resolve(full({sequence: 3}, "r3"));
  await assert.rejects(pending, {name: "AbortError"});
  const reset = reader.read(route);
  assert.equal(requested[3].options.headers[BASE], "r2");
  reader.reset();
  requested[3].resolve(full({sequence: 4}, "r4"));
  await assert.rejects(reset, {name: "AbortError"});

  const fresh = reader.read(route);
  assert.equal(requested[4].options.headers[BASE], undefined);
  requested[4].resolve(full({sequence: 5}, "r5"));
  assert.equal((await fresh).data.sequence, 5);
});
