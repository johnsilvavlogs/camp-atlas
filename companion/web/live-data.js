const KNOWN = Object.prototype.hasOwnProperty;
const MISSING = Symbol("missing");
const RESERVED = new Set(["__proto__", "prototype", "constructor"]);
const MAX_DEPTH = 48;
const MAX_CACHED_URLS = 8;
const DELTA = "X-Atlas-Delta";
const BASE = "X-Atlas-Base";
const EMPTY = "X-Atlas-Empty";
const REVISION = "X-Atlas-Revision";

const own = (value, key) => KNOWN.call(value, key);
const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
const token = value => typeof value === "string" && /^[A-Za-z0-9._~-]{1,96}$/.test(value);

function put(target, key, value) {
  Object.defineProperty(target, key, {value, writable: true, enumerable: true, configurable: true});
}

function seal(value, depth = 0) {
  if (value === null || typeof value !== "object" || Object.isFrozen(value)) return;
  if (depth < MAX_DEPTH) {
    for (const key of Object.keys(value)) seal(value[key], depth + 1);
  }
  Object.freeze(value);
}

function reuse(before, after, depth = 0) {
  if (Object.is(before, after)) return before;
  if (depth === MAX_DEPTH) return after;
  if (Array.isArray(before) && Array.isArray(after)) {
    let same = before.length === after.length;
    for (let index = 0; index < after.length; index++) {
      if (index < before.length) after[index] = reuse(before[index], after[index], depth + 1);
      if (!Object.is(before[index], after[index])) same = false;
    }
    return same ? before : after;
  }
  if (record(before) && record(after)) {
    const keys = Object.keys(after);
    let same = Object.keys(before).length === keys.length;
    for (const key of keys) {
      if (own(before, key)) {
        const original = after[key];
        const value = reuse(before[key], original, depth + 1);
        if (!Object.is(original, value)) put(after, key, value);
        if (!Object.is(before[key], value)) same = false;
      } else {
        same = false;
      }
    }
    return same ? before : after;
  }
  return after;
}

function invalidDelta() {
  throw new Error("Invalid Atlas inventory or map update");
}

function writable(node, copied) {
  if (copied.has(node)) return node;
  const clone = Array.isArray(node) ? node.slice() : {...node};
  copied.add(clone);
  return clone;
}

function edit(node, path, depth, operation, value, copied) {
  if (depth === path.length) {
    if (operation === "set") return reuse(node, value);
    if (operation !== "truncate" || !Array.isArray(node) || !Number.isSafeInteger(value)
        || value < 0 || value >= node.length) return invalidDelta();
    const changed = writable(node, copied);
    changed.length = value;
    return changed;
  }
  const key = path[depth];
  const last = depth === path.length - 1;
  const array = Array.isArray(node);
  if (array) {
    if (!Number.isSafeInteger(key) || key < 0 || key > node.length
        || (key === node.length && !(last && operation === "set"))
        || (last && operation === "remove")) return invalidDelta();
  } else if (!record(node) || typeof key !== "string" || RESERVED.has(key)) {
    return invalidDelta();
  }
  const previous = own(node, key) ? node[key] : MISSING;
  if (previous === MISSING && !(last && operation === "set")) return invalidDelta();
  if (last && operation === "remove") {
    const changed = writable(node, copied);
    delete changed[key];
    return changed;
  }
  const replacement = edit(previous, path, depth + 1, operation, value, copied);
  if (Object.is(previous, replacement)) return node;
  const changed = writable(node, copied);
  put(changed, key, replacement);
  return changed;
}

function applyDelta(previous, next, wire) {
  if (!record(wire) || wire.base !== previous.revision || wire.revision !== next
      || !Array.isArray(wire.ops) || wire.ops.length > 128
      || (wire.base === wire.revision && wire.ops.length)) return invalidDelta();
  const copied = new WeakSet();
  let data = previous.data;
  for (const op of wire.ops) {
    if (!Array.isArray(op)) return invalidDelta();
    const [kind, path, value] = op;
    if (!Array.isArray(path) || path.length > MAX_DEPTH
        || (kind === "remove" ? op.length !== 2 || path.length === 0
          : (kind !== "set" && kind !== "truncate") || op.length !== 3)) return invalidDelta();
    data = edit(data, path, 0, kind, value, copied);
  }
  return data;
}

function localURL(url) {
  const current = globalThis.location;
  const local = new URL(url, current.href);
  if (local.origin !== current.origin || !["http:", "https:"].includes(local.protocol)
      || local.username || local.password) throw new TypeError("Atlas reads require a same-origin URL");
  local.hash = "";
  return local.href;
}

export function createLiveReader() {
  const cache = new Map();
  const active = new Map();

  function remember(key, item) {
    cache.delete(key);
    cache.set(key, item);
    if (cache.size > MAX_CACHED_URLS) cache.delete(cache.keys().next().value);
  }

  async function read(url, {signal} = {}) {
    const key = localURL(url);
    const previous = cache.get(key);
    const request = {};
    active.set(key, request);
    const current = () => {
      if (signal?.aborted || active.get(key) !== request) {
        throw new DOMException("Atlas read was superseded", "AbortError");
      }
    };
    try {
      for (const deltaRequested of [true, false]) {
        current();
        const headers = deltaRequested ? {[DELTA]: "1"} : {};
        if (deltaRequested && previous?.revision) {
          headers[BASE] = previous.revision;
          headers[EMPTY] = "1";
        }
        const response = await fetch(key, {signal, headers, credentials: "same-origin",
          cache: "no-store", redirect: "error"});
        current();
        const revision = response.headers.get(REVISION);
        if (response.status === 204 || response.status === 304) {
          if (deltaRequested && token(revision) && revision === headers[BASE] && !response.headers.has(DELTA)) {
            remember(key, previous);
            return {response, data: previous.data, changed: false};
          }
          if (deltaRequested) continue;
          return invalidDelta();
        }
        if (!response.ok) {
          cache.delete(key);
          return {response, data: null, changed: false};
        }
        let data;
        if (response.headers.get(DELTA) === "1") {
          if (!deltaRequested || !previous?.revision || !token(revision)) {
            if (deltaRequested) continue;
            return invalidDelta();
          }
          try {
            const patch = await response.json();
            current();
            data = applyDelta(previous, revision, patch);
          } catch (error) {
            current();
            continue;
          }
        } else {
          data = await response.json();
          current();
          if (previous) data = reuse(previous.data, data);
        }
        seal(data);
        remember(key, {revision: token(revision) ? revision : null, data});
        return {response, data, changed: !previous || !Object.is(data, previous.data)};
      }
      return invalidDelta();
    } finally {
      if (active.get(key) === request) active.delete(key);
    }
  }

  return {read, reset() {
    cache.clear();
    active.clear();
  }};
}
